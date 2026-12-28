"""Alert rules and triggered alert events API."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import db
from app.services.notifier import evaluate_alerts

router = APIRouter(prefix="/api/alerts", tags=["alerts"])


class AlertRuleCreate(BaseModel):
    market_hash_name: str = Field(..., min_length=1)
    rule_type: Literal["ratio_below", "drop_1d_above", "percentile_below", "price_below"]
    platform: Literal["best", "uuyp", "eco", "buff", "c5"] = "best"
    threshold: float = Field(..., gt=0)
    note: str = ""
    enabled: bool = True


class AlertRuleUpdate(BaseModel):
    enabled: bool | None = None
    threshold: float | None = Field(default=None, gt=0)
    platform: Literal["best", "uuyp", "eco", "buff", "c5"] | None = None
    note: str | None = None


@router.get("/rules")
def get_rules() -> dict[str, Any]:
    return {"rules": db.list_alert_rules()}


@router.post("/rules")
def create_rule(payload: AlertRuleCreate) -> dict[str, Any]:
    rule = db.create_alert_rule(
        market_hash_name=payload.market_hash_name,
        rule_type=payload.rule_type,
        platform=payload.platform,
        threshold=payload.threshold,
        note=payload.note,
        enabled=payload.enabled,
    )
    return {"rule": rule}


@router.patch("/rules/{rule_id}")
def patch_rule(rule_id: int, payload: AlertRuleUpdate) -> dict[str, Any]:
    existing = db.get_alert_rule(rule_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="未找到预警规则")
    updates = payload.model_dump(exclude_none=True)
    updated = db.update_alert_rule(rule_id, updates)
    return {"rule": updated}


@router.delete("/rules/{rule_id}")
def remove_rule(rule_id: int) -> dict[str, Any]:
    ok = db.delete_alert_rule(rule_id)
    if not ok:
        raise HTTPException(status_code=404, detail="未找到预警规则")
    return {"ok": True}


@router.get("/events")
def get_events(limit: int = 100) -> dict[str, Any]:
    return {
        "events": db.list_alert_events(limit=limit),
        "unread_count": db.count_unread_alerts(),
    }


@router.post("/events/read-all")
def read_all_events() -> dict[str, Any]:
    updated = db.mark_all_alerts_read()
    return {"ok": True, "marked_read": updated, "unread_count": 0}


@router.post("/evaluate")
async def run_alert_evaluation() -> dict[str, Any]:
    events = await evaluate_alerts(bypass_cooldown=True)
    return {
        "ok": True,
        "triggered_count": len(events),
        "events": events,
        "unread_count": db.count_unread_alerts(),
    }
