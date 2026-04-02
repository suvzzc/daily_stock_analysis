from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from data_provider.cn_index_fetcher import fetch_cn_index_daily

logger = logging.getLogger(__name__)


def _load_registry() -> List[Dict[str, Any]]:
    path = os.path.join(os.path.dirname(__file__), "data", "sector_index_registry.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception as e:
        logger.debug("[sector_index_fetcher] load registry failed: %s", e)
        return []


def match_registry_symbol_by_keywords(
    keywords: List[str],
    top_k: int = 1,
) -> List[Dict[str, Any]]:
    """
    Best-effort keyword matcher over static registry.
    Returns top_k rows sorted by (priority desc, match_count desc).
    """
    kws = [str(k).strip() for k in (keywords or []) if str(k).strip()]
    if not kws:
        return []
    blob = " ".join(kws)
    hits: List[Tuple[int, int, Dict[str, Any]]] = []
    for row in _load_registry():
        row_kws = row.get("keywords") or []
        if not isinstance(row_kws, list) or not row_kws:
            continue
        match_count = 0
        for kw in row_kws:
            if kw and str(kw) in blob:
                match_count += 1
        if match_count <= 0:
            continue
        pri = int(row.get("priority") or 0)
        hits.append((pri, match_count, row))
    hits.sort(key=lambda x: (-x[0], -x[1]))
    return [h[2] for h in hits[: max(1, int(top_k or 1))]]


def _normalize_suffix_symbol(symbol: str) -> str:
    s = (symbol or "").strip()
    return s


def fetch_sector_daily(symbol: str, days: int = 1400) -> Optional[pd.DataFrame]:
    """
    Fetch sector/index daily bars (best-effort).

    Supported:
    - BKxxxx / 90.BKxxxx
    - sh/sz indices or codes like 399998.SZ / 000933.SH

    For other suffixes (CSI/TI/SHG), this returns None by design until dedicated adapters are added.
    """
    sym = _normalize_suffix_symbol(symbol)
    if not sym:
        return None

    # BK and CN index are handled by cn_index_fetcher
    df = fetch_cn_index_daily(sym, days=days)
    if df is not None and not df.empty:
        return df

    # Placeholder for CSI/TI/SHG adapters (to be implemented in later iterations)
    return None

