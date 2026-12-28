"""Holdings ledger, 7-day trade lock countdown, and realized profit/discount review API."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import db
from app.services.scoring import compute_clearing_sell_price, compute_listing_guidance
from app.services.steam_fee import calc_knife_ratio, calc_steam_net_proceeds

router = APIRouter(prefix="/api/holdings", tags=["holdings"])


class HoldingCreate(BaseModel):
    market_hash_name: str = Field(..., min_length=1)
    name_cn: str = ""
    buy_platform: str = Field(..., min_length=1)
    buy_price: float = Field(..., gt=0)
    quantity: int = Field(1, ge=1)
    bought_at: str | None = None
    trade_lock_days: int = Field(7, ge=0, le=30)
    note: str = ""


class HoldingUpdate(BaseModel):
    buy_platform: str | None = None
    buy_price: float | None = Field(default=None, gt=0)
    quantity: int | None = Field(default=None, ge=1)
    bought_at: str | None = None
    trade_lock_days: int | None = Field(default=None, ge=0, le=30)
    note: str | None = None


class HoldingSell(BaseModel):
    sold_steam_price: float = Field(..., gt=0)
    sold_net_proceeds: float | None = Field(default=None, gt=0)
    sold_at: str | None = None
    note: str | None = None


def _parse_dt(ts: str) -> datetime:
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return datetime.now(timezone.utc)


def _enrich_holding(
    h: dict[str, Any],
    snapshots: dict[str, dict[str, Any]],
    candles_map: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    bought_dt = _parse_dt(h["bought_at"])
    lock_days = int(h.get("trade_lock_days") or 7)
    unlock_dt = bought_dt + timedelta(days=lock_days)
    total_lock_sec = max(1.0, lock_days * 86400.0)
    elapsed_sec = max(0.0, (now - bought_dt).total_seconds())
    remaining_sec = max(0.0, (unlock_dt - now).total_seconds())
    remaining_hours = round(remaining_sec / 3600.0, 1)
    is_unlocked = remaining_sec <= 0.0
    lock_progress_pct = round(min(100.0, (elapsed_sec / total_lock_sec) * 100.0), 1)

    qty = int(h.get("quantity") or 1)
    buy_price = float(h["buy_price"])
    total_cost = round(buy_price * qty, 2)

    snap = snapshots.get(h["market_hash_name"])
    cur_steam_sell = float(snap["steam_sell_price"]) if snap and snap.get("steam_sell_price") else None
    cur_steam_buy = float(snap["steam_buy_price"]) if snap and snap.get("steam_buy_price") else None
    valid_bid = bool(cur_steam_sell and cur_steam_buy and 0 < cur_steam_buy <= cur_steam_sell)
    cur_clearing_sell = None
    if snap and cur_steam_sell:
        cur_tp_depth = (
            int(snap.get("uuyp_sell_num") or 0)
            + int(snap.get("buff_sell_num") or 0)
            + int(snap.get("c5_sell_num") or 0)
        )
        cur_steam_sell_num = int(snap["steam_sell_num"]) if snap.get("steam_sell_num") is not None else None
        cur_median = float(snap["steam_median_price"]) if snap.get("steam_median_price") else None
        cur_avg7 = float(snap["steam_avg_7d"]) if snap.get("steam_avg_7d") else None
        anchors = [cur_steam_sell]
        if cur_avg7 and cur_avg7 > 0:
            anchors.append(cur_avg7)
        if valid_bid:
            clr = compute_clearing_sell_price(
                steam_sell=cur_steam_sell,
                steam_buy=cur_steam_buy,
                tp_depth=cur_tp_depth if cur_tp_depth > 0 else None,
                steam_sell_num=cur_steam_sell_num,
                steam_median_price=cur_median,
            )
            if clr:
                anchors.append(clr)
        cur_clearing_sell = round(max(cur_steam_buy, min(anchors)) if valid_bid else min(anchors), 2)
    cur_steam_net = calc_steam_net_proceeds(cur_clearing_sell)["net_proceeds"] if cur_clearing_sell else None
    est_total_steam_net = round(cur_steam_net * qty, 2) if cur_steam_net else None
    est_ratio = calc_knife_ratio(buy_price, cur_clearing_sell) if cur_clearing_sell else None

    c_rows = (candles_map or {}).get(h["market_hash_name"], [])
    highs = [
        float(c.get("steam_high") or c.get("steam_price") or 0.0)
        for c in c_rows
        if (c.get("steam_high") or c.get("steam_price"))
    ]
    guidance = compute_listing_guidance(
        steam_sell=cur_steam_sell,
        steam_buy=cur_steam_buy if valid_bid else None,
        valid_bid=valid_bid,
        exec_sell=cur_clearing_sell,
        steam_avg_7d=float(snap["steam_avg_7d"]) if (snap and snap.get("steam_avg_7d")) else None,
        steam_highs=highs,
    )
    inst_ratio = calc_knife_ratio(buy_price, guidance["instant_sell_price"]) if guidance["instant_sell_price"] else None
    list_ratio = calc_knife_ratio(buy_price, guidance["recommended_list_price"]) if guidance["recommended_list_price"] else None

    realized_ratio = None
    if h.get("status") == "sold" and h.get("sold_net_proceeds") and total_cost > 0:
        realized_ratio = round(total_cost / float(h["sold_net_proceeds"]), 4)

    return {
        **h,
        "unlock_at": unlock_dt.isoformat(),
        "remaining_hours": remaining_hours,
        "is_unlocked": is_unlocked,
        "lock_progress_pct": lock_progress_pct,
        "total_cost": total_cost,
        "current_steam_sell": cur_steam_sell,
        "current_clearing_sell": cur_clearing_sell,
        "current_steam_net": cur_steam_net,
        "est_total_steam_net": est_total_steam_net,
        "est_ratio": est_ratio,
        "instant_sell_price": guidance["instant_sell_price"],
        "instant_net_proceeds": guidance["instant_net_proceeds"],
        "instant_ratio": inst_ratio,
        "recommended_list_price": guidance["recommended_list_price"],
        "recommended_list_net": guidance["recommended_list_net"],
        "recommended_list_ratio": list_ratio,
        "realized_ratio": realized_ratio,
    }


@router.get("")
def get_holdings() -> dict[str, Any]:
    raw_holdings = db.list_holdings()
    snapshots = {r["market_hash_name"]: r for r in db.fetch_all_items_with_snapshots()}
    candles_map = db.fetch_candles_grouped(days=14)
    enriched = [_enrich_holding(h, snapshots, candles_map) for h in raw_holdings]

    active = [h for h in enriched if h["status"] == "holding"]
    sold = [h for h in enriched if h["status"] == "sold"]

    active_cost = round(sum(h["total_cost"] for h in active), 2)
    est_steam_net = round(sum(h["est_total_steam_net"] or 0.0 for h in active), 2)
    active_avg_ratio = round(active_cost / est_steam_net, 4) if est_steam_net > 0 else None
    unlocked_count = sum(1 for h in active if h["is_unlocked"])
    unlocking_soon = sum(1 for h in active if not h["is_unlocked"] and h["remaining_hours"] <= 24.0)

    sold_cost = round(sum(h["total_cost"] for h in sold), 2)
    sold_net = round(sum(float(h.get("sold_net_proceeds") or 0.0) for h in sold), 2)
    sold_avg_ratio = round(sold_cost / sold_net, 4) if sold_net > 0 else None

    return {
        "holdings": enriched,
        "summary": {
            "active_count": len(active),
            "active_cost": active_cost,
            "est_steam_net": est_steam_net,
            "active_avg_ratio": active_avg_ratio,
            "unlocked_count": unlocked_count,
            "unlocking_soon_count": unlocking_soon,
            "sold_count": len(sold),
            "sold_cost": sold_cost,
            "sold_net": sold_net,
            "sold_avg_ratio": sold_avg_ratio,
        },
    }


@router.post("")
def add_holding(payload: HoldingCreate) -> dict[str, Any]:
    item_detail = db.fetch_item_detail(payload.market_hash_name)
    name_cn = payload.name_cn.strip() or (item_detail["name_cn"] if item_detail else payload.market_hash_name)
    created = db.create_holding(
        {
            "market_hash_name": payload.market_hash_name,
            "name_cn": name_cn,
            "buy_platform": payload.buy_platform,
            "buy_price": payload.buy_price,
            "quantity": payload.quantity,
            "bought_at": payload.bought_at or db.utc_now_iso(),
            "trade_lock_days": payload.trade_lock_days,
            "note": payload.note,
        }
    )
    snapshots = {r["market_hash_name"]: r for r in db.fetch_all_items_with_snapshots()}
    return {"holding": _enrich_holding(created, snapshots)}


@router.patch("/{holding_id}")
def patch_holding(holding_id: int, payload: HoldingUpdate) -> dict[str, Any]:
    existing = db.get_holding(holding_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="未找到持仓记录")
    updated = db.update_holding(holding_id, payload.model_dump(exclude_none=True))
    snapshots = {r["market_hash_name"]: r for r in db.fetch_all_items_with_snapshots()}
    return {"holding": _enrich_holding(updated, snapshots)}


@router.post("/{holding_id}/sell")
def mark_holding_sold(holding_id: int, payload: HoldingSell) -> dict[str, Any]:
    existing = db.get_holding(holding_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="未找到持仓记录")

    qty = int(existing.get("quantity") or 1)
    if payload.sold_net_proceeds is not None:
        total_net = round(payload.sold_net_proceeds, 2)
    else:
        per_unit_net = calc_steam_net_proceeds(payload.sold_steam_price)["net_proceeds"]
        total_net = round(per_unit_net * qty, 2)

    updates: dict[str, Any] = {
        "status": "sold",
        "sold_steam_price": round(payload.sold_steam_price, 2),
        "sold_net_proceeds": total_net,
        "sold_at": payload.sold_at or db.utc_now_iso(),
    }
    if payload.note is not None:
        updates["note"] = payload.note

    updated = db.update_holding(holding_id, updates)
    snapshots = {r["market_hash_name"]: r for r in db.fetch_all_items_with_snapshots()}
    return {"holding": _enrich_holding(updated, snapshots)}


@router.delete("/{holding_id}")
def remove_holding(holding_id: int) -> dict[str, Any]:
    ok = db.delete_holding(holding_id)
    if not ok:
        raise HTTPException(status_code=404, detail="未找到持仓记录")
    return {"ok": True}
