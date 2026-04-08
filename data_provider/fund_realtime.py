from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from data_provider.otc_fund_metadata import fetch_fund_profile_xq, parse_benchmark_index, classify_fund_route

logger = logging.getLogger(__name__)


_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)


def _http_get_text(url: str, *, timeout_s: float = 10.0) -> str:
    resp = requests.get(url, headers={"User-Agent": _UA}, timeout=timeout_s)
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding or resp.encoding
    return resp.text


def _extract_fundgz_json(js_text: str) -> Optional[Dict[str, Any]]:
    """
    Parse fundgz response like: jsonpgz({ ... });
    """
    if not js_text:
        return None
    m = re.search(r"jsonpgz\s*\(\s*(\{[\s\S]*?\})\s*\)\s*;?", js_text)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def _decode_js_escaped_string(s: str) -> str:
    """
    Decode a JS-escaped string content captured from var apidata = { content:"..." }.
    """
    if s is None:
        return ""
    # Common JS escaping in this endpoint.
    s = s.replace(r"\/", "/")
    try:
        # Use unicode_escape to decode sequences like \\n, \\uXXXX.
        return bytes(s, "utf-8").decode("unicode_escape")
    except Exception:
        return s


def _extract_apidata_content(js_text: str) -> str:
    """
    Eastmoney endpoints return JS like: var apidata={content:"<table ...>", ...};
    We best-effort extract the `content` value.
    """
    if not js_text:
        return ""
    # Prefer a double-quoted content value (the common case). Keep it non-greedy.
    m = re.search(r'content\s*:\s*"([\s\S]*?)"\s*,\s*(?:records|pages|curpage)\s*:', js_text)
    if not m:
        # Fallback: last resort capture content:"...."}; to end of object
        m = re.search(r'content\s*:\s*"([\s\S]*?)"\s*[,}]', js_text)
    if not m:
        return ""
    return _decode_js_escaped_string(m.group(1))


def _parse_latest_net_value_from_lsjz_content(content: str) -> Optional[Dict[str, Any]]:
    """
    Parse first valid row in lsjz table HTML snippet.
    Return: {date, nav, growth_pct?}
    """
    if not content or "暂无数据" in content:
        return None
    rows = re.findall(r"<tr[\s\S]*?</tr>", content, flags=re.I)
    for row in rows:
        tds = re.findall(r"<td[^>]*>([\s\S]*?)</td>", row, flags=re.I)
        if len(tds) < 2:
            continue
        # Strip tags and whitespace
        def _txt(x: str) -> str:
            return re.sub(r"<[^>]+>", "", x).strip()

        date_str = _txt(tds[0])
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
            continue
        nav_str = _txt(tds[1])
        try:
            nav = float(nav_str)
        except Exception:
            continue
        growth = None
        for cell in tds[2:]:
            mm = re.search(r"([-+]?\d+(?:\.\d+)?)\s*%", _txt(cell))
            if mm:
                try:
                    growth = float(mm.group(1))
                except Exception:
                    growth = None
                break
        return {"date": date_str, "nav": nav, "growth_pct": growth}
    return None


def _parse_net_values_from_lsjz_content(content: str) -> List[Dict[str, Any]]:
    """
    Parse all rows and return ascending by date.
    Each item: {date, nav, growth_pct?}
    """
    if not content or "暂无数据" in content:
        return []
    rows = re.findall(r"<tr[\s\S]*?</tr>", content, flags=re.I)

    def _txt(x: str) -> str:
        return re.sub(r"<[^>]+>", "", x).strip()

    out: List[Dict[str, Any]] = []
    for row in rows:
        tds = re.findall(r"<td[^>]*>([\s\S]*?)</td>", row, flags=re.I)
        if len(tds) < 2:
            continue
        date_str = _txt(tds[0])
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
            continue
        nav_str = _txt(tds[1])
        try:
            nav = float(nav_str)
        except Exception:
            continue
        growth = None
        for cell in tds[2:]:
            mm = re.search(r"([-+]?\d+(?:\.\d+)?)\s*%", _txt(cell))
            if mm:
                try:
                    growth = float(mm.group(1))
                except Exception:
                    growth = None
                break
        out.append({"date": date_str, "nav": nav, "growth_pct": growth})
    out.sort(key=lambda x: x["date"])
    return out


def _extract_holdings_report_date(html: str) -> Optional[str]:
    if not html:
        return None
    m1 = re.search(r"(报告期|截止日期)[^0-9]{0,20}(\d{4}-\d{2}-\d{2})", html)
    if m1:
        return m1.group(2)
    m2 = re.search(r"(\d{4}-\d{2}-\d{2})", html)
    return m2.group(1) if m2 else None


def _last_quarter_end(today: Optional[date] = None) -> date:
    d = today or datetime.now(timezone.utc).astimezone().date()
    q = (d.month - 1) // 3  # 0..3
    if q == 0:
        year = d.year - 1
        return date(year, 12, 31)
    if q == 1:
        return date(d.year, 3, 31)
    if q == 2:
        return date(d.year, 6, 30)
    return date(d.year, 9, 30)


def _is_last_quarter_report(report_date_str: Optional[str]) -> bool:
    if not report_date_str:
        return False
    try:
        rd = datetime.strptime(report_date_str, "%Y-%m-%d").date()
    except Exception:
        return False
    return rd == _last_quarter_end()


def get_realtime_valuation(fund_code: str) -> Dict[str, Any]:
    """
    One-shot realtime valuation. No polling. Best-effort.

    Returns:
      {
        fund_code, name,
        gsz, gszzl, gztime,
        dwjz, jzrq, zzl, last_nav,
        source, degraded, error
      }
    """
    code = str(fund_code).strip()
    out: Dict[str, Any] = {
        "fund_code": code,
        "name": None,
        "gsz": None,
        "gszzl": None,
        "gztime": None,
        "dwjz": None,
        "jzrq": None,
        "zzl": None,
        "last_nav": None,
        "source": None,
        "degraded": False,
        "error": None,
    }
    if not code:
        out["degraded"] = True
        out["error"] = "empty_fund_code"
        return out

    # 1) fundgz realtime valuation (primary path)
    try:
        js = _http_get_text(f"https://fundgz.1234567.com.cn/js/{code}.js?rt={int(datetime.now().timestamp()*1000)}")
        payload = _extract_fundgz_json(js) or {}
        if payload and isinstance(payload, dict):
            out["name"] = payload.get("name") or out["name"]
            out["gsz"] = payload.get("gsz") or out["gsz"]
            out["gztime"] = payload.get("gztime") or out["gztime"]
            out["dwjz"] = payload.get("dwjz") or out["dwjz"]
            out["jzrq"] = payload.get("jzrq") or out["jzrq"]
            try:
                out["gszzl"] = float(payload.get("gszzl")) if payload.get("gszzl") is not None else None
            except Exception:
                out["gszzl"] = payload.get("gszzl")
            out["source"] = "fundgz_1234567"
        else:
            raise RuntimeError("fundgz_parse_failed")
    except Exception as e:
        out["degraded"] = True
        out["error"] = f"fundgz_failed:{e}"

    # 2) Eastmoney lsjz: fix dwjz/zzl/jzrq + last_nav (best-effort)
    try:
        js = _http_get_text(
            f"https://fundf10.eastmoney.com/F10DataApi.aspx?type=lsjz&code={code}&page=1&per=2&sdate=&edate="
        )
        content = _extract_apidata_content(js)
        nav_list = _parse_net_values_from_lsjz_content(content)
        if nav_list:
            latest = nav_list[-1]
            previous = nav_list[-2] if len(nav_list) >= 2 else None

            out["dwjz"] = str(latest.get("nav")) if latest.get("nav") is not None else out["dwjz"]
            out["jzrq"] = latest.get("date") or out["jzrq"]
            out["zzl"] = latest.get("growth_pct")
            out["last_nav"] = str(previous.get("nav")) if previous and previous.get("nav") is not None else out["last_nav"]
            out["source"] = (out["source"] or "") + ("+eastmoney_lsjz" if out["source"] else "eastmoney_lsjz")
    except Exception as e:
        out["degraded"] = True
        out["error"] = (out["error"] or "") + f";lsjz_failed:{e}"

    return out


def get_top10_holdings(fund_code: str) -> Dict[str, Any]:
    """
    Fetch top10 holdings from Eastmoney FundArchivesDatas (jjcc).
    Best-effort: if report is not last quarter-end, return empty holdings.
    """
    code = str(fund_code).strip()
    out: Dict[str, Any] = {
        "fund_code": code,
        "holdings_report_date": None,
        "holdings_is_last_quarter": False,
        "holdings": [],  # [{code,name,weight_pct,change_pct?}]
        "source": None,
        "degraded": False,
        "error": None,
    }
    if not code:
        out["degraded"] = True
        out["error"] = "empty_fund_code"
        return out

    try:
        js = _http_get_text(
            f"https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc&code={code}&topline=10&year=&month=&_={int(datetime.now().timestamp()*1000)}"
        )
        html = _extract_apidata_content(js) or ""
        out["source"] = "eastmoney_jjcc"
        report_date = _extract_holdings_report_date(html)
        out["holdings_report_date"] = report_date
        out["holdings_is_last_quarter"] = _is_last_quarter_report(report_date)

        if not out["holdings_is_last_quarter"]:
            out["holdings"] = []
            return out

        # Extract table rows; best-effort for different HTML variants.
        row_htmls = re.findall(r"<tr[\s\S]*?</tr>", html, flags=re.I)

        def _strip(x: str) -> str:
            return re.sub(r"<[^>]+>", "", x).replace("&nbsp;", " ").strip()

        items: List[Dict[str, Any]] = []
        for rh in row_htmls:
            tds = re.findall(r"<td[^>]*>([\s\S]*?)</td>", rh, flags=re.I)
            if not tds:
                continue
            texts = [_strip(td) for td in tds]
            # code: 6-digit A-share typical
            code_m = next((re.search(r"\b(\d{6})\b", t) for t in texts if t), None)
            stock_code = code_m.group(1) if code_m else ""
            if not stock_code:
                continue
            # name: first non-empty non-code cell
            name = next((t for t in texts if t and t != stock_code and not re.search(r"%\s*$", t)), "")
            # weight: first percent number
            w_m = next((re.search(r"([\d.]+)\s*%", t) for t in texts if t), None)
            weight_pct = None
            if w_m:
                try:
                    weight_pct = float(w_m.group(1))
                except Exception:
                    weight_pct = None
            items.append({"code": stock_code, "name": name, "weight_pct": weight_pct, "change_pct": None})
            if len(items) >= 10:
                break

        out["holdings"] = items
        return out
    except Exception as e:
        out["degraded"] = True
        out["error"] = f"jjcc_failed:{e}"
        return out


def get_fund_type_and_benchmark(fund_code: str) -> Dict[str, Any]:
    """
    Best-effort fund classification and benchmark parsing.
    Prefer existing XQ/Danjuan profile (AkShare), then parse benchmark text.
    """
    code = str(fund_code).strip()
    out: Dict[str, Any] = {
        "fund_code": code,
        "fund_name": "",
        "fund_full_name": "",
        "type_desc": "",
        "fund_type": "unknown",  # index_linked | active_equity | bond_money | unknown
        "benchmark_text": "",
        "tracked_index_name": "",
        "tracked_index_symbol": None,
        "source": "",
        "degraded": False,
        "error": None,
    }
    if not code:
        out["degraded"] = True
        out["error"] = "empty_fund_code"
        return out
    try:
        prof = fetch_fund_profile_xq(code)
        out["fund_name"] = str(prof.get("fund_name") or "").strip()
        out["fund_full_name"] = str(prof.get("fund_full_name") or "").strip()
        out["type_desc"] = str(prof.get("type_desc") or "").strip()
        out["benchmark_text"] = str(prof.get("benchmark_text") or "").strip()
        out["source"] = str(prof.get("source") or "").strip()
        out["fund_type"] = classify_fund_route(out["fund_name"], out["fund_full_name"], out["type_desc"]) or "unknown"
        bp = parse_benchmark_index(out["benchmark_text"])
        if bp:
            out["tracked_index_symbol"] = bp.get("symbol")
            out["tracked_index_name"] = str(bp.get("name") or bp.get("raw") or "").strip()
    except Exception as e:
        out["degraded"] = True
        out["error"] = f"profile_failed:{e}"
    return out

