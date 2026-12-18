"""Orchestrates provider selection, hybrid SteamDT+CSQAQ enrichment, and SQLite persistence."""

from __future__ import annotations

from datetime import date
import math
from typing import Any

from app import db
from app.providers.base import HistoryPoint, MarketItemQuote
from app.providers.csqaq import CSQAQProvider
from app.providers.demo import DemoProvider
from app.providers.steamdt import SteamDTProvider, SteamDTRateLimitError
from app.services.steam_fee import calc_knife_ratio


def _merge_quote(base: MarketItemQuote, extra: MarketItemQuote) -> MarketItemQuote:
    """Merge extra provider enrichment (IDs, C5/CSQAQ prices, image, 30d hints, candles) onto a quote."""
    base.csqaq_good_id = extra.csqaq_good_id or base.csqaq_good_id
    base.uuyp_id = base.uuyp_id or extra.uuyp_id
    base.buff_id = base.buff_id or extra.buff_id
    base.c5_id = base.c5_id or extra.c5_id
    base.image_url = extra.image_url or base.image_url
    base.category = base.category or extra.category
    base.rarity = base.rarity or extra.rarity
    base.steam_sell_price = base.steam_sell_price or extra.steam_sell_price
    base.steam_buy_price = base.steam_buy_price or extra.steam_buy_price
    base.steam_buy_num = base.steam_buy_num or extra.steam_buy_num
    if extra.steam_volume_24h:
        base.steam_volume_24h = max(base.steam_volume_24h or 0, extra.steam_volume_24h)
    base.uuyp_sell_price = base.uuyp_sell_price or extra.uuyp_sell_price
    base.uuyp_buy_price = base.uuyp_buy_price or extra.uuyp_buy_price
    base.uuyp_sell_num = base.uuyp_sell_num or extra.uuyp_sell_num
    base.buff_sell_price = base.buff_sell_price or extra.buff_sell_price
    base.buff_sell_num = base.buff_sell_num or extra.buff_sell_num
    base.c5_sell_price = base.c5_sell_price or extra.c5_sell_price
    base.c5_sell_num = base.c5_sell_num or extra.c5_sell_num
    base.eco_sell_price = base.eco_sell_price or extra.eco_sell_price
    base.eco_sell_num = base.eco_sell_num or extra.eco_sell_num
    base.change_1d_hint = extra.change_1d_hint if extra.change_1d_hint is not None else base.change_1d_hint
    base.change_7d_hint = extra.change_7d_hint if extra.change_7d_hint is not None else base.change_7d_hint
    base.change_30d_hint = extra.change_30d_hint if extra.change_30d_hint is not None else base.change_30d_hint
    if extra.candles:
        base.candles = extra.candles
    if extra.source not in base.source:
        base.source = f"{base.source}+{extra.source}"
    return base


def _persist_quotes(quotes: list[MarketItemQuote]) -> int:
    now = db.utc_now_iso()
    today_str = date.today().isoformat()
    items_rows: list[dict[str, Any]] = []
    snapshot_rows: list[dict[str, Any]] = []
    candles_rows: list[dict[str, Any]] = []

    for q in quotes:
        items_rows.append(
            {
                "market_hash_name": q.market_hash_name,
                "name_cn": q.name_cn or q.market_hash_name,
                "category": q.category,
                "rarity": q.rarity,
                "csqaq_good_id": q.csqaq_good_id,
                "uuyp_id": q.uuyp_id,
                "buff_id": q.buff_id,
                "c5_id": q.c5_id,
                "image_url": q.image_url,
                "updated_at": now,
            }
        )
        snapshot_rows.append(
            {
                "market_hash_name": q.market_hash_name,
                "steam_sell_price": q.steam_sell_price,
                "steam_buy_price": q.steam_buy_price,
                "steam_volume_24h": q.steam_volume_24h,
                "steam_buy_num": q.steam_buy_num,
                "uuyp_sell_price": q.uuyp_sell_price,
                "uuyp_buy_price": q.uuyp_buy_price,
                "uuyp_sell_num": q.uuyp_sell_num,
                "eco_sell_price": q.eco_sell_price,
                "eco_sell_num": q.eco_sell_num,
                "buff_sell_price": q.buff_sell_price,
                "buff_sell_num": q.buff_sell_num,
                "c5_sell_price": q.c5_sell_price,
                "c5_sell_num": q.c5_sell_num,
                "change_1d_hint": q.change_1d_hint,
                "change_7d_hint": q.change_7d_hint,
                "change_30d_hint": q.change_30d_hint,
                "source": q.source,
                "updated_at": now,
            }
        )
        if q.candles:
            for c in q.candles:
                candles_rows.append(
                    {
                        "market_hash_name": q.market_hash_name,
                        "candle_date": c.candle_date,
                        "steam_price": c.steam_price,
                        "uuyp_price": c.uuyp_price,
                        "eco_price": c.eco_price,
                        "buff_price": c.buff_price,
                        "volume": c.volume,
                        "source": q.source,
                    }
                )
        else:
            candles_rows.append(
                {
                    "market_hash_name": q.market_hash_name,
                    "candle_date": today_str,
                    "steam_price": q.steam_sell_price,
                    "uuyp_price": q.uuyp_sell_price,
                    "eco_price": q.eco_sell_price,
                    "buff_price": q.buff_sell_price,
                    "volume": q.steam_volume_24h,
                    "source": q.source,
                }
            )

    db.upsert_items_and_snapshots(items_rows, snapshot_rows)
    db.upsert_candles(candles_rows)
    return len(quotes)


def _rank_candidates_for_csqaq(quotes: list[MarketItemQuote]) -> list[MarketItemQuote]:
    """Pick the top value candidates (lowest ratio with healthy Steam buy price) for CSQAQ enrichment."""
    scored: list[tuple[float, MarketItemQuote]] = []
    for q in quotes:
        buys = [p for p in (q.uuyp_sell_price, q.buff_sell_price, q.c5_sell_price, q.eco_sell_price) if p and p > 0]
        if not buys or not q.steam_sell_price:
            continue
        ratio = calc_knife_ratio(min(buys), q.steam_sell_price)
        if ratio is None or ratio < 0.40 or ratio > 0.95:
            continue
        scored.append((ratio, q))
    scored.sort(key=lambda pair: pair[0])
    return [pair[1] for pair in scored]


async def _enrich_quotes_with_csqaq(
    quotes: list[MarketItemQuote],
    csqaq_token: str,
    enrich_limit: int = 6,
) -> int:
    """Enrich top candidates lacking image_url or multi-day candles using CSQAQ."""
    if not csqaq_token or enrich_limit <= 0:
        return 0
    provider = CSQAQProvider(csqaq_token)
    existing_map = {r["market_hash_name"]: r for r in db.fetch_all_items_with_snapshots()}
    candles_map = db.fetch_candles_grouped(days=30)

    candidates = _rank_candidates_for_csqaq(quotes)
    enriched_count = 0
    for q in candidates:
        if enriched_count >= enrich_limit:
            break
        existing = existing_map.get(q.market_hash_name, {})
        existing_candles = candles_map.get(q.market_hash_name, [])
        has_real_img = bool(existing.get("image_url") or q.image_url)
        has_history = len(existing_candles) >= 5
        if has_real_img and has_history:
            if existing.get("csqaq_good_id"):
                q.csqaq_good_id = existing["csqaq_good_id"]
            if existing.get("image_url"):
                q.image_url = existing["image_url"]
            continue

        good_id = existing.get("csqaq_good_id") or q.csqaq_good_id
        if not good_id:
            good_id = await provider.resolve_good_id(q.market_hash_name, q.name_cn)
        if not good_id:
            continue

        detail = await provider.fetch_good_detail(good_id)
        if detail:
            detail.candles = await provider.fetch_history_multi(good_id, days=30)
            _merge_quote(q, detail)
            enriched_count += 1
    return enriched_count


async def enrich_single_item_from_csqaq(market_hash_name: str) -> bool:
    """On-demand enrichment for one item when opening its detail modal."""
    csqaq_token = db.get_setting("csqaq_token", "").strip()
    mode = db.get_setting("provider_mode", "demo")
    if not csqaq_token or mode == "demo":
        return False

    row = db.fetch_item_detail(market_hash_name)
    if not row:
        return False

    candles = db.fetch_item_candles(market_hash_name, days=30)
    if len(candles) >= 5 and row.get("image_url"):
        return False

    provider = CSQAQProvider(csqaq_token)
    good_id = row.get("csqaq_good_id")
    if not good_id:
        good_id = await provider.resolve_good_id(market_hash_name, row.get("name_cn", ""))
    if not good_id:
        return False

    detail = await provider.fetch_good_detail(good_id)
    if not detail:
        return False
    detail.market_hash_name = market_hash_name
    detail.candles = await provider.fetch_history_multi(good_id, days=30)

    # Preserve existing SteamDT multi-platform prices when CSQAQ is only enriching
    merged = MarketItemQuote(
        market_hash_name=market_hash_name,
        name_cn=row.get("name_cn") or detail.name_cn,
        category=row.get("category") or detail.category,
        rarity=row.get("rarity") or detail.rarity,
        csqaq_good_id=detail.csqaq_good_id,
        uuyp_id=row.get("uuyp_id") or detail.uuyp_id,
        buff_id=row.get("buff_id") or detail.buff_id,
        c5_id=row.get("c5_id"),
        image_url=detail.image_url,
        steam_sell_price=row.get("steam_sell_price") or detail.steam_sell_price,
        steam_buy_price=row.get("steam_buy_price") or detail.steam_buy_price,
        steam_volume_24h=row.get("steam_volume_24h") or detail.steam_volume_24h,
        steam_buy_num=row.get("steam_buy_num") or detail.steam_buy_num,
        uuyp_sell_price=row.get("uuyp_sell_price") or detail.uuyp_sell_price,
        uuyp_buy_price=row.get("uuyp_buy_price") or detail.uuyp_buy_price,
        uuyp_sell_num=row.get("uuyp_sell_num") or detail.uuyp_sell_num,
        eco_sell_price=row.get("eco_sell_price"),
        eco_sell_num=row.get("eco_sell_num"),
        buff_sell_price=row.get("buff_sell_price") or detail.buff_sell_price,
        buff_sell_num=row.get("buff_sell_num") or detail.buff_sell_num,
        c5_sell_price=row.get("c5_sell_price"),
        c5_sell_num=row.get("c5_sell_num"),
        change_1d_hint=detail.change_1d_hint,
        change_7d_hint=detail.change_7d_hint,
        change_30d_hint=detail.change_30d_hint,
        source=row.get("source") or "csqaq",
        candles=detail.candles,
    )
    if "csqaq" not in merged.source:
        merged.source = f"{merged.source}+csqaq"
    _persist_quotes([merged])
    return True


async def enrich_item_history_only(market_hash_name: str, days: int = 90) -> bool:
    """Fast 2-call CSQAQ enrichment fetching multi-month Steam/UUYP candles for already-cached items."""
    csqaq_token = db.get_setting("csqaq_token", "").strip()
    mode = db.get_setting("provider_mode", "demo")
    if not csqaq_token or mode == "demo":
        return False

    row = db.fetch_item_detail(market_hash_name)
    if not row:
        return False

    provider = CSQAQProvider(csqaq_token)
    good_id = row.get("csqaq_good_id")
    if not good_id:
        good_id = await provider.resolve_good_id(market_hash_name, row.get("name_cn", ""))
    if not good_id:
        return False

    points = await provider.fetch_history_multi(int(good_id), days=days)
    if days >= 60:
        db.mark_item_history_90d_fetched(market_hash_name)
    if len(points) < 10:
        return False

    candles_rows = [
        {
            "market_hash_name": market_hash_name,
            "candle_date": p.candle_date,
            "steam_price": p.steam_price,
            "uuyp_price": p.uuyp_price,
            "eco_price": p.eco_price,
            "buff_price": p.buff_price,
            "volume": p.volume,
            "source": "csqaq",
        }
        for p in points
    ]
    db.upsert_candles(candles_rows)
    return True


def _parse_int_setting(settings: dict[str, str], key: str, default: int, lo: int, hi: int) -> int:
    """Safely parse and clamp an integer setting."""
    raw = str(settings.get(key, "")).strip()
    if not raw:
        return default
    try:
        val = int(float(raw))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, val))


async def _fetch_csqaq_rolling_batch(csqaq_token: str, page_index: int, batch_size: int) -> list[MarketItemQuote]:
    """Fetch one CSQAQ rank page and resolve missing market_hash_name mappings via cached get_good_id."""
    provider = CSQAQProvider(csqaq_token)
    raw_rows = await provider.fetch_rank_page_raw(page_index=page_index, page_size=batch_size)
    if not raw_rows:
        return []

    good_ids = [int(r["id"]) for r in raw_rows if r.get("id")]
    id_map = db.get_csqaq_id_map(good_ids)
    missing = [gid for gid in good_ids if gid not in id_map]
    if missing:
        id_rows = await provider.fetch_good_id_page(page_index=page_index, page_size=batch_size)
        if id_rows:
            db.upsert_csqaq_id_cache(id_rows)
            for item in id_rows:
                id_map[int(item["csqaq_good_id"])] = str(item["market_hash_name"])

    quotes: list[MarketItemQuote] = []
    for row in raw_rows:
        gid_raw = row.get("id")
        if not gid_raw:
            continue
        gid = int(gid_raw)
        mhn = id_map.get(gid)
        if not mhn:
            continue
        parsed = provider.parse_rank_row(row, mhn)
        if parsed is not None:
            quotes.append(parsed)
    return quotes


async def sync_market_data(
    jitter: bool = False,
    enrich_limit: int = 6,
    allow_extend_pages: bool = False,
) -> dict[str, Any]:
    """Sync market quotes using rolling multi-batch local caching and periodic refresh."""
    settings = db.get_all_settings()
    mode = settings.get("provider_mode", "demo")
    csqaq_token = settings.get("csqaq_token", "").strip()
    steamdt_key = settings.get("steamdt_api_key", "").strip()
    now = db.utc_now_iso()

    catalog_target = _parse_int_setting(settings, "catalog_target_items", 2000, 100, 5000)
    batch_size = _parse_int_setting(settings, "sync_batch_size", 500, 100, 500)
    base_pages = max(1, math.ceil(catalog_target / batch_size))
    max_pages_cap = base_pages + 3
    stored_pages = _parse_int_setting(settings, "total_sync_pages", base_pages, base_pages, max_pages_cap)
    raw_cursor = _parse_int_setting(settings, "csqaq_page_cursor", 1, 1, 1000)
    pre_cached_total = db.count_items()

    if allow_extend_pages:
        current_page = raw_cursor if 1 <= raw_cursor <= max_pages_cap else 1
        total_pages = max(stored_pages, current_page) if pre_cached_total >= catalog_target else max(base_pages, current_page)
    else:
        total_pages = stored_pages if pre_cached_total >= catalog_target else base_pages
        current_page = raw_cursor if 1 <= raw_cursor <= total_pages else 1

    next_page = current_page
    steamdt_cursor = _parse_int_setting(settings, "steamdt_batch_cursor", 0, 0, 1000000)
    next_steamdt_cursor = steamdt_cursor

    try:
        quotes: list[MarketItemQuote] = []
        enriched = 0
        steamdt_note = ""
        used_rolling_csqaq = False

        if mode == "demo":
            quotes = await DemoProvider(jitter=jitter).fetch_quotes()
        elif mode == "csqaq":
            quotes = await _fetch_csqaq_rolling_batch(csqaq_token, current_page, batch_size)
            if not quotes and current_page > 1:
                current_page = 1
                quotes = await _fetch_csqaq_rolling_batch(csqaq_token, 1, batch_size)
            next_page = 1 if current_page >= total_pages else current_page + 1
            used_rolling_csqaq = True
            if quotes:
                enriched = await _enrich_quotes_with_csqaq(quotes, csqaq_token, enrich_limit=enrich_limit)
        elif mode == "steamdt":
            db_total = db.count_items()
            slice_items: list[dict[str, str]] | None = None
            total_pool = db_total
            if db_total >= 100:
                slice_items, total_pool = db.fetch_steamdt_rotation_slice(steamdt_cursor, 100)
            quotes = await SteamDTProvider(steamdt_key).fetch_quotes(watch_items=slice_items)
            step = len(slice_items) if slice_items else len(quotes)
            if total_pool > 0:
                next_steamdt_cursor = (steamdt_cursor + max(1, step)) % total_pool
        elif mode == "hybrid":
            if not steamdt_key and not csqaq_token:
                raise ValueError("混合模式至少需要配置 CSQAQ ApiToken 或 SteamDT API_KEY")

            quotes_by_hash: dict[str, MarketItemQuote] = {}
            if csqaq_token:
                batch_quotes = await _fetch_csqaq_rolling_batch(csqaq_token, current_page, batch_size)
                if not batch_quotes and current_page > 1:
                    current_page = 1
                    batch_quotes = await _fetch_csqaq_rolling_batch(csqaq_token, 1, batch_size)
                for q in batch_quotes:
                    quotes_by_hash[q.market_hash_name] = q
                next_page = 1 if current_page >= total_pages else current_page + 1
                used_rolling_csqaq = True

            if steamdt_key:
                db_total = db.count_items()
                slice_items = None
                total_pool = db_total
                if db_total >= 100 and steamdt_cursor > 0:
                    slice_items, total_pool = db.fetch_steamdt_rotation_slice(steamdt_cursor, 100)
                elif db_total >= 100 and not csqaq_token:
                    slice_items, total_pool = db.fetch_steamdt_rotation_slice(steamdt_cursor, 100)
                try:
                    sdt_quotes = await SteamDTProvider(steamdt_key).fetch_quotes(watch_items=slice_items)
                    for sq in sdt_quotes:
                        if sq.market_hash_name in quotes_by_hash:
                            _merge_quote(quotes_by_hash[sq.market_hash_name], sq)
                        else:
                            quotes_by_hash[sq.market_hash_name] = sq
                    step = len(slice_items) if slice_items else len(sdt_quotes)
                    denom = max(1, total_pool or len(quotes_by_hash))
                    next_steamdt_cursor = (steamdt_cursor + max(1, step)) % denom
                except SteamDTRateLimitError as rate_exc:
                    if quotes_by_hash:
                        steamdt_note = "（SteamDT 冷却中，已优先完成本批 CSQAQ 缓存）"
                    elif db.count_items() > 0:
                        msg = str(rate_exc)
                        db.update_settings(
                            {
                                "last_sync_at": now,
                                "last_sync_status": "ok",
                                "last_sync_message": msg,
                            }
                        )
                        return {"ok": True, "mode": mode, "synced_count": 0, "message": msg}
                    else:
                        raise

            quotes = list(quotes_by_hash.values())
            if csqaq_token and quotes:
                enriched = await _enrich_quotes_with_csqaq(quotes, csqaq_token, enrich_limit=enrich_limit)
        else:
            quotes = await DemoProvider(jitter=jitter).fetch_quotes()

        if mode != "demo" and quotes:
            db.clear_demo_market_data()
        count = _persist_quotes(quotes)
        cached_total = db.count_items()

        if used_rolling_csqaq:
            if allow_extend_pages and cached_total < catalog_target and current_page < max_pages_cap and count > 0:
                next_page = current_page + 1
                total_pages = max(total_pages, next_page)
            else:
                if cached_total >= catalog_target:
                    total_pages = max(total_pages, current_page)
                next_page = 1 if current_page >= total_pages else current_page + 1

        settings_updates: dict[str, str] = {
            "last_sync_at": now,
            "last_sync_status": "ok",
            "steamdt_batch_cursor": str(next_steamdt_cursor),
            "total_sync_pages": str(total_pages),
        }

        if used_rolling_csqaq:
            settings_updates["csqaq_page_cursor"] = str(next_page)
            settings_updates["last_synced_page"] = str(current_page)
            kline_note = f"；已补全 {enriched} 件 30 日 K 线" if enriched > 0 else ""
            msg = (
                f"第 {current_page}/{total_pages} 批已缓存在本地：本次写入 {count} 件"
                f"（本地累计 {cached_total} / 目标 {catalog_target} 件），下次将自动拉取第 {next_page} 批"
                f"{kline_note}{steamdt_note}"
            )
        else:
            extra_note = f"（已补全 {enriched} 件 CSQAQ 高清图与 30 日历史走势）" if enriched > 0 else ""
            msg = f"已从 {mode} 同步 {count} 件饰品实时行情（本地共 {cached_total} 件）{extra_note}"

        settings_updates["last_sync_message"] = msg
        db.update_settings(settings_updates)
        return {
            "ok": True,
            "mode": mode,
            "synced_count": count,
            "cached_total": cached_total,
            "batch_page": current_page if used_rolling_csqaq else 1,
            "total_pages": total_pages if used_rolling_csqaq else 1,
            "next_sync_page": next_page if used_rolling_csqaq else 1,
            "enriched_count": enriched,
            "message": msg,
        }
    except Exception as exc:
        err_msg = f"{mode} 同步失败: {exc}"
        db.update_settings(
            {
                "last_sync_at": now,
                "last_sync_status": "error",
                "last_sync_message": err_msg,
            }
        )
        return {"ok": False, "mode": mode, "synced_count": 0, "message": err_msg}


async def ensure_seeded_demo() -> None:
    """Seed initial demo catalog if the database has no items yet."""
    if db.count_items() == 0:
        await sync_market_data(jitter=False)
