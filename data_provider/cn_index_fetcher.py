# -*- coding: utf-8 -*-
"""
A-share index daily OHLCV for OTC fund analysis (best-effort).

Uses AkShare index_zh_a_hist; normalizes to columns expected by StockTrendAnalyzer:
date, open, high, low, close, volume, amount, pct_chg.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

import pandas as pd

logger = logging.getLogger(__name__)

_CONCEPT_NAME_CACHE: Optional[Tuple[float, pd.DataFrame]] = None
_CONCEPT_CACHE_TTL_SECONDS = 6 * 60 * 60  # 6 hours
_BOARD_DAILY_CACHE: Dict[str, Tuple[float, pd.DataFrame]] = {}
_BOARD_CACHE_TTL_SECONDS = 30 * 60  # 30 minutes (avoid frequent upstream calls)
_BOARD_DISK_CACHE_DIR = os.path.join(os.path.dirname(__file__), "data", "cache")
_BOARD_DISK_CACHE_MAX_AGE_SECONDS = 24 * 60 * 60  # 24 hours
_CSI_DAILY_CACHE: Dict[str, Tuple[float, pd.DataFrame]] = {}
_CSI_CACHE_TTL_SECONDS = 30 * 60  # 30 minutes


def _normalize_board_symbol(symbol: str) -> str:
    s = (symbol or "").strip()
    if not s:
        return ""
    s2 = s.replace(".", "").replace("90", "").strip()
    s2 = s2.upper()
    if s2.startswith("BK") and len(s2) >= 6:
        digits = re.sub(r"\D", "", s2)
        if len(digits) >= 4:
            return "BK" + digits[-4:]
    return ""

def _strip_suffix_code(symbol: str) -> str:
    s = (symbol or "").strip()
    if not s:
        return ""
    # e.g. H30184.CSI -> H30184
    m = re.match(r"^([A-Za-z0-9]{4,12})\.(CSI|TI|SHG)$", s, re.I)
    if m:
        return m.group(1).upper()
    return s.upper()


def _eastmoney_suggest_secid(query: str) -> Optional[str]:
    """
    Resolve query (code or name) -> Eastmoney secid (e.g. '2.H30184').

    Uses public suggest endpoint:
    https://searchapi.eastmoney.com/api/suggest/get?input=H30184&type=14
    """
    q = (query or "").strip()
    if not q:
        return None
    try:
        import json
        import urllib.parse
        import urllib.request

        params = {"input": q, "type": "14"}
        url = "https://searchapi.eastmoney.com/api/suggest/get?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "application/json,text/plain,*/*",
                "Connection": "close",
            },
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read().decode("utf-8", "ignore")
        obj = json.loads(raw)
        data = ((obj.get("QuotationCodeTable") or {}).get("Data") or []) if isinstance(obj, dict) else []
        if not data:
            return None
        # Prefer exact code match first
        q_u = q.upper()
        exact = next((x for x in data if str(x.get("Code") or "").upper() == q_u), None)
        row = exact or data[0]
        code = str(row.get("Code") or "").strip()
        mkt = str(row.get("MktNum") or "").strip()
        if not code or not mkt:
            return None
        return f"{mkt}.{code}"
    except Exception as e:
        logger.debug("[cn_index_fetcher] eastmoney suggest failed %s: %s", query, e)
        return None


def fetch_cn_csi_index_daily(symbol: str, days: int = 1400) -> Optional[pd.DataFrame]:
    """
    Fetch CSI index daily bars via Eastmoney search + push2his kline API (best-effort).

    Example:
    - H30184.CSI -> suggest secid '2.H30184' -> kline daily
    """
    raw = (symbol or "").strip()
    if not raw:
        return None

    code = _strip_suffix_code(raw)
    if not code:
        return None

    now = datetime.now().timestamp()
    hit = _CSI_DAILY_CACHE.get(code)
    if hit is not None and (now - hit[0]) < _CSI_CACHE_TTL_SECONDS:
        dfc = hit[1]
        if dfc is not None and not dfc.empty:
            if days and len(dfc) > days:
                return dfc.iloc[-days:].reset_index(drop=True)
            return dfc.copy()

    secid = _eastmoney_suggest_secid(code) or _eastmoney_suggest_secid(raw)
    if not secid:
        return None

    try:
        import json
        import urllib.parse
        import urllib.request
        import time

        params = {
            "secid": secid,
            "fields1": "f1,f2,f3,f4,f5,f6",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
            "klt": "101",
            "fqt": "0",
            "beg": "0",
            "end": "20500101",
            "lmt": str(max(days, 3000) if days else 3000),
        }
        url = "https://push2his.eastmoney.com/api/qt/stock/kline/get?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "application/json,text/plain,*/*",
                "Connection": "close",
            },
        )
        # retry small backoff
        last_exc: Optional[Exception] = None
        for attempt in range(1, 6):
            try:
                with urllib.request.urlopen(req, timeout=8) as resp:
                    raw_txt = resp.read().decode("utf-8", "ignore")
                obj = json.loads(raw_txt)
                klines = (obj.get("data") or {}).get("klines") if isinstance(obj, dict) else None
                if not klines:
                    return None
                rows = []
                for k in klines:
                    parts = str(k).split(",")
                    if len(parts) < 7:
                        continue
                    rows.append(
                        {
                            "date": parts[0],
                            "open": parts[1],
                            "close": parts[2],
                            "high": parts[3],
                            "low": parts[4],
                            "volume": parts[5],
                            "amount": parts[6],
                        }
                    )
                if not rows:
                    return None
                df2 = pd.DataFrame(rows)
                df2["date"] = pd.to_datetime(df2["date"], errors="coerce")
                for c in ("open", "high", "low", "close", "volume", "amount"):
                    df2[c] = pd.to_numeric(df2[c], errors="coerce")
                df2 = df2.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)
                if df2.empty or len(df2) < 20:
                    return None
                df2["pct_chg"] = df2["close"].pct_change().fillna(0.0) * 100.0
                out = df2[["date", "open", "high", "low", "close", "volume", "amount", "pct_chg"]]
                _CSI_DAILY_CACHE[code] = (datetime.now().timestamp(), out.copy())
                if days and len(out) > days:
                    return out.iloc[-days:].reset_index(drop=True)
                return out
            except Exception as e:
                last_exc = e
                time.sleep(min(1.2, 0.2 * (2 ** (attempt - 1))))
        if last_exc is not None:
            logger.debug("[cn_index_fetcher] CSI push2his failed %s(%s): %s", code, secid, last_exc)
        return None
    except Exception as e:
        logger.debug("[cn_index_fetcher] fetch CSI failed %s: %s", symbol, e)
        return None


def _disk_cache_path(board_symbol: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_]+", "_", board_symbol or "")
    return os.path.join(_BOARD_DISK_CACHE_DIR, f"board_{safe}.parquet")


def _load_board_disk_cache(board_symbol: str) -> Optional[pd.DataFrame]:
    try:
        path = _disk_cache_path(board_symbol)
        if not os.path.exists(path):
            return None
        mtime = os.path.getmtime(path)
        if (datetime.now().timestamp() - mtime) > _BOARD_DISK_CACHE_MAX_AGE_SECONDS:
            return None
        df = pd.read_parquet(path)
        if df is None or df.empty:
            return None
        # Basic schema guard
        required = {"date", "open", "high", "low", "close"}
        if not required.issubset(set(df.columns)):
            return None
        df = df.copy()
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df = df.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)
        return df
    except Exception:
        return None


def _save_board_disk_cache(board_symbol: str, df: pd.DataFrame) -> None:
    try:
        if df is None or df.empty:
            return
        os.makedirs(_BOARD_DISK_CACHE_DIR, exist_ok=True)
        path = _disk_cache_path(board_symbol)
        df.to_parquet(path, index=False)
    except Exception:
        return


def _get_concept_name_from_bk(symbol_bk: str) -> Optional[str]:
    """
    Resolve BKxxxx -> concept name via ak.stock_board_concept_name_em (best-effort).
    """
    sym = _normalize_board_symbol(symbol_bk)
    if not sym:
        return None
    try:
        import akshare as ak
    except Exception:
        return None

    global _CONCEPT_NAME_CACHE
    now = datetime.now().timestamp()
    try:
        if _CONCEPT_NAME_CACHE is not None and (now - _CONCEPT_NAME_CACHE[0]) < _CONCEPT_CACHE_TTL_SECONDS:
            df = _CONCEPT_NAME_CACHE[1]
        else:
            df = ak.stock_board_concept_name_em()
            if df is not None and not df.empty:
                _CONCEPT_NAME_CACHE = (now, df)
        if df is None or df.empty:
            return None
    except Exception as e:
        logger.debug("[cn_index_fetcher] stock_board_concept_name_em failed: %s", e)
        return None

    # Typical columns: 板块名称, 板块代码, ...
    code_col = next((c for c in df.columns if str(c).strip() in {"板块代码", "代码", "板块代码 "}), None)
    name_col = next((c for c in df.columns if str(c).strip() in {"板块名称", "名称", "板块名称 "}), None)
    if code_col is None or name_col is None:
        return None

    try:
        hit = df[df[code_col].astype(str).str.upper().str.strip() == sym]
        if hit is None or hit.empty:
            return None
        nm = str(hit.iloc[0][name_col]).strip()
        return nm or None
    except Exception:
        return None


def _normalize_em_board_hist(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    """
    Normalize Eastmoney concept board daily hist to standard columns:
    date, open, high, low, close, volume, amount, pct_chg.
    """
    if df is None or df.empty:
        return None
    col_map: Dict[str, str] = {}
    for c in df.columns:
        cs = str(c).strip()
        if cs in ("日期", "date", "Date"):
            col_map[c] = "date"
        elif cs in ("开盘", "open"):
            col_map[c] = "open"
        elif cs in ("收盘", "close"):
            col_map[c] = "close"
        elif cs in ("最高", "high"):
            col_map[c] = "high"
        elif cs in ("最低", "low"):
            col_map[c] = "low"
        elif cs in ("成交量", "volume"):
            col_map[c] = "volume"
        elif cs in ("成交额", "amount"):
            col_map[c] = "amount"
        elif cs in ("涨跌幅", "pct_chg", "涨跌幅度"):
            col_map[c] = "pct_chg"

    work = df.rename(columns=col_map)
    required = {"date", "open", "high", "low", "close"}
    if not required.issubset(set(work.columns)):
        return None

    work = work.copy()
    work["date"] = pd.to_datetime(work["date"], errors="coerce")
    work = work.dropna(subset=["date", "close"])
    for c in ("open", "high", "low", "close"):
        work[c] = pd.to_numeric(work[c], errors="coerce")
    if "volume" in work.columns:
        work["volume"] = pd.to_numeric(work["volume"], errors="coerce").fillna(0.0)
    else:
        work["volume"] = 0.0
    if "amount" in work.columns:
        work["amount"] = pd.to_numeric(work["amount"], errors="coerce").fillna(0.0)
    else:
        work["amount"] = 0.0
    if "pct_chg" not in work.columns:
        work["pct_chg"] = work["close"].pct_change() * 100.0
        work["pct_chg"] = work["pct_chg"].fillna(0.0)
    else:
        work["pct_chg"] = pd.to_numeric(work["pct_chg"], errors="coerce").fillna(0.0)

    work = work.sort_values("date").reset_index(drop=True)
    if len(work) < 20:
        return None
    return work[["date", "open", "high", "low", "close", "volume", "amount", "pct_chg"]]


def fetch_cn_concept_board_daily(symbol: str, days: int = 1400) -> Optional[pd.DataFrame]:
    """
    Fetch Eastmoney concept board daily bars by BK code or concept name.
    """
    try:
        import akshare as ak
    except Exception as e:
        ak = None
        logger.debug("[cn_index_fetcher] AkShare not available: %s", e)

    raw = (symbol or "").strip()
    if not raw:
        return None

    bk_cache_key = _normalize_board_symbol(raw)
    if bk_cache_key:
        hit = _BOARD_DAILY_CACHE.get(bk_cache_key)
        if hit is not None and (datetime.now().timestamp() - hit[0]) < _BOARD_CACHE_TTL_SECONDS:
            dfc = hit[1]
            if dfc is not None and not dfc.empty:
                if days and len(dfc) > days:
                    return dfc.iloc[-days:].reset_index(drop=True)
                return dfc.copy()
        # Disk cache fallback (when memory cache is cold or upstream is flaky)
        disk_df = _load_board_disk_cache(bk_cache_key)
        if disk_df is not None and not disk_df.empty:
            _BOARD_DAILY_CACHE[bk_cache_key] = (datetime.now().timestamp(), disk_df.copy())
            if days and len(disk_df) > days:
                return disk_df.iloc[-days:].reset_index(drop=True)
            return disk_df.copy()

    concept_name = None
    bk = _normalize_board_symbol(raw)
    if bk:
        concept_name = _get_concept_name_from_bk(bk)
        # As a last resort, some akshare versions accept BK code directly.
        concept_name = concept_name or bk
    else:
        concept_name = raw

    # 1) Prefer AkShare when available
    if ak is not None:
        try:
            df = ak.stock_board_concept_hist_em(symbol=concept_name, adjust="")
            norm = _normalize_em_board_hist(df)
            if norm is not None and not norm.empty:
                if days and len(norm) > days:
                    norm = norm.iloc[-days:].reset_index(drop=True)
                return norm
        except Exception as e:
            logger.debug("[cn_index_fetcher] stock_board_concept_hist_em failed %s: %s", concept_name, e)

    # 2) Fallback: Eastmoney push2his API by BK secid
    bk = _normalize_board_symbol(raw)
    if not bk:
        return None
    try:
        import json
        import urllib.parse
        import urllib.request
        import time

        # Eastmoney kline endpoint for boards:
        # secid=90.BKxxxx, klt=101 daily, fqt=0 no adjust
        params = {
            "secid": f"90.{bk}",
            "fields1": "f1,f2,f3,f4,f5,f6",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
            "klt": "101",
            "fqt": "0",
            "beg": "0",
            "end": "20500101",
            "lmt": str(max(days, 3000) if days else 3000),
        }
        url = "https://push2his.eastmoney.com/api/qt/stock/kline/get?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "application/json,text/plain,*/*",
                "Referer": "https://quote.eastmoney.com/",
                "Connection": "close",
            },
        )
        payload = None
        last_err = None
        t0 = time.time()
        for i in range(3):
            try:
                with urllib.request.urlopen(req, timeout=8) as resp:
                    raw_bytes = resp.read()
                payload = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
                last_err = None
                break
            except Exception as e:
                last_err = e
                # short backoff to survive transient disconnect / throttling
                time.sleep(min(1.2, 0.3 * (2 ** i)))
                if (time.time() - t0) > 12:
                    break
                continue
        if payload is None:
            raise last_err or RuntimeError("empty payload")
        data = (payload or {}).get("data") or {}
        klines = data.get("klines") or []
        if not klines:
            return None
        rows = []
        for it in klines:
            # Example: "2026-04-02,10.00,10.10,10.20,9.90,123456,789000000,..."
            parts = str(it).split(",")
            if len(parts) < 7:
                continue
            rows.append(
                {
                    "date": parts[0],
                    "open": parts[1],
                    "close": parts[2],
                    "high": parts[3],
                    "low": parts[4],
                    "volume": parts[5],
                    "amount": parts[6],
                    # pct_chg can be computed later
                }
            )
        if not rows:
            return None
        df2 = pd.DataFrame(rows)
        df2["date"] = pd.to_datetime(df2["date"], errors="coerce")
        for c in ("open", "high", "low", "close", "volume", "amount"):
            df2[c] = pd.to_numeric(df2[c], errors="coerce")
        df2 = df2.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)
        if df2.empty or len(df2) < 20:
            return None
        df2["pct_chg"] = df2["close"].pct_change().fillna(0.0) * 100.0
        if days and len(df2) > days:
            df2 = df2.iloc[-days:].reset_index(drop=True)
        out = df2[["date", "open", "high", "low", "close", "volume", "amount", "pct_chg"]]
        _BOARD_DAILY_CACHE[bk] = (datetime.now().timestamp(), out.copy())
        _save_board_disk_cache(bk, out)
        return out
    except Exception as e:
        logger.debug("[cn_index_fetcher] push2his fallback failed %s: %s", bk, e)
        return None


def normalize_index_symbol(symbol: str) -> str:
    """
    Normalize user/em symbol to AkShare index_zh_a_hist form: sh000300 / sz399006.
    """
    raw = (symbol or "").strip()
    if not raw:
        return ""
    # Preserve explicit suffix like 000933.SH / 399998.SZ
    m = re.match(r"^\s*(\d{6})\s*\.(SH|SZ)\s*$", raw, re.I)
    if m:
        code = m.group(1)
        ex = m.group(2).lower()
        return f"{ex}{code}"

    s = raw.strip().lower().replace(".", "")
    if not s:
        return ""
    bk = _normalize_board_symbol(s)
    if bk:
        return bk
    if s.startswith(("sh", "sz")) and len(s) >= 8:
        return s[:2] + s[2:8]

    # Index codes with leading "0" are not always Shenzhen-side; we add a small
    # override map to keep common CSI/HS indices stable.
    index_code_override = {
        "000001": "sh000001",  # 上证指数
        "000016": "sh000016",  # 上证50
        "000015": "sh000015",  # 红利指数（代码示例，best-effort）
        "000300": "sh000300",  # 沪深300
        "000688": "sh000688",  # 科创50
        "000905": "sh000905",  # 中证500
        "000852": "sh000852",  # 中证1000
    }
    digits = re.sub(r"\D", "", s)
    if len(digits) < 6:
        return ""
    code = digits[-6:]
    if code in index_code_override:
        return index_code_override[code]
    if code.startswith(("6", "5", "9")):
        return f"sh{code}"
    return f"sz{code}"


def fetch_cn_index_daily(symbol: str, days: int = 400) -> Optional[pd.DataFrame]:
    """
    Fetch index daily bars via ak.index_zh_a_hist.

    Returns DataFrame sorted ascending by date with lowercase OHLCV columns, or None.
    """
    try:
        import akshare as ak
    except Exception as e:
        logger.debug("[cn_index_fetcher] AkShare not available: %s", e)
        return None

    raw = (symbol or "").strip()
    # CSI index (e.g. H30184.CSI) via Eastmoney suggest + push2his
    if re.search(r"\.(CSI|csi)\s*$", raw):
        return fetch_cn_csi_index_daily(raw, days=days)

    sym = normalize_index_symbol(raw)
    if not sym:
        return None
    if sym.startswith("BK"):
        return fetch_cn_concept_board_daily(sym, days=days)
    # TI/SHG suffixes are not supported by index_zh_a_hist.
    # Best-effort: if user passes already-normalized sh/sz symbols we proceed; otherwise return None.
    # Downstream callers should apply their own fallback (e.g., use a different fetcher or a broad index).
    if not sym.startswith(("sh", "sz")):
        return None

    end = datetime.now().date()
    start = end - timedelta(days=max(days, 60) * 2)
    start_s = start.strftime("%Y%m%d")
    end_s = end.strftime("%Y%m%d")

    try:
        df = ak.index_zh_a_hist(symbol=sym, period="daily", start_date=start_s, end_date=end_s)
    except Exception as e:
        logger.debug("[cn_index_fetcher] index_zh_a_hist failed %s: %s", sym, e)
        return None

    if df is None or df.empty:
        return None

    col_map: Dict[str, str] = {}
    for c in df.columns:
        cs = str(c).strip()
        if cs in ("日期", "date", "Date"):
            col_map[c] = "date"
        elif cs in ("开盘", "open"):
            col_map[c] = "open"
        elif cs in ("收盘", "close"):
            col_map[c] = "close"
        elif cs in ("最高", "high"):
            col_map[c] = "high"
        elif cs in ("最低", "low"):
            col_map[c] = "low"
        elif cs in ("成交量", "volume"):
            col_map[c] = "volume"
        elif cs in ("成交额", "amount"):
            col_map[c] = "amount"
        elif cs in ("涨跌幅", "pct_chg", "涨跌幅度"):
            col_map[c] = "pct_chg"

    work = df.rename(columns=col_map)
    required = {"date", "open", "high", "low", "close", "volume"}
    if not required.issubset(set(work.columns)):
        logger.debug("[cn_index_fetcher] missing columns after map: %s", list(work.columns))
        return None

    work = work.copy()
    work["date"] = pd.to_datetime(work["date"], errors="coerce")
    work = work.dropna(subset=["date", "close"])
    for c in ("open", "high", "low", "close", "volume"):
        work[c] = pd.to_numeric(work[c], errors="coerce")
    if "amount" in work.columns:
        work["amount"] = pd.to_numeric(work["amount"], errors="coerce")
    else:
        work["amount"] = 0.0
    if "pct_chg" not in work.columns:
        work["pct_chg"] = work["close"].pct_change() * 100.0
        work["pct_chg"] = work["pct_chg"].fillna(0.0)
    else:
        work["pct_chg"] = pd.to_numeric(work["pct_chg"], errors="coerce").fillna(0.0)

    work = work.sort_values("date").reset_index(drop=True)
    if len(work) < 20:
        return None
    return work


def index_df_to_trend_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """
    Convert normalized index df to the schema used by StockTrendAnalyzer (same as StockDaily.to_dict).
    """
    if df is None or df.empty:
        return pd.DataFrame()
    out = pd.DataFrame(
        {
            "date": df["date"],
            "open": df["open"],
            "high": df["high"],
            "low": df["low"],
            "close": df["close"],
            "volume": df["volume"].fillna(0),
            "amount": df["amount"].fillna(0) if "amount" in df.columns else 0.0,
            "pct_chg": df["pct_chg"] if "pct_chg" in df.columns else df["close"].pct_change() * 100.0,
        }
    )
    return out
