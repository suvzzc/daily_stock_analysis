from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

import pandas as pd

logger = logging.getLogger(__name__)

_OPEN_FUND_DAILY_CACHE: Optional[Tuple[float, pd.DataFrame]] = None
_FUND_NAME_CACHE: Optional[Tuple[float, pd.DataFrame]] = None
_CACHE_TTL_SECONDS = 6 * 60 * 60  # 6 hours


@dataclass(frozen=True)
class FundSeries:
    symbol: str
    series_type: str  # "nav" | "cum_nav" | "cum_return"
    df: pd.DataFrame  # columns: date (datetime64), value (float), extra(optional)


def _to_float(x: Any) -> Optional[float]:
    try:
        if x is None:
            return None
        s = str(x).strip()
        if s in {"", "-", "--", "None", "nan", "NaN"}:
            return None
        return float(s)
    except Exception:
        return None


def _compute_max_drawdown(values: pd.Series) -> Optional[float]:
    if values is None or values.empty:
        return None
    v = values.astype(float)
    peak = v.cummax()
    dd = (v / peak) - 1.0
    return float(dd.min())


def _compute_volatility(daily_returns: pd.Series) -> Optional[float]:
    if daily_returns is None or daily_returns.dropna().empty:
        return None
    return float(daily_returns.dropna().std())


def _normalize_series(df: pd.DataFrame, date_col: str, value_col: str) -> pd.DataFrame:
    out = df[[date_col, value_col]].copy()
    out.columns = ["date", "value"]
    out["date"] = pd.to_datetime(out["date"], errors="coerce")
    out["value"] = pd.to_numeric(out["value"], errors="coerce")
    out = out.dropna(subset=["date", "value"]).sort_values("date")
    return out


def fetch_open_fund_series(symbol: str, period: str = "1年") -> Optional[FundSeries]:
    """
    Fetch OTC open-end fund time series via AkShare.

    Tries (in order):
    - 单位净值走势 (net worth trend)
    - 累计净值走势 (cumulative net worth trend)
    - 累计收益率走势 (cumulative return trend)

    Returns None when all attempts fail.
    """
    try:
        import akshare as ak
    except Exception as e:
        logger.warning(f"[FundProvider] AkShare not available: {e}")
        return None

    attempts: Tuple[Tuple[str, str, str], ...] = (
        ("单位净值走势", "净值日期", "单位净值"),
        ("累计净值走势", "净值日期", "累计净值"),
        ("累计收益率走势", "日期", "累计收益率"),
    )

    for indicator, date_col, value_col in attempts:
        try:
            df = ak.fund_open_fund_info_em(symbol=str(symbol), indicator=indicator, period=period)
            if df is None or df.empty:
                continue
            norm = _normalize_series(df, date_col=date_col, value_col=value_col)
            if norm.empty:
                continue
            stype = "nav" if indicator == "单位净值走势" else ("cum_nav" if indicator == "累计净值走势" else "cum_return")
            return FundSeries(symbol=str(symbol), series_type=stype, df=norm)
        except Exception as e:
            logger.debug(f"[FundProvider] {symbol} indicator={indicator} failed: {e}")
            continue

    return None


def fetch_open_fund_snapshot(symbol: str) -> Optional[Dict[str, Any]]:
    """
    Fetch latest snapshot fields from AkShare open-fund daily table.
    """
    try:
        import akshare as ak
        global _OPEN_FUND_DAILY_CACHE
        now = datetime.now().timestamp()
        if _OPEN_FUND_DAILY_CACHE is not None and (now - _OPEN_FUND_DAILY_CACHE[0]) < _CACHE_TTL_SECONDS:
            df = _OPEN_FUND_DAILY_CACHE[1]
        else:
            df = ak.fund_open_fund_daily_em()
            if df is not None and not df.empty:
                _OPEN_FUND_DAILY_CACHE = (now, df)
        if df is None or df.empty:
            return None
        sym = str(symbol).strip()
        hit = df[df["基金代码"].astype(str).str.strip() == sym]
        if hit.empty:
            return None
        row = hit.iloc[0].to_dict()
        return row
    except Exception as e:
        logger.debug(f"[FundProvider] open_fund_daily snapshot failed for {symbol}: {e}")
        return None


def build_otc_fund_context(symbol: str, name: Optional[str] = None) -> Dict[str, Any]:
    """
    Build a lightweight context dict for LLM analysis/reporting.

    This intentionally mirrors the "best-effort" philosophy: return partial
    fields when some data sources fail.
    """
    context: Dict[str, Any] = {
        "asset_type": "fund",
        "symbol": str(symbol).strip(),
        "name": name or "",
        "generated_at": datetime.now().isoformat(),
    }

    series = fetch_open_fund_series(symbol, period="1年")
    if series is not None:
        df = series.df.copy()
        context["series_type"] = series.series_type
        context["series_points"] = len(df)
        latest_value = float(df["value"].iloc[-1])
        context["latest_value"] = latest_value

        values = df["value"].astype(float)
        # Compute metrics depending on series semantics.
        if series.series_type == "cum_return":
            # Eastmoney cumulative return is typically a percentage value.
            # Convert to equity curve to derive drawdown/volatility.
            curve = 1.0 + (values / 100.0)
            daily_returns = curve.pct_change()
            context["volatility_daily"] = _compute_volatility(daily_returns)
            context["max_drawdown"] = _compute_max_drawdown(curve)
            context["return_1y"] = float(values.iloc[-1] / 100.0) if len(values) >= 1 else None
        else:
            daily_returns = values.pct_change()
            context["volatility_daily"] = _compute_volatility(daily_returns)
            context["max_drawdown"] = _compute_max_drawdown(values)
            context["return_1y"] = float(values.iloc[-1] / values.iloc[0] - 1.0) if len(values) >= 2 and values.iloc[0] != 0 else None

        # Keep a small tail for prompt/inspection.
        tail = df.tail(60).copy()
        tail["date"] = tail["date"].dt.strftime("%Y-%m-%d")
        context["series_tail"] = tail.to_dict(orient="records")
    else:
        context["series_type"] = "unknown"
        context["series_points"] = 0

    snapshot = fetch_open_fund_snapshot(symbol)
    if snapshot:
        context["snapshot"] = {
            "基金简称": str(snapshot.get("基金简称", "")).strip(),
            "日增长值": _to_float(snapshot.get("日增长值")),
            "日增长率": str(snapshot.get("日增长率", "")).strip(),
            "申购状态": str(snapshot.get("申购状态", "")).strip(),
            "赎回状态": str(snapshot.get("赎回状态", "")).strip(),
            "手续费": str(snapshot.get("手续费", "")).strip(),
        }
        if not context.get("name") and context["snapshot"].get("基金简称"):
            context["name"] = context["snapshot"]["基金简称"]

    return context


def get_fund_nav_dataframe(symbol: str, period: str = "1年") -> Optional[pd.DataFrame]:
    """
    Return fund NAV / return series as DataFrame with columns date, value (for analytics).
    """
    series = fetch_open_fund_series(symbol, period=period)
    if series is None:
        return None
    return series.df.copy()

