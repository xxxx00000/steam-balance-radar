"""API endpoints for 7-day recommendation test cases and historical rolling backtest."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import db
from app.services.backtest import (
    build_test_cases_view,
    capture_top_recommendations_as_cases,
    create_single_test_case,
    enrich_history_for_backtest,
    run_historical_backtest,
    settle_due_test_cases,
    settle_test_case,
)

router = APIRouter(prefix="/api/backtest", tags=["backtest"])


class TestCaseCreate(BaseModel):
    market_hash_name: str = Field(..., min_length=1)
    buy_platform: str | None = None
    buy_price: float | None = Field(default=None, gt=0)
    quantity: int = Field(1, ge=1)
    hold_days: int = Field(7, ge=0, le=30)
    goal: Literal["safe", "cheap", "fast"] = "safe"
    max_ratio: float = Field(0.78, ge=0.50, le=0.95)
    note: str = ""


class CaptureTopRequest(BaseModel):
    top_n: int = Field(3, ge=1, le=10)
    budget: float = Field(500.0, ge=1.0, le=100000.0)
    goal: Literal["safe", "cheap", "fast"] = "safe"
    platform: Literal["best", "uuyp", "buff", "c5", "eco"] = "best"
    hold_days: int = Field(7, ge=0, le=30)
    max_ratio: float = Field(0.75, ge=0.50, le=0.95)
    note: str = ""


class SettleCaseRequest(BaseModel):
    actual_steam_price: float | None = Field(default=None, gt=0)
    verify_live_steam: bool = True


class HistoricalBacktestRequest(BaseModel):
    hold_days: int = Field(7, ge=1, le=21)
    goal: Literal["safe", "cheap", "fast"] = "safe"
    max_success_ratio: float = Field(0.75, ge=0.50, le=1.0)
    max_drift: float = Field(0.03, ge=0.0, le=0.3)
    max_price_drop_pct: float = Field(5.0, ge=0.0, le=50.0)
    cohort_filter: Literal["recommended", "high_score", "recommended_fail", "non_recommended", "all"] = "recommended"
    sample_limit: int = Field(100, ge=10, le=300)


class EnrichHistoryRequest(BaseModel):
    limit: int = Field(20, ge=1, le=50)


@router.get("/cases")
def get_cases() -> dict[str, Any]:
    return build_test_cases_view()


@router.post("/cases")
def add_case(payload: TestCaseCreate) -> dict[str, Any]:
    try:
        created = create_single_test_case(
            market_hash_name=payload.market_hash_name,
            buy_platform=payload.buy_platform,
            buy_price=payload.buy_price,
            quantity=payload.quantity,
            hold_days=payload.hold_days,
            goal=payload.goal,
            max_ratio=payload.max_ratio,
            note=payload.note,
        )
        return {"ok": True, "case": created}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/cases/capture-top")
def capture_top(payload: CaptureTopRequest) -> dict[str, Any]:
    cases = capture_top_recommendations_as_cases(
        top_n=payload.top_n,
        budget=payload.budget,
        goal=payload.goal,
        platform=payload.platform,
        hold_days=payload.hold_days,
        max_ratio=payload.max_ratio,
        note=payload.note,
    )
    return {"ok": True, "captured_count": len(cases), "cases": cases}


@router.post("/cases/settle-due")
async def settle_due() -> dict[str, Any]:
    settled = await settle_due_test_cases(verify_live_steam=True)
    return {"ok": True, "settled_count": len(settled), "cases": settled}


@router.post("/cases/{case_id}/settle")
async def settle_one(case_id: int, payload: SettleCaseRequest | None = None) -> dict[str, Any]:
    req = payload or SettleCaseRequest()
    try:
        updated = await settle_test_case(
            case_id,
            actual_steam_price=req.actual_steam_price,
            verify_live_steam=req.verify_live_steam,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="未找到测试案例")
    return {"ok": True, "case": updated}


@router.delete("/cases/{case_id}")
def remove_case(case_id: int) -> dict[str, Any]:
    ok = db.delete_test_case(case_id)
    if not ok:
        raise HTTPException(status_code=404, detail="未找到测试案例")
    return {"ok": True}


@router.post("/historical")
def historical_backtest(payload: HistoricalBacktestRequest | None = None) -> dict[str, Any]:
    req = payload or HistoricalBacktestRequest()
    return run_historical_backtest(
        hold_days=req.hold_days,
        goal=req.goal,
        max_success_ratio=req.max_success_ratio,
        max_drift=req.max_drift,
        max_price_drop_pct=req.max_price_drop_pct,
        cohort_filter=req.cohort_filter,
        sample_limit=req.sample_limit,
    )


@router.post("/enrich-history")
async def enrich_history(payload: EnrichHistoryRequest | None = None) -> dict[str, Any]:
    req = payload or EnrichHistoryRequest()
    return await enrich_history_for_backtest(limit=req.limit)
