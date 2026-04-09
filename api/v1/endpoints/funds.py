# -*- coding: utf-8 -*-
"""Fund helper endpoints (OTC fund search/snapshot + portfolio OTC holding submit)."""

from __future__ import annotations

import json
import logging
from datetime import date as dt_date
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, File, HTTPException, Query, UploadFile

from api.v1.schemas.common import ErrorResponse
from api.v1.schemas.funds import (
    ExtractOtcFundHoldingsFromImageResponse,
    FundSearchItem,
    FundSearchResponse,
    FundSnapshotResponse,
    OtcFundHoldingSubmitRequest,
    OtcFundHoldingSubmitResponse,
)
from data_provider.base import canonical_stock_code
from data_provider.fund_realtime import get_realtime_valuation
from data_provider.otc_fund_provider import fetch_open_fund_snapshot
from src.services.portfolio_service import PortfolioService
from src.storage import DatabaseManager, StockDaily

logger = logging.getLogger(__name__)

router = APIRouter()
portfolio_router = APIRouter()


def _bad_request(message: str) -> HTTPException:
    return HTTPException(status_code=400, detail={"error": "validation_error", "message": message})


def _internal_error(message: str, exc: Exception) -> HTTPException:
    logger.error("%s: %s", message, exc, exc_info=True)
    return HTTPException(status_code=500, detail={"error": "internal_error", "message": f"{message}: {str(exc)}"})


_FUND_NAME_CACHE: Tuple[float, List[Tuple[str, str]]] | None = None
_FUND_NAME_CACHE_TTL_S = 6 * 60 * 60


def _load_fund_name_pairs() -> List[Tuple[str, str]]:
    """
    Load (fund_code, fund_name) list via AkShare fund_name_em, cached in-process.
    Best-effort: return [] on failure.
    """
    global _FUND_NAME_CACHE
    now = datetime.now().timestamp()
    if _FUND_NAME_CACHE is not None and (now - _FUND_NAME_CACHE[0]) < _FUND_NAME_CACHE_TTL_S:
        return _FUND_NAME_CACHE[1]

    try:
        import akshare as ak

        df = ak.fund_name_em()
        if df is None or df.empty:
            _FUND_NAME_CACHE = (now, [])
            return []

        # Attempt to find columns robustly.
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

        pairs: List[Tuple[str, str]] = []
        for _, row in df[[code_col, name_col]].dropna().iterrows():
            code = str(row.get(code_col, "")).strip()
            name = str(row.get(name_col, "")).strip()
            if len(code) == 6 and code.isdigit() and name:
                pairs.append((code, name))

        _FUND_NAME_CACHE = (now, pairs)
        return pairs
    except Exception as e:
        logger.debug("[funds] fund_name_em load failed: %s", e)
        _FUND_NAME_CACHE = (now, [])
        return []


def _resolve_fund_code_and_name(query: str) -> Tuple[Optional[str], Optional[str]]:
    q = (query or "").strip()
    if not q:
        return None, None
    if len(q) == 6 and q.isdigit():
        # Name optional; attempt to fill from cache.
        pairs = _load_fund_name_pairs()
        if pairs:
            hit = next((p for p in pairs if p[0] == q), None)
            return (q, hit[1] if hit else None)
        return q, None
    # Name path: CJK substring match
    pairs = _load_fund_name_pairs()
    if not pairs:
        return None, None
    # Prefer exact match
    exact = next((p for p in pairs if p[1] == q), None)
    if exact:
        return exact[0], exact[1]
    contains = next((p for p in pairs if q in p[1]), None)
    if contains:
        return contains[0], contains[1]
    return None, None


@router.get(
    "/search",
    response_model=FundSearchResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Search OTC funds (name/code) for autocomplete",
)
def search_funds(
    q: str = Query(..., min_length=1, max_length=64, description="Fund code or name keyword"),
    limit: int = Query(20, ge=1, le=50),
) -> FundSearchResponse:
    try:
        query = (q or "").strip()
        if not query:
            raise _bad_request("q is required")
        pairs = _load_fund_name_pairs()
        if not pairs:
            return FundSearchResponse(items=[])
        items: List[FundSearchItem] = []
        if len(query) == 6 and query.isdigit():
            hit = [p for p in pairs if p[0] == query]
        else:
            hit = [p for p in pairs if query in p[1] or query in p[0]]
        for code, name in hit[:limit]:
            items.append(FundSearchItem(fund_code=code, fund_name=name))
        return FundSearchResponse(items=items)
    except HTTPException:
        raise
    except Exception as exc:
        raise _internal_error("Search funds failed", exc)


@router.get(
    "/{fund_code}/snapshot",
    response_model=FundSnapshotResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Get OTC fund snapshot (NAV + intraday valuation, best-effort)",
)
def get_fund_snapshot(fund_code: str) -> FundSnapshotResponse:
    code = (fund_code or "").strip()
    if not (len(code) == 6 and code.isdigit()):
        raise _bad_request("fund_code must be 6 digits")
    degraded = False
    error_parts: List[str] = []
    fund_name = None
    latest_nav = None
    nav_date = None
    intraday_pct = None
    intraday_time = None
    fee_rate = None
    purchase_status = None
    redeem_status = None

    try:
        rt = get_realtime_valuation(code) or {}
        fund_name = rt.get("name") or fund_name
        intraday_time = rt.get("gztime") or intraday_time
        try:
            intraday_pct = float(rt.get("gszzl")) if rt.get("gszzl") is not None else None
        except Exception:
            intraday_pct = None
        try:
            latest_nav = float(rt.get("dwjz")) if rt.get("dwjz") is not None else None
        except Exception:
            latest_nav = None
        nav_date = rt.get("jzrq") or nav_date
        if rt.get("degraded"):
            degraded = True
            if rt.get("error"):
                error_parts.append(str(rt.get("error")))
    except Exception as e:
        degraded = True
        error_parts.append(f"realtime_failed:{e}")

    try:
        snap = fetch_open_fund_snapshot(code) or {}
        fund_name = fund_name or str(snap.get("基金简称") or "").strip() or None
        fee_rate = str(snap.get("手续费") or "").strip() or fee_rate
        purchase_status = str(snap.get("申购状态") or "").strip() or purchase_status
        redeem_status = str(snap.get("赎回状态") or "").strip() or redeem_status
    except Exception as e:
        degraded = True
        error_parts.append(f"akshare_snapshot_failed:{e}")

    err = ";".join([p for p in error_parts if p])
    return FundSnapshotResponse(
        fund_code=code,
        fund_name=fund_name,
        latest_nav=latest_nav,
        nav_date=nav_date,
        intraday_pct=intraday_pct,
        intraday_time=intraday_time,
        fee_rate=fee_rate,
        purchase_status=purchase_status,
        redeem_status=redeem_status,
        degraded=degraded,
        error=err or None,
    )


@router.post(
    "/extract-holdings-from-image",
    response_model=ExtractOtcFundHoldingsFromImageResponse,
    responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Extract OTC fund holdings from image (Vision LLM)",
)
def extract_otc_fund_holdings_from_image(
    file: UploadFile = File(..., description="图片文件（表单字段名 file）"),
    include_raw: bool = Query(False, description="是否在结果中包含原始 LLM 响应"),
) -> ExtractOtcFundHoldingsFromImageResponse:
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    try:
        from src.services.image_fund_holding_extractor import ALLOWED_MIME as _ALLOWED, MAX_SIZE_BYTES as _MAX
        from src.services.image_fund_holding_extractor import extract_otc_fund_holdings_from_image as _extract
    except Exception as exc:
        raise _internal_error("Vision extractor import failed", exc)

    if content_type not in _ALLOWED:
        raise _bad_request(f"不支持的类型: {content_type}。允许: {', '.join(sorted(_ALLOWED))}")
    try:
        data = file.file.read(_MAX)
        if file.file.read(1):
            raise _bad_request(f"图片超过 {_MAX // (1024 * 1024)}MB 限制")
    except HTTPException:
        raise
    except Exception as exc:
        raise _bad_request(f"读取上传文件失败: {exc}")

    try:
        items, raw = _extract(data, content_type)
        return ExtractOtcFundHoldingsFromImageResponse(
            items=[
                {
                    "fund_code": it.fund_code,
                    "fund_name": it.fund_name,
                    "current_amount": it.current_amount,
                    "holding_profit_loss": it.holding_profit_loss,
                    "holding_return_rate": it.holding_return_rate,
                    "holding_shares": it.holding_shares,
                    "latest_nav": it.latest_nav,
                    "cost_nav": it.cost_nav,
                    "confidence": it.confidence,
                }
                for it in items
            ],
            degraded=False,
            error=None,
            raw_text=raw if include_raw else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": "extract_failed", "message": str(exc)})
    except Exception as exc:
        raise _internal_error("Extract fund holdings from image failed", exc)


@portfolio_router.post(
    "/otc-funds/holdings",
    response_model=OtcFundHoldingSubmitResponse,
    responses={400: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Submit OTC fund holding (auto-calc cost/return/shares) into Portfolio",
)
def submit_otc_fund_holding(request: OtcFundHoldingSubmitRequest) -> OtcFundHoldingSubmitResponse:
    try:
        fund_code, fund_name = _resolve_fund_code_and_name(request.fund_code_or_name)
        if not fund_code:
            raise _bad_request("未能解析基金代码，请输入 6 位基金代码或可匹配的基金名称")

        symbol = canonical_stock_code(f"FUND{fund_code}")
        purchase_date = request.purchase_date or dt_date.today()

        # Snapshot + NAV (best-effort)
        degraded = False
        warning = None
        nav = request.latest_nav_override
        nav_date = None
        if nav is None:
            rt = {}
            try:
                rt = get_realtime_valuation(fund_code) or {}
            except Exception as e:
                degraded = True
                warning = f"实时估值获取失败，已降级：{e}"
            try:
                if rt.get("dwjz") is not None:
                    nav = float(rt.get("dwjz"))
                nav_date = rt.get("jzrq")
                fund_name = fund_name or rt.get("name")
            except Exception:
                nav = None

        current_amount = float(request.current_amount)
        holding_profit_loss = float(request.holding_profit_loss)

        holding_cost = current_amount - holding_profit_loss
        holding_return_rate = (holding_profit_loss / holding_cost) * 100.0 if holding_cost != 0 else 0.0

        holding_shares = None
        cost_nav = None

        # Optional overrides (e.g. parsed from Alipay detail page):
        # When provided, prefer them to make cost/share consistent with the broker app.
        if request.holding_shares_override is not None:
            try:
                holding_shares = float(request.holding_shares_override)
            except Exception:
                holding_shares = None
        if request.cost_nav_override is not None:
            try:
                cost_nav = float(request.cost_nav_override)
            except Exception:
                cost_nav = None

        if holding_shares is not None and cost_nav is not None and holding_shares > 0 and cost_nav > 0:
            holding_cost = float(holding_shares) * float(cost_nav)
            holding_profit_loss = current_amount - holding_cost
            holding_return_rate = (holding_profit_loss / holding_cost) * 100.0 if holding_cost != 0 else 0.0
        elif nav is not None and nav > 0:
            holding_shares = current_amount / float(nav)
            cost_nav = (holding_cost / holding_shares) if holding_shares != 0 else 0.0

        # Degraded fallback when NAV missing: still allow submit
        qty = float(holding_shares) if holding_shares is not None else 1.0
        px = float(cost_nav) if cost_nav is not None else float(holding_cost)
        if holding_shares is None:
            degraded = True
            warning = warning or "未获取到最新净值，本次仅按金额/盈亏记录成本；份额/成本净值将缺失。"

        # Serialize note payload (JSON) without affecting portfolio core service.
        note_payload: Dict[str, Any] = {
            "asset_type": "otc_fund",
            "fund_code": fund_code,
            "fund_name": fund_name,
            "current_amount": current_amount,
            "holding_profit_loss": holding_profit_loss,
            "holding_cost": holding_cost,
            "holding_return_rate": holding_return_rate,
            "latest_nav": float(nav) if nav is not None else None,
            "nav_date": nav_date,
            "purchase_date": purchase_date.isoformat(),
            "purchase_fee_rate": request.purchase_fee_rate,
            "degraded": degraded,
            "warning": warning,
        }
        note_text = json.dumps(note_payload, ensure_ascii=False)

        svc = PortfolioService()
        trade_res = svc.record_trade(
            account_id=request.account_id,
            symbol=symbol,
            trade_date=purchase_date,
            side="buy",
            quantity=qty,
            price=px,
            fee=0.0,
            tax=0.0,
            market="cn",
            currency="CNY",
            trade_uid=None,
            dedup_hash=None,
            note=note_text,
        )
        trade_id = int(trade_res["id"])

        # Write NAV into StockDaily for portfolio valuation (best-effort)
        if nav is not None and nav_date:
            try:
                nav_dt = datetime.strptime(str(nav_date), "%Y-%m-%d").date()
                db = DatabaseManager.get_instance()
                with db.get_session() as session:
                    existing = session.query(StockDaily).filter(
                        StockDaily.code == symbol, StockDaily.date == nav_dt
                    ).one_or_none()
                    if existing is None:
                        session.add(
                            StockDaily(
                                code=symbol,
                                date=nav_dt,
                                open=float(nav),
                                high=float(nav),
                                low=float(nav),
                                close=float(nav),
                                volume=None,
                                amount=None,
                                pct_chg=None,
                                data_source="otc_fund_nav",
                            )
                        )
                    else:
                        existing.open = float(nav)
                        existing.high = float(nav)
                        existing.low = float(nav)
                        existing.close = float(nav)
                        existing.data_source = existing.data_source or "otc_fund_nav"
                    session.commit()
            except Exception as e:
                degraded = True
                warning = warning or f"净值写入估值表失败（不影响持仓落库）：{e}"

        # IMPORTANT:
        # PortfolioService replay already applies cash impact for trade events (buy reduces cash).
        # Writing an additional cash-ledger 'out' would double-count and can lead to negative equity
        # when users haven't recorded initial cash-in events. Keep cash ledger optional and off by default.
        cash_id = None

        return OtcFundHoldingSubmitResponse(
            fund_code=fund_code,
            fund_name=fund_name,
            symbol=symbol,
            holding_cost=float(holding_cost),
            holding_return_rate=float(holding_return_rate),
            holding_shares=float(holding_shares) if holding_shares is not None else None,
            cost_nav=float(cost_nav) if cost_nav is not None else None,
            latest_nav=float(nav) if nav is not None else None,
            nav_date=nav_date,
            trade_event_id=trade_id,
            cash_ledger_event_id=cash_id,
            degraded=degraded,
            warning=warning,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise _internal_error("Submit OTC fund holding failed", exc)

