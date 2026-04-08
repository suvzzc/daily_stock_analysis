# -*- coding: utf-8 -*-
"""
基金资讯/公告聚合（best-effort）

目标：
- 为基金 Markdown 报告提供“相关资讯与官方公告”强制模块的数据来源
- 多源聚合、可溯源链接、结构化输出、失败不影响主流程

数据源优先级（按需求约束）：
- P0: 巨潮资讯（cninfo）公告检索（通过搜索引擎检索入口，避免接口不稳定/鉴权）
- P1: 基金公司官网（通过站点检索入口）
- P1: 交易所/上金所（按品类兜底入口 + 关键词检索）
- P1: 东方财富资讯（行业资讯）

说明：
- 本模块不做轮询；调用方应仅在“手动触发分析”时调用，并可自行缓存结果。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, asdict
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from src.search_service import SearchResult, get_search_service

logger = logging.getLogger(__name__)


DisclosureKind = str  # "industry" | "announcement"
DisclosureSentiment = str  # "positive" | "neutral" | "negative"


@dataclass
class DisclosureItem:
    title: str
    published_at: Optional[str]
    source: str
    url: str
    kind: DisclosureKind  # industry|announcement
    sentiment: DisclosureSentiment  # positive|neutral|negative
    summary: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _domain(url: str) -> str:
    try:
        host = urlparse(url).netloc.lower().strip()
        if host.startswith("www."):
            host = host[4:]
        return host
    except Exception:
        return ""


def _source_label_from_url(url: str, fallback: str = "") -> str:
    host = _domain(url)
    if not host:
        return fallback or "unknown"
    # 常见权威/资讯域名映射（用于报告“来源”字段）
    if "cninfo.com.cn" in host:
        return "cninfo"
    if "eastmoney.com" in host or "1234567.com.cn" in host:
        return "东方财富"
    if "sge.com.cn" in host:
        return "上金所"
    if "sse.com.cn" in host:
        return "上交所"
    if "szse.cn" in host:
        return "深交所"
    return host


_POSITIVE_KWS = (
    "分红",
    "收益",
    "上调",
    "增持",
    "回购",
    "获批",
    "通过",
    "中标",
    "利好",
    "景气",
    "增长",
    "超预期",
)
_NEGATIVE_KWS = (
    "下调",
    "减持",
    "亏损",
    "风险",
    "警示",
    "终止",
    "暂停",
    "处罚",
    "立案",
    "调查",
    "违约",
    "暴跌",
    "利空",
)


def _rule_sentiment(title: str, snippet: str = "") -> DisclosureSentiment:
    text = f"{title} {snippet}".strip()
    if not text:
        return "neutral"
    pos = sum(1 for k in _POSITIVE_KWS if k in text)
    neg = sum(1 for k in _NEGATIVE_KWS if k in text)
    if pos > neg and pos > 0:
        return "positive"
    if neg > pos and neg > 0:
        return "negative"
    return "neutral"


def _normalize_published_at(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    # best-effort: 保持原字符串优先；只对常见格式做轻微归一
    # e.g. "Wed, 08 Apr 2026 12:00:00 GMT"
    try:
        if re.search(r"\bGMT\b", s) or re.search(r"\bUTC\b", s):
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))  # may fail; fallback below
            return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        pass
    return s


def _dedupe_items(items: Iterable[DisclosureItem]) -> List[DisclosureItem]:
    seen: set[Tuple[str, str]] = set()
    out: List[DisclosureItem] = []
    for it in items:
        key = (it.url.strip(), it.title.strip())
        if not key[0] and key[1]:
            key = ("", key[1])
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


def _coerce_search_result_to_item(
    r: SearchResult,
    *,
    kind: DisclosureKind,
    force_source: Optional[str] = None,
) -> Optional[DisclosureItem]:
    title = (r.title or "").strip()
    url = (r.url or "").strip()
    if not title or not url:
        return None
    source = (force_source or r.source or "").strip()
    if not source:
        source = _source_label_from_url(url, fallback="unknown")
    published_at = _normalize_published_at(r.published_date)
    summary = (r.snippet or "").strip() or None
    sentiment = _rule_sentiment(title, r.snippet or "")
    return DisclosureItem(
        title=title,
        published_at=published_at,
        source=source,
        url=url,
        kind=kind,
        sentiment=sentiment,
        summary=summary,
    )


def _run_queries_best_effort(
    queries: Sequence[Tuple[str, DisclosureKind, Optional[str]]],
    *,
    days: int,
    per_query: int,
) -> Tuple[List[DisclosureItem], List[str], Optional[str]]:
    """
    Returns: (items, sources_used, error_message)
    """
    service = get_search_service()
    if not service.is_available:
        return [], [], "search_service_unavailable"

    items: List[DisclosureItem] = []
    sources_used: List[str] = []
    last_error: Optional[str] = None

    for query, kind, force_source in queries:
        try:
            resp = service.search(query, max_results=per_query, days=days)  # type: ignore[attr-defined]
            if not resp.success:
                last_error = resp.error_message or "search_failed"
                continue
            sources_used.append(resp.provider)
            for r in resp.results:
                it = _coerce_search_result_to_item(r, kind=kind, force_source=force_source)
                if it:
                    items.append(it)
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            logger.info("fund_disclosure query failed: %s", query, exc_info=True)

    return _dedupe_items(items), sorted(set(sources_used)), last_error


def fetch_fund_disclosures(
    *,
    fund_code: str,
    fund_name: Optional[str] = None,
    manager_name: Optional[str] = None,
    is_gold_or_commodity: bool = False,
    days: int = 30,
    limit_total: int = 12,
) -> Dict[str, Any]:
    """
    多源聚合基金“相关资讯与官方公告”。

    输出结构（可直接写入 context_snapshot）：
    {
      "items": [DisclosureItem...],
      "degraded": bool,
      "error": str|None,
      "sources_used": [...],
      "queries": [...],
    }
    """
    fund_code = (fund_code or "").strip()
    fund_name = (fund_name or "").strip() or None
    manager_name = (manager_name or "").strip() or None

    if not fund_code and not fund_name:
        return {
            "items": [],
            "degraded": True,
            "error": "missing_fund_code_or_name",
            "sources_used": [],
            "queries": [],
        }

    # 关键词组合：优先用代码，其次名称
    kw_primary = fund_code or (fund_name or "")
    kw_secondary = fund_name or fund_code
    kw_combo = f"{kw_primary} {kw_secondary}".strip()

    # cninfo：公告（权威源）
    cninfo_q = f'site:cninfo.com.cn "{fund_code}" 公告'
    if fund_name:
        cninfo_q2 = f'site:cninfo.com.cn "{fund_name}" 公告'
    else:
        cninfo_q2 = ""

    # 基金公司官网：best-effort（用管理人/公司名辅助）
    # 这里不强依赖“公司官网域名”解析（可能需要额外元数据），使用关键词 + “官网 公告”
    company_hint = manager_name or ""
    company_q = f'{kw_combo} {company_hint} 官网 公告'

    # 交易所/上金所：品类兜底
    sge_q = f'site:sge.com.cn {kw_combo} 公告' if is_gold_or_commodity else ""
    sse_q = f'site:sse.com.cn {kw_combo} 公告'
    szse_q = f'site:szse.cn {kw_combo} 公告'

    # 东方财富资讯：行业资讯（可溯源链接）
    em_news_q = f'site:eastmoney.com {kw_combo} 资讯'

    queries: List[Tuple[str, DisclosureKind, Optional[str]]] = []
    queries.append((cninfo_q, "announcement", "cninfo"))
    if cninfo_q2:
        queries.append((cninfo_q2, "announcement", "cninfo"))
    queries.append((company_q, "announcement", None))
    if sge_q:
        queries.append((sge_q, "announcement", "上金所"))
    queries.append((sse_q, "announcement", "上交所"))
    queries.append((szse_q, "announcement", "深交所"))
    queries.append((em_news_q, "industry", "东方财富"))

    items, sources_used, err = _run_queries_best_effort(queries, days=days, per_query=4)

    # 控制总量：优先公告，其次资讯
    announcements = [x for x in items if x.kind == "announcement"]
    industry = [x for x in items if x.kind != "announcement"]
    limited = (announcements + industry)[: max(1, int(limit_total))]

    degraded = False
    error = None
    if err and not limited:
        degraded = True
        error = err

    return {
        "items": [x.to_dict() for x in limited],
        "degraded": degraded,
        "error": error,
        "sources_used": sources_used,
        "queries": [q for q, _, _ in queries],
    }

