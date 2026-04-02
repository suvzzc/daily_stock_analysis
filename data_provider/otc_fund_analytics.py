# -*- coding: utf-8 -*-
"""
OTC fund decision analytics: percentiles, risk, divergence, triple validation (best-effort).
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


def _percentile_rank_last(series: pd.Series) -> Optional[float]:
    s = pd.to_numeric(series, errors="coerce").dropna()
    if s.empty or len(s) < 30:
        return None
    last = float(s.iloc[-1])
    arr = s.values.astype(float)
    return float(np.mean(arr <= last) * 100.0)


def valuation_band_from_percentile(pct: Optional[float]) -> Tuple[str, str]:
    if pct is None:
        return "未知", "数据不足，无法计算历史分位"
    if pct < 30:
        return "低估", f"当前处于近五年约 {pct:.1f}% 分位（偏低区域）"
    if pct > 70:
        return "高估", f"当前处于近五年约 {pct:.1f}% 分位（偏高区域）"
    return "合理", f"当前处于近五年约 {pct:.1f}% 分位（中性区域）"


def compute_price_position(close: pd.Series, years: int = 5) -> Dict[str, Any]:
    """Rolling window price percentile (trading days ~ years * 250)."""
    out: Dict[str, Any] = {"percentile": None, "band": "未知", "note": ""}
    if close is None or close.empty:
        out["note"] = "无价格序列"
        return out
    window = min(len(close), max(60, years * 250))
    seg = close.iloc[-window:]
    pct = _percentile_rank_last(seg)
    band, note = valuation_band_from_percentile(pct)
    out["percentile"] = round(pct, 2) if pct is not None else None
    out["band"] = band
    out["note"] = note + "；基于指数/板块收盘价历史分位，非盈利预测。"
    return out


def try_index_pe_valuation_percentile(
    index_symbol: str,
    csindex_map: Dict[str, str],
) -> Optional[Dict[str, Any]]:
    """
    Best-effort compute index PE percentile for position judgment.

    Uses `ak.stock_index_pe_lg` (legulegu) when the index is in its supported set.
    This avoids relying on CSI "Hxxxxxx" code mapping, which may differ across sources.
    """
    try:
        import akshare as ak
    except Exception:
        return None

    # Map our normalized A-share index codes to legulegu supported names.
    # Examples supported in ak.stock_index_pe_lg:
    # {"上证50", "沪深300", "中证500", "中证1000", "上证红利", "中证100", "上证180", "中证800", ...}
    key = (index_symbol or "").strip().lower()
    pe_name_map = {
        "sh000016": "上证50",
        "sh000300": "沪深300",
        "sh000905": "中证500",
        "sh000852": "中证1000",
        "sh000015": "上证红利",
        "sh000903": "中证100",
        "sh000010": "上证180",
        "sh000906": "中证800",
    }

    pe_name = pe_name_map.get(key)
    if not pe_name:
        return None

    try:
        df = ak.stock_index_pe_lg(symbol=pe_name)
    except Exception as e:
        logger.debug("[otc_fund_analytics] stock_index_pe_lg failed: %s", e)
        return None

    if df is None or df.empty:
        return None

    pe_col = None
    for cand in ("滚动市盈率", "滚动市盈率中位数", "ttmPe", "tTmPe"):
        if cand in df.columns:
            pe_col = cand
            break
    if pe_col is None:
        return None

    pe = pd.to_numeric(df[pe_col], errors="coerce").dropna()
    if len(pe) < 40:
        return None

    pct = _percentile_rank_last(pe)
    band, note = valuation_band_from_percentile(pct)
    return {
        "metric": pe_col,
        "percentile": round(pct, 2) if pct is not None else None,
        "band": band,
        "note": note + f"（PE({pe_name}) best-effort）",
        "latest_pe": float(pe.iloc[-1]) if len(pe) else None,
    }


def compute_nav_risk_metrics(nav_df: pd.DataFrame) -> Dict[str, Any]:
    """nav_df: columns date, value (nav or synthetic curve)."""
    out: Dict[str, Any] = {
        "max_drawdown": None,
        "volatility_annualized": None,
        "sharpe_like": None,
    }
    if nav_df is None or nav_df.empty or "value" not in nav_df.columns:
        return out
    v = pd.to_numeric(nav_df["value"], errors="coerce").dropna()
    if len(v) < 10:
        return out
    peak = v.cummax()
    dd = ((v / peak) - 1.0).min()
    out["max_drawdown"] = float(dd) if pd.notna(dd) else None
    ret = v.pct_change().dropna()
    if not ret.empty:
        vol = float(ret.std())
        out["volatility_annualized"] = float(vol * np.sqrt(252)) if vol else None
        mu = float(ret.mean())
        if vol and vol > 1e-8:
            out["sharpe_like"] = float((mu / vol) * np.sqrt(252))
    return out


def risk_level_from_metrics(mdd: Optional[float], vol_ann: Optional[float], concentration: Optional[float]) -> Dict[str, Any]:
    score = 0
    reasons: List[str] = []
    if mdd is not None:
        if mdd < -0.25:
            score += 2
            reasons.append("历史最大回撤较大")
        elif mdd < -0.15:
            score += 1
            reasons.append("回撤中等")
    if vol_ann is not None:
        if vol_ann > 0.35:
            score += 2
            reasons.append("年化波动率偏高")
        elif vol_ann > 0.22:
            score += 1
            reasons.append("波动率中等")
    if concentration is not None and concentration > 0.5:
        score += 1
        reasons.append("重仓集中度较高")
    if score >= 4:
        level = "高"
    elif score >= 2:
        level = "中"
    else:
        level = "低"
    return {"risk_level": level, "reasons": reasons or ["风险指标整体温和"]}


def detect_macd_divergence(df: pd.DataFrame, lookback: int = 30) -> Dict[str, Any]:
    """
    Lightweight MACD vs price divergence on last `lookback` bars (heuristic).
    Expects columns: close, MACD_DIF (from StockTrendAnalyzer pipeline).
    """
    out: Dict[str, Any] = {"signal": "无显著背离", "reliability": "低", "detail": ""}
    if df is None or len(df) < lookback + 5:
        return out
    seg = df.iloc[-lookback:].copy()
    if "MACD_DIF" not in seg.columns:
        return out
    price = seg["close"].astype(float).tail(15)
    dif = seg["MACD_DIF"].astype(float).tail(15)
    if len(price) < 10:
        return out
    x = np.arange(len(price))
    try:
        p_slope = float(np.polyfit(x, price.values, 1)[0])
        d_slope = float(np.polyfit(x, dif.values, 1)[0])
    except Exception:
        return out
    if p_slope > 0 and d_slope < 0 and float(price.iloc[-1]) > float(price.iloc[0]):
        out["signal"] = "顶背离嫌疑"
        out["reliability"] = "中"
        out["detail"] = "价格仍抬升而 MACD 快线斜率向下，需结合量能确认（启发式）。"
        return out
    if p_slope < 0 and d_slope > 0 and float(price.iloc[-1]) < float(price.iloc[0]):
        out["signal"] = "底背离嫌疑"
        out["reliability"] = "中"
        out["detail"] = "价格走弱而 MACD 快线斜率向上，需结合量能确认（启发式）。"
        return out
    return out


def breakout_verdict(df: pd.DataFrame) -> Dict[str, Any]:
    """Simple breakout classification using last 20d range and volume."""
    out: Dict[str, Any] = {"verdict": "待观察", "detail": ""}
    if df is None or len(df) < 25:
        return out
    seg = df.iloc[-25:]
    close = seg["close"].astype(float)
    vol = seg["volume"].astype(float)
    hi20 = float(close.iloc[:-1].max())
    last = float(close.iloc[-1])
    vma5 = float(vol.iloc[-6:-1].mean()) if len(vol) >= 6 else float(vol.mean())
    vlast = float(vol.iloc[-1])
    if last > hi20 * 1.002 and vma5 > 0 and vlast > vma5 * 1.15:
        out["verdict"] = "突破待确认"
        out["detail"] = "收盘创近20日新高且量能放大，需后续几日确认是否有效站稳。"
    elif last > hi20 * 1.002:
        out["verdict"] = "假突破嫌疑"
        out["detail"] = "价格创新高但量能未明显配合，警惕回落。"
    return out


def dynamic_sl_tp_text(trend: Any) -> Dict[str, str]:
    """Human-readable SL/TP hints from TrendAnalysisResult-like object."""
    out = {"stop_loss_hint": "", "take_profit_hint": ""}
    if trend is None:
        return out
    tr = trend.__dict__ if hasattr(trend, "__dict__") else trend
    sup = tr.get("support_levels") or []
    res = tr.get("resistance_levels") or []
    cur = tr.get("current_price")
    if sup:
        out["stop_loss_hint"] = f"参考支撑约 {sup[0]:.2f}（跌破则趋势走弱风险上升）"
    if res and cur:
        out["take_profit_hint"] = f"参考压力约 {res[0]:.2f}（接近时可分批兑现）"
    if not out["stop_loss_hint"]:
        out["stop_loss_hint"] = "以关键均线/前低作为风控参考（数据不足时仅作定性）。"
    if not out["take_profit_hint"]:
        out["take_profit_hint"] = "以前高/压力带作为止盈观察位。"
    return out


def trade_levels_from_sr(
    current: Optional[float],
    supports: List[float],
    resistances: List[float],
) -> Dict[str, Any]:
    """
    Derive concrete reference levels from support/resistance (best-effort).
    Returns numeric levels for downstream report rendering.
    """
    cur = None
    try:
        cur = float(current) if current is not None else None
    except Exception:
        cur = None

    sup = [float(x) for x in (supports or []) if isinstance(x, (int, float)) and x > 0]
    res = [float(x) for x in (resistances or []) if isinstance(x, (int, float)) and x > 0]
    sup = sorted(list(dict.fromkeys(sup)), reverse=True)
    res = sorted(list(dict.fromkeys(res)))

    s1 = sup[0] if sup else None
    s2 = sup[1] if len(sup) > 1 else None
    r1 = res[0] if res else None
    r2 = res[1] if len(res) > 1 else None

    # Conservative: buy near first support; stop-loss below it; targets at resistances.
    buy = s1
    stop = None
    if s1:
        stop = round(s1 * 0.97, 4)  # 3% buffer below key support (heuristic)
    elif cur:
        stop = round(cur * 0.93, 4)

    target1 = r1
    target2 = r2
    if not target1 and cur and s1:
        # If no resistance found, use risk-reward 1.5R / 2.5R from stop distance.
        r_dist = max(0.0001, (cur - (stop or (cur * 0.93))))
        target1 = round(cur + 1.5 * r_dist, 4)
        target2 = round(cur + 2.5 * r_dist, 4)

    return {
        "ideal_buy": buy,
        "secondary_buy": s2,
        "stop_loss": stop,
        "target_1": target1,
        "target_2": target2,
        "note": "基于板块指数支撑/压力的参考点位（启发式），非投资建议。",
    }


def align_nav_index_returns(
    nav_df: pd.DataFrame,
    index_df: pd.DataFrame,
) -> Tuple[pd.Series, pd.Series]:
    """Return (nav_ret, idx_ret) daily aligned on date intersection."""
    if nav_df is None or index_df is None or nav_df.empty or index_df.empty:
        return pd.Series(dtype=float), pd.Series(dtype=float)
    n = nav_df.copy()
    n["date"] = pd.to_datetime(n["date"], errors="coerce").dt.normalize()
    ix = index_df.copy()
    ix["date"] = pd.to_datetime(ix["date"], errors="coerce").dt.normalize()
    n = n.dropna(subset=["date"]).set_index("date")["value"].astype(float)
    ix = ix.dropna(subset=["date"]).set_index("date")["close"].astype(float)
    common = n.index.intersection(ix.index)
    if len(common) < 15:
        return pd.Series(dtype=float), pd.Series(dtype=float)
    n2 = n.loc[common].pct_change().dropna()
    i2 = ix.loc[common].pct_change().dropna()
    common2 = n2.index.intersection(i2.index)
    return n2.loc[common2], i2.loc[common2]


def triple_validation_summary(
    nav_df: pd.DataFrame,
    sector_index_df: Optional[pd.DataFrame],
    market_index_df: Optional[pd.DataFrame],
) -> Dict[str, Any]:
    """
    Compare recent cumulative returns and correlation (60 common days best-effort).
    """
    alerts: List[str] = []
    state = "数据不足"

    if nav_df is None or nav_df.empty:
        return {"validation_state": state, "alerts": ["净值序列不足，跳过三层验证"], "details": {}}

    nav_work = nav_df.rename(columns={"date": "date"}).copy()
    if "date" not in nav_work.columns:
        return {"validation_state": state, "alerts": ["净值缺少日期列"], "details": {}}

    details: Dict[str, Any] = {}

    if sector_index_df is not None and not sector_index_df.empty:
        nr, sr = align_nav_index_returns(nav_work, sector_index_df)
        if len(nr) >= 20:
            c = float(nr.tail(60).corr(sr.tail(60))) if len(nr) >= 20 else float(nr.corr(sr))
            details["nav_sector_corr_60d"] = round(c, 4)
            cr_nav = float((1 + nr.tail(60)).prod() - 1.0) if len(nr) >= 60 else float((1 + nr).prod() - 1.0)
            cr_sec = float((1 + sr.tail(60)).prod() - 1.0) if len(sr) >= 60 else float((1 + sr).prod() - 1.0)
            details["nav_ret_window"] = round(cr_nav, 4)
            details["sector_ret_window"] = round(cr_sec, 4)
            if cr_nav + 0.08 < cr_sec:
                alerts.append("近阶段基金净值涨幅明显落后于代表板块指数，注意跟踪误差或调仓滞后。")
            if c < 0.35:
                alerts.append("净值与板块指数走势相关性偏低，可能存在风格漂移或持仓与板块代理不一致。")
            if (cr_nav < 0 and cr_sec > 0) or (cr_nav + 0.05 < cr_sec and cr_nav < 0):
                alerts.append("资金/仓位对板块上行响应偏弱，可能出现‘跑输板块’现象。")

    if market_index_df is not None and not market_index_df.empty:
        nr2, mr = align_nav_index_returns(nav_work, market_index_df)
        if len(nr2) >= 20:
            c2 = float(nr2.tail(60).corr(mr.tail(60)))
            details["nav_market_corr_60d"] = round(c2, 4)

    if not details:
        return {"validation_state": "数据不足", "alerts": alerts or ["指数数据不足"], "details": details}

    if alerts:
        state = "背离"
    elif details.get("nav_sector_corr_60d", 1) > 0.65:
        state = "共振"
    else:
        state = "部分一致"

    return {"validation_state": state, "alerts": alerts, "details": details}


def holding_concentration_metrics(top_holdings: List[Dict[str, Any]]) -> Dict[str, Any]:
    hhi = 0.0
    top10 = 0.0
    for h in top_holdings or []:
        w = float(h.get("weight_pct") or 0) / 100.0
        top10 += w
        hhi += w * w
    return {
        "top10_weight_pct": round(top10 * 100.0, 2),
        "hhi_pct": round(hhi * 10000.0, 2),
        "note": "HHI 为持仓赫芬达尔指数（百分比平方和×10000 量级示意）。",
    }


def industry_concentration_hhi(industry_weights: List[Dict[str, Any]]) -> Dict[str, Any]:
    hhi = 0.0
    for it in industry_weights or []:
        w = float(it.get("weight_pct") or 0) / 100.0
        hhi += w * w
    return {"industry_hhi_pct": round(hhi * 10000.0, 2)}


def ob_os_summary_from_trend(trend: Any) -> Dict[str, Any]:
    if trend is None:
        return {"rsi_summary": "未计算", "note": ""}
    tr = trend.__dict__ if hasattr(trend, "__dict__") else trend
    rsi6 = tr.get("rsi_6")
    sig = str(tr.get("rsi_signal", "") or "")
    if rsi6 is None:
        return {"rsi_summary": "未计算", "note": ""}
    try:
        r = float(rsi6)
    except Exception:
        return {"rsi_summary": "未计算", "note": ""}
    zone = "中性"
    if r >= 70:
        zone = "超买区域"
    elif r <= 30:
        zone = "超卖区域"
    return {"rsi_summary": f"RSI(6)≈{r:.1f}（{zone}）", "rsi_signal": sig, "note": "RSI 为动量参考，非买卖指令。"}


def trend_strength_bundle(df: pd.DataFrame, trend: Any) -> Dict[str, Any]:
    div = detect_macd_divergence(df)
    brk = breakout_verdict(df)
    ob = ob_os_summary_from_trend(trend)
    tr = trend.__dict__ if hasattr(trend, "__dict__") else (trend or {})
    strength = tr.get("trend_strength")
    score = tr.get("signal_score")
    return {
        "trend_strength": strength,
        "signal_score": score,
        "macd": {
            "dif": tr.get("macd_dif"),
            "dea": tr.get("macd_dea"),
            "bar": tr.get("macd_bar"),
            "status": getattr(tr.get("macd_status"), "value", tr.get("macd_status")),
            "signal": tr.get("macd_signal"),
        },
        "rsi": {
            "rsi_6": tr.get("rsi_6"),
            "rsi_12": tr.get("rsi_12"),
            "rsi_24": tr.get("rsi_24"),
            "status": getattr(tr.get("rsi_status"), "value", tr.get("rsi_status")),
            "signal": tr.get("rsi_signal"),
        },
        "macd_divergence": div,
        "breakout": brk,
        "ob_os": ob,
        "reliability_note": "多项指标为启发式合成，请结合基本面与资金属性使用。",
    }
