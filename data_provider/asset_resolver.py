from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from src.services.name_to_code_resolver import resolve_name_to_code

from .base import canonical_stock_code, normalize_stock_code, ETF_PREFIXES

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResolvedAsset:
    asset_type: str  # "stock" | "fund"
    code: str
    name: Optional[str] = None
    confidence: str = "high"  # "high" | "medium" | "low"


def _contains_cjk(text: str) -> bool:
    return any("\u3400" <= ch <= "\u9fff" for ch in (text or ""))


def _looks_like_cn_6_digit(raw: str) -> bool:
    s = (raw or "").strip()
    return len(s) == 6 and s.isdigit()

def _try_parse_forced_fund_query(raw: str) -> Optional[str]:
    """
    Allow users to force OTC fund resolution even when numeric codes are ambiguous.

    Accepted forms:
    - fund:000198
    - 基金:000198
    - 基金000198
    - fund 000198
    """
    s = (raw or "").strip()
    if not s:
        return None
    lower = s.lower()
    prefixes = ("fund:", "基金:", "基金", "fund ")
    for p in prefixes:
        if lower.startswith(p):
            rest = s[len(p):].strip()
            # keep only the first token
            token = rest.split()[0] if rest else ""
            token = token.strip()
            if _looks_like_cn_6_digit(token):
                return token
            return None
    return None


def _try_parse_forced_stock_query(raw: str) -> Optional[str]:
    """
    Allow users to force stock resolution when numeric codes are ambiguous.

    Accepted forms:
    - stock:600519
    - 股票:600519
    - 股票600519
    - stock 600519
    """
    s = (raw or "").strip()
    if not s:
        return None
    lower = s.lower()
    prefixes = ("stock:", "股票:", "股票", "stock ")
    for p in prefixes:
        if lower.startswith(p):
            rest = s[len(p):].strip()
            token = rest.split()[0] if rest else ""
            token = token.strip()
            if _looks_like_cn_6_digit(token):
                return token
            # Allow non-6-digit tickers too (HK/US)
            if token:
                return token
            return None
    return None


def _is_cn_etf_code(code: str) -> bool:
    normalized = normalize_stock_code(code)
    return normalized.isdigit() and len(normalized) == 6 and normalized.startswith(ETF_PREFIXES)


def _resolve_fund_by_name(query: str) -> Optional[ResolvedAsset]:
    """
    Resolve an OTC fund by name using Eastmoney fund name list (AkShare).

    This is best-effort and may return None when:
    - AkShare is unavailable
    - The fund name list request fails
    - No match found
    """
    q = (query or "").strip()
    if not q or not _contains_cjk(q):
        return None
    try:
        import akshare as ak

        df = ak.fund_name_em()
        if df is None or df.empty:
            return None

        # Common columns in AkShare fund_name_em:
        # - 基金代码
        # - 基金简称
        # - 基金类型
        code_col = None
        name_col = None
        for col in df.columns:
            c = str(col)
            if c in {"基金代码", "代码", "symbol"}:
                code_col = col
            if c in {"基金简称", "基金名称", "name"}:
                name_col = col
        if code_col is None:
            code_col = df.columns[0]
        if name_col is None and len(df.columns) > 1:
            name_col = df.columns[1]

        # Prefer exact match first, then contains match.
        exact = df[df[name_col].astype(str).str.strip() == q] if name_col is not None else None
        target_df = exact if exact is not None and not exact.empty else None
        if target_df is None and name_col is not None:
            contains = df[df[name_col].astype(str).str.contains(q, na=False)]
            if not contains.empty:
                target_df = contains

        if target_df is None or target_df.empty:
            return None

        row = target_df.iloc[0].to_dict()
        code = str(row.get(code_col, "")).strip()
        name = str(row.get(name_col, "")).strip() if name_col is not None else None
        if not code:
            return None

        return ResolvedAsset(asset_type="fund", code=code, name=name, confidence="medium")
    except Exception as e:
        logger.debug(f"[AssetResolver] fund_name_em resolve failed: {e}")
        return None


def _probe_otc_fund_code(code: str) -> bool:
    """
    Best-effort probe: treat code as OTC fund if Eastmoney open-fund API returns data.
    """
    try:
        import akshare as ak

        df = ak.fund_open_fund_info_em(symbol=str(code), indicator="单位净值走势", period="1月")
        return df is not None and not df.empty
    except Exception as e:
        logger.debug(f"[AssetResolver] fund probe failed for {code}: {e}")
        return False


def resolve_asset(query: str) -> ResolvedAsset:
    """
    Resolve user input into a stock/ETF or OTC fund.

    Rules (conservative, ordered):
    1) If query resolves to a known stock code via existing name->code resolver, return stock.
    2) If query looks like CN ETF code, return stock (ETF).
    3) If query is a 6-digit CN code, probe whether it's an OTC fund; if yes return fund else stock.
    4) If query contains CJK and does not resolve to stock, try resolve as fund name.
    5) Fallback: treat as stock code/ticker.
    """
    raw = (query or "").strip()
    if not raw:
        return ResolvedAsset(asset_type="stock", code="", confidence="low")

    # 0) Explicit forced fund query
    forced_fund_code = _try_parse_forced_fund_query(raw)
    if forced_fund_code:
        return ResolvedAsset(asset_type="fund", code=forced_fund_code, confidence="high")

    # 0.5) Explicit forced stock query
    forced_stock_code = _try_parse_forced_stock_query(raw)
    if forced_stock_code:
        return ResolvedAsset(
            asset_type="stock",
            code=canonical_stock_code(normalize_stock_code(forced_stock_code)),
            confidence="high",
        )

    # 1) Ambiguous 6-digit: probe OTC fund first (do NOT short-circuit to stock).
    # Many OTC open-end funds are also 6-digit numeric codes.
    if _looks_like_cn_6_digit(raw):
        normalized = normalize_stock_code(raw)
        if _is_cn_etf_code(normalized):
            return ResolvedAsset(asset_type="stock", code=canonical_stock_code(normalized), confidence="high")
        # Default behavior: treat as stock unless user explicitly forces fund:
        # - avoid misclassifying A-share stock codes as OTC funds when codes overlap.
        return ResolvedAsset(asset_type="stock", code=canonical_stock_code(normalized), confidence="medium")

    # 2) Stock name->code (A shares via AkShare fallback, plus local mapping)
    stock_code = resolve_name_to_code(raw)
    if stock_code:
        return ResolvedAsset(asset_type="stock", code=canonical_stock_code(stock_code), confidence="high")

    # 3) ETF fast path (still analyzed as stock/ETF)
    if _is_cn_etf_code(raw):
        return ResolvedAsset(asset_type="stock", code=canonical_stock_code(normalize_stock_code(raw)), confidence="high")

    # 4) Fund name resolution (CJK)
    fund = _resolve_fund_by_name(raw)
    if fund:
        return fund

    # 5) Fallback
    return ResolvedAsset(asset_type="stock", code=canonical_stock_code(raw), confidence="low")

