# -*- coding: utf-8 -*-
"""
场外基金报告：产品经理标准章节渲染（Markdown）。

与 `fund_decision.product_template` 配套；缺失字段时 best-effort 降级，不抛错。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def append_daily_quote_markdown(lines: List[str], pt: Dict[str, Any]) -> None:
    """📈 当日行情（基金净值 + 对标板块同步说明）"""
    dq = pt.get("daily_quote") or {}
    if not dq:
        return
    lines.extend(["### 📈 当日行情", ""])
    nav = dq.get("nav_line")
    sync = dq.get("sector_sync_line")
    if nav:
        lines.append(f"- {nav}")
    if sync:
        lines.append(f"- {sync}")
    note = dq.get("degrade_note")
    if note:
        lines.append(f"- *{note}*")
    lines.append("")


def append_sector_pm_sections_after_basis(lines: List[str], pt: Dict[str, Any]) -> None:
    """
    放在「分析依据」之后：板块技术面判定、推导逻辑。
    """
    st = pt.get("sector_technical") or {}
    if not st:
        return

    lines.extend(["### 📊 板块技术面判定（核心模块）", ""])
    if st.get("data_status") == "failed":
        lines.append(f"- **状态**: 数据获取失败 — {st.get('fail_reason', '未知原因')}")
        if st.get("mapping_note"):
            lines.append(f"- **指数→净值映射**: {st['mapping_note']}")
        lines.append("")
    else:
        for key in (
            "trend_structure",
            "macd_line",
            "volume_price_line",
            "rsi_line",
            "support_resistance_line",
        ):
            val = st.get(key)
            if val:
                label = {
                    "trend_structure": "趋势结构",
                    "macd_line": "MACD",
                    "volume_price_line": "量价",
                    "rsi_line": "RSI",
                    "support_resistance_line": "支撑位 & 压力位（指数→基金净值映射）",
                }.get(key, key)
                lines.append(f"- **{label}**: {val}")
        if st.get("mapping_note"):
            lines.append(f"- **指数→净值映射**: {st['mapping_note']}")
        lines.append("")

    deriv = pt.get("stage_derivation") or []
    if deriv:
        lines.extend(["### 🔍 技术信号→基金阶段推导逻辑", ""])
        for i, line in enumerate(deriv[:6], start=1):
            if line:
                lines.append(f"{i}. {line}")
        lines.append("")


def append_pm_disclaimer(lines: List[str], pt: Dict[str, Any]) -> None:
    disc = pt.get("disclaimer")
    if disc:
        lines.extend(["", f"*{disc}*"])
