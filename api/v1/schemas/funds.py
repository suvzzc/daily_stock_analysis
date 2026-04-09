# -*- coding: utf-8 -*-
"""Fund helper API schemas (OTC funds)."""

from __future__ import annotations

from datetime import date
from typing import List, Optional

from pydantic import BaseModel, Field


class FundSearchItem(BaseModel):
    fund_code: str = Field(..., min_length=6, max_length=6, description="OTC fund code, 6 digits")
    fund_name: str = Field(..., min_length=1, max_length=128, description="Fund short name")


class FundSearchResponse(BaseModel):
    items: List[FundSearchItem] = Field(default_factory=list)


class FundSnapshotResponse(BaseModel):
    fund_code: str
    fund_name: Optional[str] = None

    latest_nav: Optional[float] = Field(None, description="Latest confirmed NAV (dwjz)")
    nav_date: Optional[str] = Field(None, description="NAV date (YYYY-MM-DD)")

    intraday_pct: Optional[float] = Field(None, description="Intraday estimated pct change (gszzl)")
    intraday_time: Optional[str] = Field(None, description="Intraday valuation time (gztime)")

    fee_rate: Optional[str] = Field(None, description="Subscription fee rate (if available)")
    purchase_status: Optional[str] = None
    redeem_status: Optional[str] = None

    degraded: bool = False
    error: Optional[str] = None


class OtcFundHoldingSubmitRequest(BaseModel):
    account_id: int
    fund_code_or_name: str = Field(..., min_length=1, max_length=128)
    current_amount: float = Field(..., gt=0, description="Current market value (持有金额/当前市值)")
    holding_profit_loss: float = Field(..., description="Floating PnL, positive for profit, negative for loss")

    purchase_date: Optional[date] = Field(None, description="Optional purchase date")
    latest_nav_override: Optional[float] = Field(None, gt=0, description="Override NAV if user edits")
    purchase_fee_rate: Optional[float] = Field(None, ge=0, description="Optional subscription fee rate (0-1 or percent)")
    holding_shares_override: Optional[float] = Field(
        None,
        gt=0,
        description="Optional override of holding shares (if parsed from broker app screenshot).",
    )
    cost_nav_override: Optional[float] = Field(
        None,
        gt=0,
        description="Optional override of cost NAV / cost price per share (if parsed from broker app screenshot).",
    )


class OtcFundHoldingExtractItem(BaseModel):
    fund_code: str = Field(..., min_length=6, max_length=6)
    fund_name: Optional[str] = None
    current_amount: Optional[float] = None
    holding_profit_loss: Optional[float] = None
    holding_return_rate: Optional[float] = None
    holding_shares: Optional[float] = None
    latest_nav: Optional[float] = None
    cost_nav: Optional[float] = None
    confidence: str = Field("medium", description="high|medium|low")


class ExtractOtcFundHoldingsFromImageResponse(BaseModel):
    items: List[OtcFundHoldingExtractItem] = Field(default_factory=list)
    degraded: bool = False
    error: Optional[str] = None
    raw_text: Optional[str] = None


class OtcFundHoldingSubmitResponse(BaseModel):
    fund_code: str
    fund_name: Optional[str] = None
    symbol: str

    holding_cost: float
    holding_return_rate: float
    holding_shares: Optional[float] = None
    cost_nav: Optional[float] = None

    latest_nav: Optional[float] = None
    nav_date: Optional[str] = None

    trade_event_id: int
    cash_ledger_event_id: Optional[int] = None

    degraded: bool = False
    warning: Optional[str] = None

