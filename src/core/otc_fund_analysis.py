# -*- coding: utf-8 -*-
"""
OTC fund analysis orchestration: routing, TA, fund_decision dashboard (best-effort).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

import pandas as pd

from data_provider.cn_index_fetcher import fetch_cn_index_daily, index_df_to_trend_dataframe, normalize_index_symbol
from data_provider.otc_fund_analytics import (
    compute_nav_risk_metrics,
    compute_price_position,
    trade_levels_from_sr,
    dynamic_sl_tp_text,
    holding_concentration_metrics,
    industry_concentration_hhi,
    risk_level_from_metrics,
    trend_strength_bundle,
    triple_validation_summary,
    try_index_pe_valuation_percentile,
)
from data_provider.otc_fund_metadata import build_fund_metadata_bundle
from data_provider.otc_fund_provider import build_otc_fund_context, get_fund_nav_dataframe
from data_provider.sector_index_fetcher import match_registry_symbol_by_keywords
from src.analyzer import AnalysisResult, fill_price_position_if_needed
from src.report_language import normalize_report_language
from src.stock_analyzer import StockTrendAnalyzer, TrendAnalysisResult, TrendStatus


def _trend_structure_label(trend: Optional[TrendAnalysisResult]) -> str:
    if not trend:
        return "未知"
    ts = trend.trend_status
    if ts in (TrendStatus.STRONG_BULL, TrendStatus.BULL, TrendStatus.WEAK_BULL):
        return "多头"
    if ts in (TrendStatus.STRONG_BEAR, TrendStatus.BEAR, TrendStatus.WEAK_BEAR):
        return "空头"
    if ts == TrendStatus.CONSOLIDATION:
        return "震荡"
    return getattr(ts, "value", str(ts)) if ts is not None else "未知"


def _build_product_template(
    *,
    snapshot: Dict[str, Any],
    fund_ctx: Dict[str, Any],
    primary_index_name: str,
    underlying_symbol: Optional[str],
    idx_df_ok: bool,
    trend_primary: Optional[TrendAnalysisResult],
    ts_bundle: Dict[str, Any],
    triple: Dict[str, Any],
    trend_prediction: str,
    operation_advice: str,
) -> Dict[str, Any]:
    """
    产品经理标准输出块：重仓板块指数 TA → 推导基金阶段与策略（best-effort）。
    """
    nav = fund_ctx.get("latest_value")
    daily_pct = snapshot.get("日增长率") or snapshot.get("日涨跌幅")
    intraday_pct = snapshot.get("盘中预估涨幅") or snapshot.get("盘中涨跌幅")
    intraday_time = snapshot.get("估值时间") or snapshot.get("盘中时间")
    nav_part = ""
    if nav is not None:
        nav_part = f"最新净值约 **{nav}**"
    if daily_pct is not None and str(daily_pct).strip():
        nav_part = (nav_part + "，" if nav_part else "") + f"日涨跌 **{daily_pct}**"
    if intraday_pct is not None and str(intraday_pct).strip():
        t = f"（{intraday_time}）" if intraday_time else ""
        nav_part = (nav_part + "，" if nav_part else "") + f"盘中预估 **{intraday_pct}**{t}"
    if not nav_part:
        nav_part = "净值/涨跌（当日）数据暂缺"

    sync_line = "对标板块指数与净值节奏存在滞后；请以板块指数技术信号为主、净值为辅。"
    vstate = str(triple.get("validation_state") or "").strip()
    if vstate and vstate not in ("数据不足", "不适用"):
        sync_line = f"净值-板块-大盘验证：**{vstate}**（节奏对照，非价格预测）"

    daily_quote = {
        "nav_line": nav_part,
        "sector_sync_line": sync_line,
        "degraded": not idx_df_ok,
        "degrade_note": None if idx_df_ok else "核心板块/指数 K 线未完整获取，以下技术面为降级说明。",
    }

    mapping_note = (
        "场外基金无连续交易价格；表中支撑/压力为**板块指数点位**。基金申赎以净值为准，"
        "指数仅作阶段与节奏参考（存在调仓与跟踪误差）。"
    )

    if not idx_df_ok or trend_primary is None:
        return {
            "daily_quote": daily_quote,
            "sector_technical": {
                "data_status": "failed",
                "fail_reason": "板块指数行情数据获取失败或不足以计算技术指标",
                "trend_structure": "数据获取失败",
                "macd_line": "数据获取失败",
                "volume_price_line": "数据获取失败",
                "rsi_line": "数据获取失败",
                "support_resistance_line": "数据获取失败",
                "mapping_note": mapping_note,
            },
            "stage_derivation": [
                "板块指数数据不足 → 无法可靠映射基金技术阶段，仅保留净值与风险维度参考。",
                "无完整支撑/压力 → 不提供指数精确买卖点位，请关注季报持仓与申赎规则。",
                "待行情恢复后可重新拉取板块 K 线补齐 MACD/RSI/分位等指标。",
            ],
            "signal_summary_short": "板块数据不足",
            "core_conclusion_line": (
                f"【板块指数数据不足】→ 基金阶段难以从技术面锚定；建议以**持仓与风险**为主，"
                f"待指数数据可用后再对齐板块节奏（当前观点：{trend_prediction}）。"
            ),
            "disclaimer": "AI生成，仅供参考，不构成投资建议。",
        }

    struct = _trend_structure_label(trend_primary)
    macd_part = ts_bundle.get("macd") or {}
    div = ts_bundle.get("macd_divergence") or {}
    macd_line = "—"
    sig = macd_part.get("signal")
    st_macd = macd_part.get("status")
    if sig or st_macd:
        macd_line = f"{st_macd or ''} / 信号:{sig or '—'}"
    if div.get("signal") and str(div.get("signal")) != "无显著背离":
        macd_line += f"；背离:{div.get('signal')}"

    vol_st = getattr(trend_primary.volume_status, "value", str(trend_primary.volume_status))
    vr = trend_primary.volume_ratio_5d
    vol_line = f"{vol_st}"
    if vr and vr == vr:
        vol_line += f"（5日量比约 {vr:.2f}）"

    ob = ts_bundle.get("ob_os") or {}
    rsi_line = ob.get("rsi_summary") or "—"
    if not rsi_line or rsi_line == "—":
        rsi = ts_bundle.get("rsi") or {}
        rsi_line = f"RSI6≈{rsi.get('rsi_6', '—')} / 状态:{rsi.get('status', '—')}"

    pp = {}
    try:
        if trend_primary.support_levels:
            pp["sup"] = " / ".join([f"{float(x):.2f}" for x in trend_primary.support_levels[:2]])
        if trend_primary.resistance_levels:
            pp["res"] = " / ".join([f"{float(x):.2f}" for x in trend_primary.resistance_levels[:2]])
    except Exception:
        pass
    sr_line = ""
    if pp.get("sup"):
        sr_line += f"支撑 {pp['sup']}"
    if pp.get("res"):
        sr_line += ("；" if sr_line else "") + f"压力 {pp['res']}"
    if not sr_line:
        sr_line = "待计算"

    signal_summary = (
        f"{primary_index_name or underlying_symbol or '核心板块指数'}：趋势{struct}；"
        f"MACD/量价/RSI 见下方板块技术面模块"
    )

    stage_hint = f"与{trend_prediction}、板块节奏大致同向（净值滞后）"

    core_line = (
        f"【{primary_index_name or '核心板块指数'}：趋势{struct}；同步观察 MACD/量价/RSI】→ "
        f"基金所处阶段参考：**{stage_hint}**；总策略：**{operation_advice}**（指数信号≠申赎建议）。"
    )

    der = [
        f"板块指数呈 **{struct}** 且 MACD/RSI 见上 → 场外基金通常**滞后于板块**反映，阶段判断以「板块→风格暴露」为主。",
        f"支撑/压力为 **{underlying_symbol or primary_index_name}** 点位 → 映射为加减仓节奏参考，**非**基金净值精确买卖价。",
    ]
    alerts = triple.get("alerts") or []
    if alerts:
        der.append(f"背离/量能/验证提示：{'；'.join(str(a) for a in alerts[:3])}")
    else:
        der.append("未触发显著背离预警时：以趋势与分位为主，关注季报调仓是否偏离板块。")

    return {
        "daily_quote": daily_quote,
        "sector_technical": {
            "data_status": "ok",
            "fail_reason": None,
            "trend_structure": struct,
            "macd_line": macd_line,
            "volume_price_line": vol_line,
            "rsi_line": rsi_line,
            "support_resistance_line": sr_line,
            "mapping_note": mapping_note,
        },
        "stage_derivation": der,
        "signal_summary_short": signal_summary[:120],
        "core_conclusion_line": core_line,
        "disclaimer": "AI生成，仅供参考，不构成投资建议。",
    }

if TYPE_CHECKING:
    from src.core.pipeline import StockAnalysisPipeline

logger = logging.getLogger(__name__)


def _score_from_fund_ctx(r1y: Any, mdd: Any, vol: Any) -> int:
    score = 50
    try:
        if isinstance(r1y, (int, float)):
            score += int(max(-20, min(20, r1y * 20)))
        if isinstance(mdd, (int, float)):
            score += int(max(-20, min(20, -mdd * 20)))
        if isinstance(vol, (int, float)):
            score -= int(max(0, min(15, vol * 200)))
    except Exception:
        pass
    return max(0, min(100, score))


def _merge_trend_into_dashboard(
    inner_dash: Dict[str, Any],
    trend: TrendAnalysisResult,
    volume_note: str,
) -> None:
    dp = inner_dash.setdefault("data_perspective", {})
    ts = dp.setdefault("trend_status", {})
    ts["ma_alignment"] = trend.ma_alignment or ts.get("ma_alignment", "")
    ts["is_bullish"] = trend.trend_status in (
        TrendStatus.STRONG_BULL,
        TrendStatus.BULL,
        TrendStatus.WEAK_BULL,
    )
    ts["trend_score"] = int(trend.trend_strength) if trend.trend_strength else ts.get("trend_score", 50)
    va = dp.setdefault("volume_analysis", {})
    va["volume_ratio"] = round(trend.volume_ratio_5d, 4) if trend.volume_ratio_5d else va.get("volume_ratio")
    va["volume_status"] = getattr(trend.volume_status, "value", str(trend.volume_status))
    va["turnover_rate"] = va.get("turnover_rate", "—")
    va["volume_meaning"] = volume_note

    pp = dp.setdefault("price_position", {})
    # Populate core index technical position block (avoid all N/A for active_equity)
    try:
        pp["current_price"] = round(float(trend.current_price), 4) if trend.current_price else pp.get("current_price")
        pp["ma5"] = round(float(trend.ma5), 4) if trend.ma5 else pp.get("ma5")
        pp["ma10"] = round(float(trend.ma10), 4) if trend.ma10 else pp.get("ma10")
        pp["ma20"] = round(float(trend.ma20), 4) if trend.ma20 else pp.get("ma20")
        pp["bias_ma5"] = round(float(trend.bias_ma5), 2) if trend.bias_ma5 == trend.bias_ma5 else pp.get("bias_ma5")
        pp["bias_status"] = trend.ma_alignment or pp.get("bias_status", "")
        if trend.support_levels:
            pp["support_level"] = " / ".join([f"{float(x):.2f}" for x in trend.support_levels[:2]])
        if trend.resistance_levels:
            pp["resistance_level"] = " / ".join([f"{float(x):.2f}" for x in trend.resistance_levels[:2]])
    except Exception:
        pass


def _bond_dashboard(
    fund_name: str,
    sentiment_score: int,
    trend_prediction: str,
    operation_advice: str,
    fund_ctx: Dict[str, Any],
    nav_df: Optional[pd.DataFrame],
) -> Dict[str, Any]:
    r1y = fund_ctx.get("return_1y")
    mdd = fund_ctx.get("max_drawdown")
    vol_d = fund_ctx.get("volatility_daily")
    risk_m = compute_nav_risk_metrics(nav_df) if nav_df is not None else compute_nav_risk_metrics(pd.DataFrame())
    conc = None
    rk = risk_level_from_metrics(
        risk_m.get("max_drawdown") or mdd,
        risk_m.get("volatility_annualized"),
        conc,
    )
    banner = "本基金为债券/货币类，以下基于净值曲线与风险指标，不使用股票技术指标。"
    fund_decision = {
        "basis": banner,
        "valuation_position": {
            "band": "不适用",
            "note": "债/货基不作股票式估值分位；关注净值稳定性与回撤。",
        },
        "trend_strength": {"note": "不适用股票趋势强度模型。"},
        "risk": {
            "metrics": {**risk_m, "return_1y_proxy": r1y},
            "risk_level": rk["risk_level"],
            "reasons": rk["reasons"],
            "dynamic_sl_tp": {"stop_loss_hint": "货基/短债以持有流动性需求为主。", "take_profit_hint": "关注利率环境与信用风险公告。"},
        },
        "triple_validation": {"validation_state": "不适用", "alerts": [], "details": {}},
        "holding_quality": {"note": "债/货基持仓结构以定期报告为准（此处未展开）。"},
    }
    inner = {
        "core_conclusion": {
            "one_sentence": "以稳健与流动性为主：关注净值回撤、利率敏感性与产品费率。",
            "time_sensitivity": "不急",
            "position_advice": {
                "no_position": "按现金流需求配置货币基金或短债；注意申赎规则。",
                "has_position": "可继续持有，关注回撤是否异常扩大。",
            },
        },
        "data_perspective": {
            "trend_status": {
                "ma_alignment": "净值稳定性（近一年）",
                "is_bullish": bool(isinstance(r1y, (int, float)) and r1y > 0.02),
                "trend_score": sentiment_score,
            },
            "price_position": {
                "current_price": fund_ctx.get("latest_value"),
                "ma5": "—",
                "ma10": "—",
                "ma20": "—",
                "bias_ma5": "—",
                "bias_status": "",
                "support_level": "—",
                "resistance_level": "—",
            },
            "volume_analysis": {
                "volume_ratio": "—",
                "volume_status": "不适用",
                "turnover_rate": "—",
                "volume_meaning": "场外债/货基无上市成交量概念。",
            },
            "chip_structure": {
                "profit_ratio": "不适用",
                "avg_cost": "不适用",
                "concentration": "不适用",
                "chip_health": "不适用",
            },
        },
        "battle_plan": {
            "sniper_points": {
                "ideal_buy": "不适用股票式买卖点",
                "secondary_buy": "—",
                "stop_loss": "以产品风控与流动性为准",
                "take_profit": "目标收益率达标或资金用途变化时分批赎回",
            },
            "position_strategy": {
                "suggested_position": "按流动性需求",
                "entry_plan": "定投/分批申购，关注费率与持有期",
                "risk_control": rk["reasons"][0] if rk["reasons"] else "关注利率与信用风险",
            },
            "action_checklist": [
                "✅ 关注净值回撤与七日年化/同类排名",
                "✅ 关注申购赎回状态",
                "⚠️ 债基对利率敏感，注意市场环境",
            ],
        },
        "intelligence": {
            "market_sentiment": "债/货基舆情未单独接入",
            "earnings_expectation": "以净值表现为准",
            "latest_news": "可后续接入基金公告检索",
            "risk_alerts": [],
        },
        "fund_report_meta": {
            "fund_analysis_route": "bond_money",
            "analysis_basis_banner": banner,
            "stock_name": fund_name,
        },
        "fund_decision": fund_decision,
    }
    return {
        "stock_name": fund_name,
        "sentiment_score": sentiment_score,
        "trend_prediction": trend_prediction,
        "operation_advice": operation_advice,
        "decision_type": "hold",
        "confidence_level": "中",
        "analysis_summary": banner + f" 风险等级：{rk['risk_level']}。",
        "dashboard": inner,
    }


def run_otc_fund_analysis(
    code: str,
    pipeline: "StockAnalysisPipeline",
    effective_query_id: str,
    report_type: Any,
) -> Tuple[Optional[AnalysisResult], Dict[str, Any]]:
    """
    Build AnalysisResult and context_snapshot for one OTC fund.
    """
    fund_ctx = build_otc_fund_context(code)
    fund_name = (fund_ctx.get("name") or "").strip() or f"基金{code}"
    nav_df = get_fund_nav_dataframe(code)

    mgr = pipeline.fetcher_manager

    def _boards(c: str):
        return mgr.get_belong_boards(c)

    meta = build_fund_metadata_bundle(code, fund_name, _boards)
    route = meta.get("route_guess") or "active_equity"

    r1y = fund_ctx.get("return_1y")
    mdd = fund_ctx.get("max_drawdown")
    vol = fund_ctx.get("volatility_daily")
    sentiment_score = _score_from_fund_ctx(r1y, mdd, vol)
    if sentiment_score >= 65:
        trend_prediction, operation_advice, decision_type = "看多", "观望", "hold"
    elif sentiment_score <= 40:
        trend_prediction, operation_advice, decision_type = "看空", "观望", "hold"
    else:
        trend_prediction, operation_advice, decision_type = "震荡", "观望", "hold"

    snapshot = fund_ctx.get("snapshot") or {}

    # === Manual-trigger only: one-shot realtime valuation & (active fund) top10 holdings ===
    # Best-effort: do not raise; only enrich snapshot + context_snapshot for UI/report display.
    realtime_valuation: Dict[str, Any] = {}
    top10_holdings: Dict[str, Any] = {}
    try:
        from data_provider.fund_realtime import get_realtime_valuation, get_top10_holdings

        realtime_valuation = get_realtime_valuation(code) or {}
        # Add intraday valuation into snapshot for report daily_quote rendering.
        if realtime_valuation.get("gszzl") is not None:
            try:
                snapshot["盘中预估涨幅"] = f"{float(realtime_valuation['gszzl']):.2f}%"
            except Exception:
                snapshot["盘中预估涨幅"] = str(realtime_valuation.get("gszzl"))
        if realtime_valuation.get("gztime"):
            snapshot["估值时间"] = str(realtime_valuation.get("gztime"))
        if realtime_valuation.get("dwjz") is not None and fund_ctx.get("latest_value") is None:
            # Keep fund_ctx.latest_value consistent when AkShare snapshot is unavailable.
            try:
                fund_ctx["latest_value"] = float(realtime_valuation["dwjz"])
            except Exception:
                pass

        # Only fetch top10 holdings for active funds (index-linked funds should not use it).
        if route != "index_linked":
            top10_holdings = get_top10_holdings(code) or {}
    except Exception as e:
        snapshot["估值时间"] = snapshot.get("估值时间") or ""
        snapshot["盘中预估涨幅"] = snapshot.get("盘中预估涨幅") or ""
        realtime_valuation = {"degraded": True, "error": str(e)}

    # === Mandatory: related news & official announcements (best-effort) ===
    fund_disclosures: Dict[str, Any] = {"items": [], "degraded": True, "error": "not_fetched", "sources_used": []}
    try:
        from data_provider.fund_disclosure import fetch_fund_disclosures

        bench_raw = ""
        try:
            prof = meta.get("profile") or {}
            bench_raw = str(prof.get("benchmark_text") or "").strip()
        except Exception:
            bench_raw = ""

        is_gold_or_commodity = any(k in fund_name for k in ("黄金", "金", "商品", "原油")) or any(
            k in bench_raw.upper() for k in ("AU9999", "AU(T+D)", "GOLD")
        )
        fund_disclosures = fetch_fund_disclosures(
            fund_code=code,
            fund_name=fund_name,
            manager_name=None,
            is_gold_or_commodity=is_gold_or_commodity,
            days=30,
            limit_total=12,
        )
    except Exception as e:
        fund_disclosures = {"items": [], "degraded": True, "error": str(e), "sources_used": []}

    # === Portfolio linkage (best-effort): infer holding state for personalized advice ===
    holding_ctx: Dict[str, Any] = {"has_position": False}
    try:
        from src.services.portfolio_service import PortfolioService

        svc = PortfolioService()
        snap = svc.get_portfolio_snapshot(account_id=None, as_of=None, cost_method="avg")
        accounts = snap.get("accounts") if isinstance(snap, dict) else None
        total_equity = float(snap.get("total_equity") or 0.0) if isinstance(snap, dict) else 0.0

        held_qty = 0.0
        held_cost_weighted = 0.0
        held_mv = 0.0
        positions_found: List[Dict[str, Any]] = []
        if isinstance(accounts, list):
            for acc in accounts:
                pos = (acc or {}).get("positions") if isinstance(acc, dict) else None
                if not isinstance(pos, list):
                    continue
                for p in pos:
                    if not isinstance(p, dict):
                        continue
                    sym_p = str(p.get("symbol") or "").strip()
                    raw_code = str(code).strip()
                    fund_sym = f"FUND{raw_code}".upper()
                    if sym_p != raw_code and sym_p.upper() != fund_sym:
                        continue
                    qty = float(p.get("quantity") or 0.0)
                    avg_cost = float(p.get("avg_cost") or 0.0)
                    mv = float(p.get("market_value_base") or 0.0)
                    if qty <= 0:
                        continue
                    positions_found.append(p)
                    held_qty += qty
                    held_cost_weighted += qty * avg_cost
                    held_mv += mv

        avg_cost_all = (held_cost_weighted / held_qty) if held_qty > 0 else None
        current_nav = None
        try:
            if realtime_valuation.get("dwjz") is not None:
                current_nav = float(realtime_valuation.get("dwjz"))
            elif fund_ctx.get("latest_value") is not None:
                current_nav = float(fund_ctx.get("latest_value"))
        except Exception:
            current_nav = None

        pnl_pct = None
        if current_nav is not None and avg_cost_all and avg_cost_all > 0:
            pnl_pct = (current_nav / float(avg_cost_all)) - 1.0

        weight = (held_mv / total_equity) if total_equity > 0 and held_mv > 0 else None

        holding_ctx = {
            "has_position": bool(held_qty > 0),
            "quantity": held_qty,
            "avg_cost": avg_cost_all,
            "current_nav": current_nav,
            "pnl_pct": pnl_pct,
            "market_value_base": held_mv,
            "portfolio_weight": weight,
            "positions_found": len(positions_found),
        }
    except Exception as e:
        holding_ctx = {"has_position": False, "degraded": True, "error": str(e)}

    # Personalized operation advice (distinguish no-position vs holding, light vs heavy)
    try:
        if holding_ctx.get("has_position"):
            w = holding_ctx.get("portfolio_weight")
            pnl = holding_ctx.get("pnl_pct")
            heavy = bool(isinstance(w, (int, float)) and w >= 0.35)
            if isinstance(pnl, (int, float)):
                if pnl <= -0.10:
                    operation_advice, decision_type = ("减仓/止损", "sell" if heavy else "hold")
                elif pnl <= -0.03:
                    operation_advice, decision_type = ("控仓位，等企稳", "hold")
                elif pnl >= 0.15:
                    operation_advice, decision_type = ("分批止盈/减仓", "sell" if heavy else "hold")
                elif pnl >= 0.05:
                    operation_advice, decision_type = ("持有，逢强分批兑现", "hold")
                else:
                    operation_advice, decision_type = ("持有观察", "hold")
            else:
                operation_advice, decision_type = ("持有观察", "hold")
            if heavy and "减仓" not in str(operation_advice):
                operation_advice = f"偏重仓：{operation_advice}"
        else:
            # no position: keep conservative and aligned with trend hint
            if sentiment_score >= 65:
                operation_advice = "分批建仓（等待回撤更优）"
            elif sentiment_score <= 40:
                operation_advice = "观望（等待趋势修复）"
            else:
                operation_advice = "观望/小仓试探"
            decision_type = "hold"
    except Exception:
        pass

    def _holding_advice_text(ctx: Dict[str, Any]) -> Dict[str, str]:
        if not isinstance(ctx, dict) or not ctx.get("has_position"):
            return {
                "no_position": f"{operation_advice}；以板块/指数信号为主，满足条件再分批执行。",
                "has_position": "—",
            }
        pnl = ctx.get("pnl_pct")
        w = ctx.get("portfolio_weight")
        avg_cost = ctx.get("avg_cost")
        cur = ctx.get("current_nav")
        pnl_s = "未知"
        if isinstance(pnl, (int, float)):
            pnl_s = f"{pnl*100:.2f}%"
        w_s = "未知"
        if isinstance(w, (int, float)):
            w_s = f"{w*100:.1f}%"
        cost_s = f"{avg_cost:.4f}" if isinstance(avg_cost, (int, float)) else "—"
        cur_s = f"{cur:.4f}" if isinstance(cur, (int, float)) else "—"
        return {
            "no_position": "—",
            "has_position": f"{operation_advice}（持仓成本≈{cost_s}，当前≈{cur_s}，浮盈亏≈{pnl_s}，组合占比≈{w_s}）",
        }

    if route == "bond_money":
        pack = _bond_dashboard(
            fund_name, sentiment_score, trend_prediction, operation_advice, fund_ctx, nav_df
        )
        try:
            pack["dashboard"]["core_conclusion"]["position_advice"] = _holding_advice_text(holding_ctx)
            pack["dashboard"]["fund_report_meta"]["holding_context"] = holding_ctx
            # Push markdown path only has access to dashboard, so keep a copy here (still best-effort).
            pack["dashboard"]["fund_report_meta"]["fund_disclosures"] = fund_disclosures
        except Exception:
            pass
        result = AnalysisResult(
            code=code,
            name=fund_name,
            sentiment_score=sentiment_score,
            trend_prediction=trend_prediction,
            operation_advice=operation_advice,
            decision_type=decision_type,
            confidence_level="中",
            report_language=normalize_report_language(getattr(pipeline.config, "report_language", "zh")),
            dashboard=pack["dashboard"],
            analysis_summary=pack["analysis_summary"],
            market_snapshot={
                "当前价": fund_ctx.get("latest_value"),
                "日增长率": snapshot.get("日增长率") or None,
                "申购状态": snapshot.get("申购状态") or None,
                "赎回状态": snapshot.get("赎回状态") or None,
                "手续费": snapshot.get("手续费") or None,
                "行情来源": "AkShare-EM",
            },
            success=True,
            query_id=effective_query_id,
        )
        ctx_snap = {
            "fund_context": fund_ctx,
            "fund_metadata": meta,
            "asset_type": "fund",
            "fund_nav_available": nav_df is not None and not nav_df.empty,
            "realtime_valuation": realtime_valuation,
            "top10_holdings": top10_holdings,
            "fund_disclosures": fund_disclosures,
            "holding_context": holding_ctx,
        }
        try:
            price = None
            chg = None
            if realtime_valuation.get("dwjz") is not None:
                price = float(realtime_valuation.get("dwjz"))
            elif fund_ctx.get("latest_value") is not None:
                price = float(fund_ctx.get("latest_value"))
            if realtime_valuation.get("gszzl") is not None:
                chg = float(realtime_valuation.get("gszzl"))
            ctx_snap["enhanced_context"] = {"realtime": {"price": price, "change_pct": chg}}
        except Exception:
            pass
        return result, ctx_snap

    trend_analyzer: StockTrendAnalyzer = pipeline.trend_analyzer
    underlying_symbol: Optional[str] = None
    underlying_label = ""
    analysis_basis = "nav"
    sector_symbols: List[Dict[str, Any]] = []
    sector_match_meta: Dict[str, Any] = {}
    idx_df_raw: Optional[pd.DataFrame] = None
    trend_primary: Optional[TrendAnalysisResult] = None
    ta_df_with_macd: Optional[pd.DataFrame] = None
    trend_secondary: Optional[TrendAnalysisResult] = None
    ta_df_with_macd_secondary: Optional[pd.DataFrame] = None

    if route == "index_linked":
        # === Index fund / ETF联接: resolve tracked index first (NO holdings aggregation) ===
        prof = meta.get("profile") or {}
        benchmark_text = str(prof.get("benchmark_text") or "").strip()
        type_desc = str(prof.get("type_desc") or "").strip()
        full_name = str(prof.get("fund_full_name") or "").strip()

        # 1) Prefer explicit benchmark parsing (broad indices / SH/SZ codes).
        bp = meta.get("benchmark_parsed") or {}
        underlying_symbol = bp.get("symbol")
        tracked_index_name = bp.get("name") if isinstance(bp, dict) else None

        # 2) If benchmark doesn't resolve to a concrete symbol, match static registry by fund name / benchmark keywords.
        if not underlying_symbol:
            reg_hits = match_registry_symbol_by_keywords(
                [fund_name, full_name, benchmark_text],
                top_k=2,
            )
            sector_match_meta["registry_hits"] = reg_hits
            if reg_hits:
                hit0 = reg_hits[0]
                sym = hit0.get("symbol")
                if sym:
                    underlying_symbol = str(sym)
                    tracked_index_name = str(hit0.get("label") or hit0.get("name") or sym)
                    sector_match_meta["index_registry_match"] = hit0

        # 3) Fallback ONLY when we truly cannot match tracked index
        if underlying_symbol:
            analysis_basis = "index"
            tracked_label = tracked_index_name or underlying_symbol
            if "联接" in fund_name or "联接" in full_name or "ETF" in fund_name.upper():
                fund_kind = "ETF联接基金"
            elif "指数" in (type_desc or ""):
                fund_kind = "指数型基金"
            else:
                fund_kind = "指数/联接基金"
            underlying_label = f"{fund_kind}，跟踪标的指数：{tracked_label}（{underlying_symbol}）"
        else:
            # Allowed as last resort, but must be explicit.
            underlying_symbol = meta.get("default_broad_index")
            analysis_basis = "index"
            underlying_label = "未匹配到跟踪标的指数，暂以沪深300走势作参考（仅兜底）"
            sector_match_meta["index_fallback_reason"] = {
                "reason": "no_tracked_index_matched",
                "fund_name": fund_name,
                "benchmark_text": benchmark_text[:200],
            }

        # Need 5y window for percentile position; fetch longer history.
        idx_df_raw = fetch_cn_index_daily(underlying_symbol or "", days=1400)
        if idx_df_raw is not None:
            ta_df = index_df_to_trend_dataframe(idx_df_raw)
            if not ta_df.empty:
                trend_primary = trend_analyzer.analyze(ta_df, underlying_symbol or "index")
                ta_df_with_macd = trend_analyzer.compute_indicator_frame(ta_df)
    else:
        analysis_basis = "sector"
        industry_weights = meta.get("industry_aggregate", {}).get("industry_weights", [])
        top_industries = [x.get("industry") for x in industry_weights if x.get("industry")]
        top_industries = top_industries[:2]

        ind_label = "、".join(top_industries) if top_industries else "混合"

        # 0) Prefer static registry (keywords + priority) for core sector.
        # This is a non-binding, best-effort mapping: holdings keywords -> representative sector index symbol.
        reg_hits = match_registry_symbol_by_keywords(top_industries, top_k=2)
        sector_match_meta["registry_hits"] = reg_hits
        for rh in reg_hits:
            sym = rh.get("symbol")
            if sym:
                sector_symbols.append(
                    {"symbol": sym, "name": rh.get("label") or rh.get("name") or sym, "role": "core_sector"}
                )

        # No keyword-json fallback. Registry is the only industry->index mapping source.
        # If matching fails, fall back directly to broad index (best-effort, stable).

        broad = meta.get("default_broad_index")
        if broad and all(s.get("symbol") != broad for s in sector_symbols):
            # Use explicit name for common broad indices.
            broad_name_map = {
                "sh000300": "沪深300",
                "sh000905": "中证500",
                "sh000001": "上证指数",
                "sz399006": "创业板指",
                "sh000016": "上证50",
                "sh000852": "中证1000",
            }
            bname = broad_name_map.get(str(broad).lower(), "宽基参考")
            sector_symbols.append({"symbol": broad, "name": f"{bname}({str(broad).lower()})" if bname != "宽基参考" else "宽基参考", "role": "broad"})

        if not sector_symbols and broad:
            # Ensure we always have a primary index symbol for downstream TA (best-effort).
            broad_name_map = {
                "sh000300": "沪深300",
                "sh000905": "中证500",
                "sh000001": "上证指数",
                "sz399006": "创业板指",
                "sh000016": "上证50",
                "sh000852": "中证1000",
            }
            bname = broad_name_map.get(str(broad).lower(), "宽基参考")
            sector_symbols.append(
                {
                    "symbol": broad,
                    "name": f"{bname}({str(broad).lower()})" if bname != "宽基参考" else "宽基参考",
                    "role": "core_sector",
                }
            )

        seen = set()
        uniq: List[Dict[str, Any]] = []
        for s in sector_symbols:
            sym = s.get("symbol")
            if not sym or sym in seen:
                continue
            seen.add(sym)
            uniq.append(s)
        sector_symbols = uniq[:2]
        if sector_symbols:
            sym0 = sector_symbols[0]["symbol"]
            idx_df_raw = fetch_cn_index_daily(sym0, days=1400)
            underlying_symbol = sym0
            name0 = sector_symbols[0].get("name", sym0)
            if len(sector_symbols) >= 2:
                sym1 = sector_symbols[1]["symbol"]
                name1 = sector_symbols[1].get("name", sym1)
            else:
                sym1 = None
                name1 = "宽基对照"

            # Make broad index name explicit (avoid vague "宽基参考")
            broad_name_map = {
                "sh000300": "沪深300",
                "sh000905": "中证500",
                "sh000001": "上证指数",
                "sz399006": "创业板指",
                "sh000016": "上证50",
                "sh000852": "中证1000",
            }
            if sym1 and str(sym1).lower() in broad_name_map:
                name1 = f"{broad_name_map[str(sym1).lower()]}({str(sym1).lower()})"

            underlying_label = f"核心持仓偏向 {ind_label}，以下以 {name0} 指数（主）与 {name1} 指数作参考"
            sector_match_meta["final_symbols"] = sector_symbols
            sector_match_meta["top_industries"] = top_industries
            sector_match_meta["registry_json"] = "data_provider/data/sector_index_registry.json"

            if idx_df_raw is not None:
                ta_df = index_df_to_trend_dataframe(idx_df_raw)
                if not ta_df.empty:
                    trend_primary = trend_analyzer.analyze(ta_df, sym0)
                    ta_df_with_macd = trend_analyzer.compute_indicator_frame(ta_df)

            # Secondary core sector (for best-effort comparison)
            if sym1:
                idx_df_secondary_raw = fetch_cn_index_daily(sym1, days=1400)
                if idx_df_secondary_raw is not None and not idx_df_secondary_raw.empty:
                    ta_df2 = index_df_to_trend_dataframe(idx_df_secondary_raw)
                    if not ta_df2.empty:
                        trend_secondary = trend_analyzer.analyze(ta_df2, sym1)
                        ta_df_with_macd_secondary = trend_analyzer.compute_indicator_frame(ta_df2)

    banner = ""
    if analysis_basis == "index":
        banner = f"该基金为指数/联接类产品：{underlying_label}。以下为指数技术分析，可作为基金操作参考（非承诺收益）。"
    else:
        banner = f"该基金为主动权益/混合类：{underlying_label}。以下为板块指数技术分析，可作为走势参考（基金有调仓与跟踪误差）。"

    inner_dash: Dict[str, Any] = {
        "core_conclusion": {
            "one_sentence": (
                trend_primary.signal_reasons[0]
                if trend_primary and trend_primary.signal_reasons
                else "综合净值与标的指数/板块走势，建议结合自身风险偏好决策。"
            ),
            "time_sensitivity": "中等",
            "position_advice": {
                "no_position": "可分批建仓或等待回撤后再介入。",
                "has_position": "可持有并跟踪标的指数与净值偏离。",
            },
        },
        "data_perspective": {
            "trend_status": {
                "ma_alignment": "基金净值趋势(近一年)",
                "is_bullish": bool(isinstance(r1y, (int, float)) and r1y > 0.05),
                "trend_score": sentiment_score,
            },
            "price_position": {
                "current_price": fund_ctx.get("latest_value"),
                "ma5": "N/A",
                "ma10": "N/A",
                "ma20": "N/A",
                "bias_ma5": "N/A",
                "bias_status": "",
                "support_level": "N/A",
                "resistance_level": "N/A",
            },
            "volume_analysis": {
                "volume_ratio": "N/A",
                "volume_status": "指数成交额参考",
                "turnover_rate": "N/A",
                "volume_meaning": "联接/指数类产品可参考标的指数量能；场外基金本身无上市成交量。",
            },
            "chip_structure": {
                "profit_ratio": "N/A",
                "avg_cost": "N/A",
                "concentration": "N/A",
                "chip_health": "N/A",
            },
        },
        "battle_plan": {
            "sniper_points": {
                "ideal_buy": "N/A",
                "secondary_buy": "N/A",
                "stop_loss": "N/A",
                "take_profit": "N/A",
            },
            "position_strategy": {
                "suggested_position": "3成",
                "entry_plan": "分批定投或回撤加仓",
                "risk_control": "若回撤显著扩大或偏离标的指数，降低仓位",
            },
            "action_checklist": [
                "✅ 关注近一年收益/回撤/波动",
                "✅ 关注申购/赎回状态与费率",
                "⚠️ 注意跟踪误差与季报持仓变化",
            ],
        },
        "intelligence": {
            "market_sentiment": "基金舆情可后续接入",
            "earnings_expectation": "以净值与基准对照为准",
            "latest_news": "未检索基金新闻",
            "risk_alerts": [],
        },
        "fund_report_meta": {
            "fund_analysis_route": route,
            "analysis_basis_banner": banner,
            "underlying_symbol": underlying_symbol,
            "analysis_basis": analysis_basis,
            "stock_name": fund_name,
        },
    }
    try:
        inner_dash["core_conclusion"]["position_advice"] = _holding_advice_text(holding_ctx)
        inner_dash["fund_report_meta"]["holding_context"] = holding_ctx
    except Exception:
        pass

    result = AnalysisResult(
        code=code,
        name=fund_name,
        sentiment_score=sentiment_score,
        trend_prediction=trend_prediction,
        operation_advice=operation_advice,
        decision_type=decision_type,
        confidence_level="中",
        report_language=normalize_report_language(getattr(pipeline.config, "report_language", "zh")),
        dashboard=inner_dash,
        analysis_summary=banner[:200],
        market_snapshot={
            "当前价": fund_ctx.get("latest_value"),
            "日增长率": snapshot.get("日增长率") or None,
            "申购状态": snapshot.get("申购状态") or None,
            "赎回状态": snapshot.get("赎回状态") or None,
            "手续费": snapshot.get("手续费") or None,
            "行情来源": "AkShare-EM",
        },
        success=True,
        query_id=effective_query_id,
    )

    vol_note = inner_dash["data_perspective"]["volume_analysis"]["volume_meaning"]
    if trend_primary is not None and trend_primary.ma5 > 0:
        _merge_trend_into_dashboard(inner_dash, trend_primary, vol_note)
        fill_price_position_if_needed(result, trend_primary, None)

    # Valuation & fund_decision
    val_pos: Dict[str, Any] = {}
    if idx_df_raw is not None and not idx_df_raw.empty and "close" in idx_df_raw.columns:
        try:
            val_pos = compute_price_position(idx_df_raw["close"])
        except Exception as e:
            val_pos = {"percentile": None, "band": "未知", "note": f"价格分位计算失败: {e}"}
    else:
        val_pos = {"percentile": None, "band": "未知", "note": "未获取到核心板块/指数行情数据，无法计算价格分位（best-effort）"}
    pe_extra = None
    if underlying_symbol and meta.get("csindex_pe_symbol"):
        pe_extra = try_index_pe_valuation_percentile(
            normalize_index_symbol(str(underlying_symbol)) or str(underlying_symbol),
            meta["csindex_pe_symbol"],
        )

    mkt_df = fetch_cn_index_daily(meta.get("default_market_index") or "sh000001", days=800)

    triple_primary = triple_validation_summary(nav_df, idx_df_raw, mkt_df)
    # Optional secondary sector (active_equity only); for best-effort, we only analyze when we have a second index.
    triple_secondary = None
    if route == "active_equity" and len(sector_symbols) >= 2:
        sec_sym = sector_symbols[1].get("symbol")
        if sec_sym:
            sec_df = fetch_cn_index_daily(sec_sym, days=400)
            if sec_df is not None and not sec_df.empty:
                triple_secondary = triple_validation_summary(nav_df, sec_df, mkt_df)

    if triple_secondary:
        worst = {"共振": 0, "部分一致": 1, "背离": 2}
        state_candidates = [triple_primary.get("validation_state"), triple_secondary.get("validation_state")]
        validation_state = max(state_candidates, key=lambda x: worst.get(x, 1))
        alerts = list({*(triple_primary.get("alerts") or []), *(triple_secondary.get("alerts") or [])})
        details = dict(triple_primary.get("details") or {})
        for k, v in (triple_secondary.get("details") or {}).items():
            details[f"secondary_{k}"] = v
        triple = {
            "validation_state": validation_state,
            "alerts": alerts,
            "details": details,
        }
    else:
        triple = triple_primary

    risk_m_nav = compute_nav_risk_metrics(nav_df) if nav_df is not None else {}
    if route == "index_linked":
        # Index funds: do not compute Top10/HHI from fund holdings (misleading for index-linked products).
        hq = {"note": "指数型/ETF联接基金无需计算Top10/HHI（成分随指数调整）。"}
        ind_hhi = {}
        conc_ratio = None
    else:
        top_h = meta.get("industry_aggregate", {}).get("top_holdings", [])
        hq = holding_concentration_metrics(top_h)
        ind_hhi = industry_concentration_hhi(meta.get("industry_aggregate", {}).get("industry_weights", []))
        conc_ratio = (hq.get("top10_weight_pct") or 0) / 100.0
    rk = risk_level_from_metrics(
        risk_m_nav.get("max_drawdown") or mdd,
        risk_m_nav.get("volatility_annualized"),
        conc_ratio,
    )

    ts_bundle: Dict[str, Any]
    ts_bundle = (
        trend_strength_bundle(ta_df_with_macd, trend_primary)
        if ta_df_with_macd is not None and trend_primary is not None
        else {"note": "趋势强度数据不足"}
    )
    if ta_df_with_macd_secondary is not None and trend_secondary is not None:
        ts_bundle["secondary"] = trend_strength_bundle(ta_df_with_macd_secondary, trend_secondary)
    sltp = dynamic_sl_tp_text(
        trend_primary if trend_primary is not None and trend_primary.ma5 > 0 else None
    )

    valuation_percentile = pe_extra or None
    fund_decision = {
        "basis": banner,
        "valuation_position": {
            "price_percentile": val_pos,  # 用于“按板块/指数价格历史分位判断当前位置”
            "valuation_percentile": valuation_percentile,  # 用于“指数估值（PE）分位”
            "note": "位置判断：价格分位为主；指数类如能获取 PE 历史分位则用于更贴近估值的低估/合理/高估标记（best-effort）。",
        },
        "trend_strength": ts_bundle,
        "risk": {
            "metrics": risk_m_nav,
            "risk_level": rk["risk_level"],
            "reasons": rk["reasons"],
            "dynamic_sl_tp": sltp,
        },
        "triple_validation": triple,
        "holding_quality": {**hq, **ind_hhi},
    }
    primary_index_name = ""
    if sector_symbols:
        primary_index_name = str(
            sector_symbols[0].get("name") or sector_symbols[0].get("symbol") or ""
        )
    if not primary_index_name:
        primary_index_name = str(underlying_symbol or "")
    idx_ok = bool(
        idx_df_raw is not None
        and not idx_df_raw.empty
        and trend_primary is not None
    )
    product_template = _build_product_template(
        snapshot=snapshot,
        fund_ctx=fund_ctx,
        primary_index_name=primary_index_name,
        underlying_symbol=underlying_symbol,
        idx_df_ok=idx_ok,
        trend_primary=trend_primary,
        ts_bundle=ts_bundle,
        triple=triple,
        trend_prediction=trend_prediction,
        operation_advice=operation_advice,
    )
    fund_decision["product_template"] = product_template
    inner_dash["core_conclusion"]["one_sentence"] = product_template.get(
        "core_conclusion_line", inner_dash["core_conclusion"].get("one_sentence", "")
    )
    inner_dash["fund_decision"] = fund_decision
    try:
        inner_dash.setdefault("fund_report_meta", {})["fund_disclosures"] = fund_disclosures
    except Exception:
        pass

    if trend_primary is not None and trend_primary.ma5 > 0:
        sp = trend_primary.support_levels or []
        rp = trend_primary.resistance_levels or []
        levels = trade_levels_from_sr(trend_primary.current_price, sp, rp)
        inner_dash["battle_plan"]["sniper_points"] = {
            "ideal_buy": f"{levels['ideal_buy']:.2f}" if levels.get("ideal_buy") else "参考支撑位附近",
            "secondary_buy": f"{levels['secondary_buy']:.2f}" if levels.get("secondary_buy") else "—",
            "stop_loss": f"{levels['stop_loss']:.2f}" if levels.get("stop_loss") else sltp.get("stop_loss_hint", "—")[:80],
            "take_profit": (
                f"{levels['target_1']:.2f} / {levels['target_2']:.2f}"
                if levels.get("target_1") and levels.get("target_2")
                else sltp.get("take_profit_hint", "—")[:80]
            ),
        }
    else:
        # Avoid empty N/A without hiding the failure reason.
        inner_dash["battle_plan"]["sniper_points"] = {
            "ideal_buy": "—",
            "secondary_buy": "—",
            "stop_loss": "—",
            "take_profit": "—",
            "note": "核心板块/指数行情数据不足，无法生成支撑/压力与操作点位（best-effort）。",
        }

    ctx_snap = {
        "fund_context": fund_ctx,
        "fund_metadata": meta,
        "asset_type": "fund",
        "underlying_symbol": underlying_symbol,
        "analysis_basis": analysis_basis,
        "sector_match": sector_match_meta,
        "fund_nav_available": nav_df is not None and not nav_df.empty,
        "realtime_valuation": realtime_valuation,
        "top10_holdings": top10_holdings,
        "fund_disclosures": fund_disclosures,
        "holding_context": holding_ctx,
    }
    try:
        price = None
        chg = None
        if realtime_valuation.get("dwjz") is not None:
            price = float(realtime_valuation.get("dwjz"))
        elif fund_ctx.get("latest_value") is not None:
            price = float(fund_ctx.get("latest_value"))
        if realtime_valuation.get("gszzl") is not None:
            chg = float(realtime_valuation.get("gszzl"))
        ctx_snap["enhanced_context"] = {"realtime": {"price": price, "change_pct": chg}}
    except Exception:
        pass

    result.dashboard = inner_dash
    result.analysis_summary = (
        f"{banner[:120]}… 风险等级：{rk['risk_level']}；"
        f"位置：{(valuation_percentile or {}).get('band') or (val_pos.get('band', '未知') if val_pos else '未知')}；"
        f"验证：{triple.get('validation_state', '')}。"
    )

    return result, ctx_snap
