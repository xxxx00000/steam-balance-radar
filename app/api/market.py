"""Market recommendations, beginner smart-picks, trend details, and Steam verification API."""

from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app import db
from app.providers.manager import enrich_single_item_from_csqaq
from app.providers.steam_market import fetch_price_overview
from app.services import scheduler
from app.services.scoring import GOAL_TO_STRATEGY, build_smart_picks, score_item
from app.services.steam_fee import calc_knife_ratio

router = APIRouter(prefix="/api/market", tags=["market"])


def _sync_progress_summary(settings: dict[str, str]) -> dict[str, Any]:
    """Build common rolling cache & sync status fields for market summary payloads."""
    target = max(100, int(settings.get("catalog_target_items", "2000") or 2000))
    batch_size = max(100, int(settings.get("sync_batch_size", "500") or 500))
    base_pages = max(1, math.ceil(target / batch_size))
    stored_pages = int(settings.get("total_sync_pages", str(base_pages)) or base_pages)
    total_pages = max(base_pages, min(base_pages + 3, stored_pages))
    next_page = int(settings.get("csqaq_page_cursor", "1") or 1)
    if next_page < 1 or next_page > total_pages:
        next_page = 1
    last_page = int(settings.get("last_synced_page", "0") or 0)
    return {
        "provider_mode": settings.get("provider_mode", "demo"),
        "last_sync_at": settings.get("last_sync_at", ""),
        "last_sync_status": settings.get("last_sync_status", "idle"),
        "last_sync_message": settings.get("last_sync_message", ""),
        "catalog_target_items": target,
        "last_synced_page": last_page,
        "total_sync_pages": total_pages,
        "next_sync_page": next_page,
        **scheduler.get_sync_runtime_status(),
    }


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
        **_sync_progress_summary(settings),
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
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=20, le=500),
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
    total_filtered = len(filtered)
    total_pages = max(1, math.ceil(total_filtered / page_size))
    safe_page = min(page, total_pages)
    start = (safe_page - 1) * page_size
    paged_items = filtered[start : start + page_size]

    return {
        "items": paged_items,
        "pagination": {
            "page": safe_page,
            "page_size": page_size,
            "total_filtered": total_filtered,
            "total_pages": total_pages,
        },
        "summary": {
            "total_items": len(all_scored),
            "matched_items": total_filtered,
            "lowest_ratio": min(valid_ratios) if valid_ratios else None,
            "low_risk_good_count": len(low_risk_good),
            "unread_alerts": db.count_unread_alerts(),
            **_sync_progress_summary(settings),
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
