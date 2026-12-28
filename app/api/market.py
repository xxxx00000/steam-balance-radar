"""Market recommendations, beginner smart-picks, trend details, and Steam verification API."""

from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app import db
from app.providers.manager import (
    enrich_item_from_steamdt,
    enrich_single_item_from_csqaq,
    _persist_quotes,
)
from app.providers.steam_market import fetch_price_overview
from app.providers.steamdt import SteamDTProvider
from app.providers.csqaq import CSQAQProvider
from app.services import scheduler
from app.services.scoring import (
    GOAL_TO_STRATEGY,
    TIER_RANK,
    build_smart_picks,
    latest_market_regime,
    score_item,
)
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
    max_ratio: float = Query(0.80, ge=0.50, le=0.95),
    include_cheap_cases: bool = Query(False),
) -> dict[str, Any]:
    strategy = GOAL_TO_STRATEGY.get(goal, "balanced")
    rows = db.fetch_all_items_with_snapshots()
    candles_map = db.fetch_candles_grouped(days=60)
    mkt_regime = latest_market_regime(candles_map)
    settings = db.get_all_settings()

    scored = [
        score_item(
            item=row,
            snapshot=row,
            candles=candles_map.get(row["market_hash_name"], []),
            strategy=strategy,
            platform_filter=platform,
            market_regime=mkt_regime,
        )
        for row in rows
    ]

    result = build_smart_picks(
        scored,
        budget=budget,
        goal=goal,
        limit=9,
        max_ratio=max_ratio,
        min_unit_price=12.0,
        include_cheap_cases=include_cheap_cases,
        macro_raw=settings.get("macro_market_json", ""),
    )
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
    min_tier: str = Query(""),
    search: str = Query(""),
    sort_by: str = Query("total_score"),
    sort_dir: str = Query("desc"),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=20, le=500),
) -> dict[str, Any]:
    rows = db.fetch_all_items_with_snapshots()
    candles_map = db.fetch_candles_grouped(days=60)
    mkt_regime = latest_market_regime(candles_map)

    all_scored = [
        score_item(
            item=row,
            snapshot=row,
            candles=candles_map.get(row["market_hash_name"], []),
            strategy=strategy,
            platform_filter=platform,
            market_regime=mkt_regime,
        )
        for row in rows
    ]

    kw = search.strip().lower()
    clean_min_tier = min_tier.strip().upper()
    min_tier_rank = TIER_RANK.get(clean_min_tier, 0) if clean_min_tier in TIER_RANK else 0
    filtered: list[dict[str, Any]] = []
    for item in all_scored:
        buy_p = item.get("best_buy_price")
        ratio = item.get("ratio_clearing") or item.get("ratio_sell")
        vol = int(item.get("steam_volume_24h") or 0)
        cv_14 = float(item.get("cv_14d") or 0.0)
        tier_rank = TIER_RANK.get(item.get("liquidity_tier", "D"), 0)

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
        if min_tier_rank > 0 and tier_rank < min_tier_rank:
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
        "ratio_clearing",
        "ratio_sell",
        "ratio_buy",
        "best_buy_price",
        "steam_sell_price",
        "steam_volume_24h",
        "liquidity_score",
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
    if key_name in ("ratio_clearing", "ratio_sell", "ratio_buy") and not reverse:
        filtered.sort(key=lambda o: (1 if o.get(key_name) is None else 0, float(o.get(key_name) or 999)))

    valid_ratios = [
        (it.get("ratio_clearing") or it.get("ratio_sell"))
        for it in filtered
        if (it.get("ratio_clearing") or it.get("ratio_sell")) is not None and it.get("risk_level") != "high"
    ]
    low_risk_good = [
        it for it in filtered
        if it.get("risk_level") != "high"
        and it.get("liquidity_tier") in ("S", "A", "B")
        and ((it.get("ratio_clearing") or it.get("ratio_sell") or 99) <= 0.80)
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
            sdt_key = db.get_setting("steamdt_api_key", "").strip()
            if sdt_key:
                await enrich_item_from_steamdt(market_hash_name, sdt_key, days=90, include_quote=False)
            await enrich_single_item_from_csqaq(market_hash_name)
            row = db.fetch_item_detail(market_hash_name) or row
        except Exception:
            pass

    candles = db.fetch_item_candles(market_hash_name, days=60)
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
    source_used = "steam_live"
    if not res.get("ok"):
        # Domestic fallback: SteamDT real-time single quote + 7d avg, then CSQAQ good detail
        sdt_key = db.get_setting("steamdt_api_key", "").strip()
        csqaq_token = db.get_setting("csqaq_token", "").strip()
        fallback_ok = False
        if sdt_key:
            try:
                sdt = SteamDTProvider(sdt_key)
                q = await sdt.fetch_single_quote(market_hash_name, name_cn=row.get("name_cn", ""))
                avg_map = await sdt.fetch_avg_prices_parsed(market_hash_name)
                if q and q.steam_sell_price:
                    q.steam_avg_7d = avg_map["steam_avg_7d"]
                    q.buff_avg_7d = avg_map["buff_avg_7d"]
                    q.uuyp_avg_7d = avg_map["uuyp_avg_7d"]
                    q.c5_avg_7d = avg_map["c5_avg_7d"]
                    _persist_quotes([q])
                    res = {
                        "ok": True,
                        "source": "steamdt_live",
                        "lowest_price": q.steam_sell_price,
                        "median_price": avg_map["steam_avg_7d"],
                        "volume": None,
                    }
                    source_used = "steamdt_live"
                    fallback_ok = True
            except Exception:
                pass
        if not fallback_ok and csqaq_token and row.get("csqaq_good_id"):
            try:
                cq = CSQAQProvider(csqaq_token)
                detail = await cq.fetch_good_detail(int(row["csqaq_good_id"]))
                if detail and detail.steam_sell_price:
                    _persist_quotes([detail])
                    res = {
                        "ok": True,
                        "source": "csqaq_live",
                        "lowest_price": detail.steam_sell_price,
                        "median_price": None,
                        "volume": detail.steam_turnover_24h,
                    }
                    source_used = "csqaq_live"
                    fallback_ok = True
            except Exception:
                pass
        if not fallback_ok:
            return {
                "ok": False,
                "error": res.get("error") or "校对失败（Steam直连超时且备用源暂无报价）",
                "item": None,
            }
    else:
        db.update_snapshot_steam_price(
            market_hash_name,
            res.get("lowest_price"),
            res.get("volume"),
            steam_median_price=res.get("median_price"),
        )
        res["source"] = source_used

    updated_row = db.fetch_item_detail(market_hash_name) or row
    candles = db.fetch_item_candles(market_hash_name, days=60)
    scored = score_item(item=updated_row, snapshot=updated_row, candles=candles)
    return {
        "ok": True,
        "steam_overview": res,
        "item": scored,
    }
