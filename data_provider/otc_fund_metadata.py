# -*- coding: utf-8 -*-
"""
OTC mutual fund metadata: classification, benchmark parsing, holdings, industry aggregation.

All functions are best-effort; failures return empty structures without raising.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

logger = logging.getLogger(__name__)

DEFAULT_BROAD_INDEX = "sh000300"
DEFAULT_MARKET_INDEX = "sh000001"
CSINDEX_PE_SYMBOL = {
    "sh000300": "000300",
    "sh000905": "000905",
    "sh000016": "000016",
    "sh000688": "000688",
    "sz399006": "399006",
}


def classify_fund_route(
    fund_name: str,
    fund_full_name: str,
    type_desc: str,
) -> str:
    """
    Return route key: index_linked | active_equity | bond_money | unknown
    """
    blob = f"{fund_name} {fund_full_name} {type_desc}".lower()
    if any(k in blob for k in ("货币", "现金", "余额宝", "理财金", "活期")):
        return "bond_money"
    if any(k in blob for k in ("纯债", "债券", "短债", "中债", "可转债", "定开债")):
        return "bond_money"
    if any(k in blob for k in ("指数", "etf联接", "etf 联接", "联接", "跟踪", "复制", "qdii")):
        return "index_linked"
    if "股票" in type_desc or "混合" in type_desc or "偏股" in blob or "灵活配置" in blob:
        return "active_equity"
    if "指数" in type_desc:
        return "index_linked"
    if any(k in fund_name for k in ("联接", "指数", "ETF", "etf")):
        return "index_linked"
    if any(k in fund_name for k in ("债", "货币", "现金")):
        return "bond_money"
    return "active_equity"


def fetch_fund_profile_xq(symbol: str) -> Dict[str, Any]:
    """
    Snowball/Danjuan fund profile (业绩比较基准, 类型, 全称).
    """
    out: Dict[str, Any] = {
        "fund_name": "",
        "fund_full_name": "",
        "type_desc": "",
        "benchmark_text": "",
        "source": "",
    }
    try:
        import akshare as ak
    except Exception:
        return out

    try:
        df = ak.fund_individual_basic_info_xq(symbol=str(symbol).strip())
        if df is None or df.empty:
            return out
        kv = dict(zip(df["item"].astype(str), df["value"].astype(str)))
        out["fund_name"] = str(kv.get("基金名称", "") or "").strip()
        out["fund_full_name"] = str(kv.get("基金全称", "") or "").strip()
        out["type_desc"] = str(kv.get("基金类型", "") or "").strip()
        out["benchmark_text"] = str(kv.get("业绩比较基准", "") or "").strip()
        out["source"] = "xq_danjuan"
    except Exception as e:
        logger.debug("[otc_fund_metadata] fund_individual_basic_info_xq failed %s: %s", symbol, e)
    return out


# Benchmark text -> index symbol (AkShare index_zh_a_hist)
_BENCHMARK_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"沪深\s*300|hs\s*300", re.I), "sh000300"),
    (re.compile(r"中证\s*500"), "sh000905"),
    (re.compile(r"中证\s*1000"), "sh000852"),
    (re.compile(r"上证\s*50|上证50"), "sh000016"),
    (re.compile(r"科创\s*50|科创板\s*50"), "sh000688"),
    (re.compile(r"创业板\s*指|创业板指"), "sz399006"),
    (re.compile(r"深证\s*成\s*指|深证成指"), "sz399001"),
    (re.compile(r"上证\s*指数|上证综指|上证指数"), "sh000001"),
    (re.compile(r"纳斯达克\s*100|纳指\s*100", re.I), "us_ndx"),
    (re.compile(r"标普\s*500", re.I), "us_spx"),
]


def parse_benchmark_index(benchmark_text: str) -> Optional[Dict[str, Any]]:
    if not benchmark_text or not str(benchmark_text).strip():
        return None
    text = str(benchmark_text).strip()
    for pat, sym in _BENCHMARK_PATTERNS:
        if pat.search(text):
            if sym.startswith("us_"):
                return {"symbol": None, "name": text[:80], "raw": text, "note": "境外基准，当前分析以A股宽基代理"}
            from data_provider.cn_index_fetcher import normalize_index_symbol

            ns = normalize_index_symbol(sym)
            return {"symbol": ns, "name": sym, "raw": text[:500]}
    # 6-digit codes like 000300.SH
    m = re.search(r"(\d{6})\.(SH|SZ|sh|sz)", text)
    if m:
        from data_provider.cn_index_fetcher import normalize_index_symbol

        code = m.group(1) + m.group(2)
        ns = normalize_index_symbol(code)
        if ns:
            return {"symbol": ns, "name": ns, "raw": text[:500]}
    m2 = re.search(r"(sh|sz)(\d{6})", text, re.I)
    if m2:
        from data_provider.cn_index_fetcher import normalize_index_symbol

        ns = normalize_index_symbol(m2.group(0))
        if ns:
            return {"symbol": ns, "name": ns, "raw": text[:500]}
    return None


def fetch_fund_stock_holdings(symbol: str) -> Tuple[pd.DataFrame, str]:
    """
    Returns (holdings_df, year_used). Columns normalized: 股票代码, 股票名称, 占净值比例, 季度
    """
    try:
        import akshare as ak
    except Exception:
        return pd.DataFrame(), ""

    year = datetime.now().year
    for y in (year, year - 1, year - 2):
        try:
            df = ak.fund_portfolio_hold_em(symbol=str(symbol).strip(), date=str(y))
            if df is not None and not df.empty:
                return df, str(y)
        except Exception as e:
            logger.debug("[otc_fund_metadata] fund_portfolio_hold_em %s %s: %s", symbol, y, e)
    return pd.DataFrame(), ""


def _holding_weight(row: Any) -> float:
    try:
        v = row.get("占净值比例", row.get("持仓占比", 0))
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return 0.0
        s = str(v).replace("%", "").strip()
        return float(s) if s else 0.0
    except Exception:
        return 0.0


def aggregate_holdings_industry(
    holdings_df: pd.DataFrame,
    get_boards_fn: Any,
) -> Dict[str, Any]:
    """
    Aggregate top holdings into pseudo-industry weights using first belong-board name per stock.
    get_boards_fn: callable(code: str) -> List[Dict] with 'name' keys
    """
    out: Dict[str, Any] = {
        "industry_weights": [],
        "top_holdings": [],
    }
    if holdings_df is None or holdings_df.empty:
        return out

    # Build a priority keyword list so that "CPO/通信设备/通信" are preferred when multiple boards exist.
    # This is critical for active_equity routing: holdings -> core sector -> sector index.
    preferred_order = [
        "CPO",
        "光模块",
        "光通信",
        "共封装",
        "算力光",
        "通信设备",
        "通信服务",
        "运营商",
        "5G",
        "通信",
    ]
    keyword_priority = preferred_order

    code_col = next((c for c in holdings_df.columns if "股票代码" in str(c) or str(c) == "code"), None)
    name_col = next((c for c in holdings_df.columns if "股票名称" in str(c) or str(c) == "name"), None)
    if code_col is None:
        return out

    industry_map: Dict[str, float] = {}
    top_rows: List[Dict[str, Any]] = []
    for _, row in holdings_df.head(15).iterrows():
        code_raw = str(row.get(code_col, "")).strip().zfill(6)[:6]
        nm = str(row.get(name_col, "")).strip() if name_col else ""
        w = _holding_weight(row.to_dict())
        top_rows.append({"code": code_raw, "name": nm, "weight_pct": w})
        boards: List[Dict[str, Any]] = []
        try:
            boards = get_boards_fn(code_raw) if get_boards_fn else []
        except Exception:
            boards = []

        board_names: List[str] = []
        for b in boards or []:
            if not isinstance(b, dict):
                continue
            nm_b = str(b.get("name", "") or "").strip()
            if nm_b:
                board_names.append(nm_b)

        # Pick the most relevant board label by keyword priority matching.
        label = ""
        if board_names:
            blob = " ".join(board_names)
            for kw in keyword_priority:
                if kw and kw in blob:
                    # Prefer the first board that contains that keyword.
                    hit = next((bn for bn in board_names if kw in bn), "")
                    if hit:
                        label = hit
                        break
        if not label and board_names:
            label = board_names[0]
        if not label:
            label = "未分类"
        industry_map[label] = industry_map.get(label, 0.0) + w

    sorted_ind = sorted(industry_map.items(), key=lambda x: -x[1])
    out["industry_weights"] = [{"industry": k, "weight_pct": round(v, 4)} for k, v in sorted_ind[:12]]
    out["top_holdings"] = top_rows[:10]
    return out


def build_fund_metadata_bundle(
    symbol: str,
    fund_name_hint: str,
    get_belong_boards: Any,
) -> Dict[str, Any]:
    """
    Full metadata for routing: profile, route, benchmark, holdings, industries, sector index guess.
    """
    profile = fetch_fund_profile_xq(symbol)
    name = fund_name_hint or profile.get("fund_name") or ""
    route = classify_fund_route(
        name,
        profile.get("fund_full_name") or "",
        profile.get("type_desc") or "",
    )
    benchmark = parse_benchmark_index(profile.get("benchmark_text") or "")

    # Index-linked / ETF联接: do NOT aggregate holdings for sector matching.
    # These products should be analyzed by their tracked index symbol directly.
    if route == "index_linked":
        holdings_df, hold_year = pd.DataFrame(), ""
        ind_agg = {"industry_weights": [], "top_holdings": []}
    else:
        holdings_df, hold_year = fetch_fund_stock_holdings(symbol)
        ind_agg = aggregate_holdings_industry(holdings_df, get_belong_boards)

    return {
        "symbol": str(symbol).strip(),
        "profile": profile,
        "route_guess": route,
        "benchmark_parsed": benchmark,
        "holdings_year": hold_year,
        "holdings_row_count": len(holdings_df),
        "industry_aggregate": ind_agg,
        "sector_index_guess": None,
        "default_broad_index": DEFAULT_BROAD_INDEX,
        "default_market_index": DEFAULT_MARKET_INDEX,
        "csindex_pe_symbol": CSINDEX_PE_SYMBOL.copy(),
    }
