"""Market recommendations, beginner smart-picks, trend details, and Steam verification API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app import db
from app.providers.manager import enrich_single_item_from_csqaq
from app.providers.steam_market import fetch_price_overview
from app.services.scoring import GOAL_TO_STRATEGY, build_smart_picks, score_item
from app.services.steam_fee import calc_knife_ratio

router = APIRouter(prefix="/api/market", tags=["market"])


@router.get("/smart-picks")
def get_smart_picks(
    budget: float = Query(500.0, ge=1.0, le=100000.0),
    goal: str = Query("safe"),
    platform: str = Query("best"),
    max_ratio: float = Query(0.75, ge=0.50, le=0.95),
    include_cheap_cases: bool = Query(False),
) -> dict[str, Any]:
    strategy = GOAL_TO_STRATEGY.get(goal, "balanced")
    rows = db.fetch_all_items_with_snapshots()
    candles_map = db.fetch_candles_grouped(days=30)

    scored = [
        score_item(
            item=row,
            snapshot=row,
            candles=candles_map.get(row["market_hash_name"], []),
            strategy=strategy,
            platform_filter=platform,
        )
        for row in rows
    ]

    result = build_smart_picks(
        scored,
        budget=budget,
        goal=goal,
        limit=9,
        max_ratio=max_ratio,
        include_cheap_cases=include_cheap_cases,
    )
    settings = db.get_all_settings()
    result["summary"] = {
        "total_items": len(scored),
        "unread_alerts": db.count_unread_alerts(),
        "provider_mode": settings.get("provider_mode", "demo"),
        "last_sync_at": settings.get("last_sync_at", ""),
        "last_sync_status": settings.get("last_sync_status", "idle"),
        "last_sync_message": settings.get("last_sync_message", ""),
    }
    return result


@router.get("/recommendations")
def get_recommendations(
    strategy: str = Query("balanced"),
    platform: str = Query("best"),
    min_price: float | None = Query(None),
    max_price: float | None = Query(None),
    max_ratio: float | None = Query(None),
    min_volume: int | None = Query(None),
    max_cv: float | None = Query(None),
    hide_high_risk: bool = Query(False),
    search: str = Query(""),
    sort_by: str = Query("total_score"),
    sort_dir: str = Query("desc"),
) -> dict[str, Any]:
    rows = db.fetch_all_items_with_snapshots()
    candles_map = db.fetch_candles_grouped(days=30)

    all_scored = [
        score_item(
            item=row,
            snapshot=row,
            candles=candles_map.get(row["market_hash_name"], []),
            strategy=strategy,
            platform_filter=platform,
        )
        for row in rows
    ]

    kw = search.strip().lower()
    filtered: list[dict[str, Any]] = []
    for item in all_scored:
        buy_p = item.get("best_buy_price")
        ratio = item.get("ratio_sell")
        vol = int(item.get("steam_volume_24h") or 0)
        cv_14 = float(item.get("cv_14d") or 0.0)

        if min_price is not None and (buy_p is None or buy_p < min_price):
            continue
        if max_price is not None and (buy_p is None or buy_p > max_price):
            continue
        if max_ratio is not None and (ratio is None or ratio > max_ratio):
            continue
        if min_volume is not None and vol < min_volume:
            continue
        if max_cv is not None and cv_14 > max_cv:
            continue
        if hide_high_risk and item.get("risk_level") == "high":
            continue
        if kw:
            haystack = f"{item['market_hash_name']} {item['name_cn']} {item.get('category', '')}".lower()
            if kw not in haystack:
                continue
        filtered.append(item)

    reverse = sort_dir.lower() != "asc"
    valid_sort_fields = {
        "total_score",
        "ratio_sell",
        "ratio_buy",
        "best_buy_price",
        "steam_sell_price",
        "steam_volume_24h",
        "cv_14d",
        "change_7d_pct",
        "price_percentile_30d",
    }
    key_name = sort_by if sort_by in valid_sort_fields else "total_score"

    def _sort_key(obj: dict[str, Any]) -> tuple[int, float]:
        val = obj.get(key_name)
        if val is None:
            return (1, 0.0) if not reverse else (0, -1e9)
        return (0, float(val))

    filtered.sort(key=_sort_key, reverse=reverse)
    if key_name in ("ratio_sell", "ratio_buy") and not reverse:
        filtered.sort(key=lambda o: (1 if o.get(key_name) is None else 0, float(o.get(key_name) or 999)))

    valid_ratios = [it["ratio_sell"] for it in filtered if it.get("ratio_sell") is not None]
    low_risk_good = [
        it for it in filtered
        if it.get("risk_level") == "low" and (it.get("ratio_sell") or 99) <= 0.78
    ]
    settings = db.get_all_settings()

    return {
        "items": filtered,
        "summary": {
            "total_items": len(all_scored),
            "matched_items": len(filtered),
            "lowest_ratio": min(valid_ratios) if valid_ratios else None,
            "low_risk_good_count": len(low_risk_good),
            "unread_alerts": db.count_unread_alerts(),
            "provider_mode": settings.get("provider_mode", "demo"),
            "last_sync_at": settings.get("last_sync_at", ""),
            "last_sync_status": settings.get("last_sync_status", "idle"),
            "last_sync_message": settings.get("last_sync_message", ""),
        },
    }


@router.get("/items/{market_hash_name:path}")
async def get_item_detail(
    market_hash_name: str,
    strategy: str = Query("balanced"),
    platform: str = Query("best"),
    enrich: bool = Query(True),
) -> dict[str, Any]:
    row = db.fetch_item_detail(market_hash_name)
    if row is None:
        raise HTTPException(status_code=404, detail="未找到该饰品")

    if enrich:
        try:
            enriched = await enrich_single_item_from_csqaq(market_hash_name)
            if enriched:
                row = db.fetch_item_detail(market_hash_name) or row
        except Exception:
            pass

    candles = db.fetch_item_candles(market_hash_name, days=30)
    scored = score_item(
        item=row,
        snapshot=row,
        candles=candles,
        strategy=strategy,
        platform_filter=platform,
    )

    enriched_candles = []
    for c in candles:
        steam_p = c.get("steam_price")
        candidates = [
            p for p in (c.get("uuyp_price"), c.get("eco_price"), c.get("buff_price"))
            if p is not None and p > 0
        ]
        best_p = min(candidates) if candidates else None
        enriched_candles.append(
            {
                **c,
                "ratio_sell": calc_knife_ratio(best_p, steam_p),
            }
        )

    return {
        "item": scored,
        "candles": enriched_candles,
    }


@router.post("/items/{market_hash_name:path}/verify-steam")
async def verify_steam_price(market_hash_name: str) -> dict[str, Any]:
    row = db.fetch_item_detail(market_hash_name)
    if row is None:
        raise HTTPException(status_code=404, detail="未找到该饰品")

    res = await fetch_price_overview(market_hash_name)
    if not res.get("ok"):
        return {
            "ok": False,
            "error": res.get("error") or "校对失败",
            "item": None,
        }

    lowest = res.get("lowest_price")
    vol = res.get("volume")
    db.update_snapshot_steam_price(market_hash_name, lowest, vol)

    updated_row = db.fetch_item_detail(market_hash_name) or row
    candles = db.fetch_item_candles(market_hash_name, days=30)
    scored = score_item(item=updated_row, snapshot=updated_row, candles=candles)
    return {
        "ok": True,
        "steam_overview": res,
        "item": scored,
    }
