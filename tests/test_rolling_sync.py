"""Unit and integration tests for rolling multi-batch local cache & pagination."""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.providers.base import MarketItemQuote
from app.providers.csqaq import CSQAQProvider
from app.providers.manager import sync_market_data
from app.providers.steamdt import SteamDTProvider, SteamDTRateLimitError
from app.services import scheduler


def test_db_csqaq_id_cache_and_rotation_slice(tmp_path):
    db_path = tmp_path / "rolling_db.db"
    db.init_db(db_path)

    db.upsert_csqaq_id_cache(
        [
            {"csqaq_good_id": 101, "market_hash_name": "AK-47 | Slate (Field-Tested)", "name_cn": "AK-47 | 墨岩 (久经沙场)"},
            {"csqaq_good_id": 102, "market_hash_name": "AWP | Atheris (Field-Tested)", "name_cn": "AWP | 树蝰 (久经沙场)"},
        ],
        db_path=db_path,
    )
    mapping = db.get_csqaq_id_map([101, 102, 999], db_path=db_path)
    assert mapping == {
        101: "AK-47 | Slate (Field-Tested)",
        102: "AWP | Atheris (Field-Tested)",
    }

    items = []
    snaps = []
    for idx in range(5):
        h = f"Item {idx:02d}"
        items.append(
            {
                "market_hash_name": h,
                "name_cn": f"饰品 {idx:02d}",
                "category": "步枪",
                "rarity": "保密",
                "csqaq_good_id": idx + 1,
                "uuyp_id": None,
                "buff_id": None,
                "c5_id": None,
                "image_url": None,
                "updated_at": db.utc_now_iso(),
            }
        )
        snaps.append(
            {
                "market_hash_name": h,
                "steam_sell_price": 100.0,
                "steam_buy_price": 85.0,
                "steam_volume_24h": 50,
                "steam_buy_num": 20,
                "uuyp_sell_price": 62.0,
                "uuyp_buy_price": None,
                "uuyp_sell_num": 15,
                "eco_sell_price": None,
                "eco_sell_num": None,
                "buff_sell_price": 64.0,
                "buff_sell_num": 20,
                "c5_sell_price": None,
                "c5_sell_num": None,
                "change_1d_hint": 0.0,
                "change_7d_hint": 0.5,
                "change_30d_hint": 1.0,
                "source": "csqaq",
                "updated_at": db.utc_now_iso(),
            }
        )
    db.upsert_items_and_snapshots(items, snaps, db_path=db_path)

    slice1, total = db.fetch_steamdt_rotation_slice(offset=0, limit=3, db_path=db_path)
    assert total == 5
    assert [s["market_hash_name"] for s in slice1] == ["Item 00", "Item 01", "Item 02"]

    slice2, _ = db.fetch_steamdt_rotation_slice(offset=3, limit=3, db_path=db_path)
    assert [s["market_hash_name"] for s in slice2] == ["Item 03", "Item 04"]

    slice_wrap, _ = db.fetch_steamdt_rotation_slice(offset=99, limit=2, db_path=db_path)
    assert [s["market_hash_name"] for s in slice_wrap] == ["Item 00", "Item 01"]


def test_parse_rank_row_filtering():
    provider = CSQAQProvider("dummy_token")
    valid = provider.parse_rank_row(
        {
            "id": 12,
            "name": "AK-47 | 红线 (久经沙场)",
            "rarity_localized_name": "保密",
            "img": "https://example.com/ak.png",
            "steam_sell_price": 120.0,
            "steam_buy_price": 100.0,
            "steam_sell_num": 40,
            "steam_buy_num": 200,
            "yyyp_sell_price": 75.0,
            "yyyp_sell_num": 12,
            "buff_sell_price": 78.0,
            "buff_sell_num": 25,
            "sell_price_rate_1": -0.5,
            "sell_price_rate_7": 1.2,
            "sell_price_rate_30": 3.4,
        },
        "AK-47 | Redline (Field-Tested)",
    )
    assert valid is not None
    assert valid.category == "步枪"
    assert valid.uuyp_sell_price == 75.0
    assert valid.change_7d_hint == 1.2

    # Filter out rows with zero Steam sell price or zero listing stock
    no_stock = provider.parse_rank_row(
        {
            "id": 13,
            "name": "Zero Stock",
            "steam_sell_price": 100.0,
            "steam_sell_num": 0,
            "yyyp_sell_price": 60.0,
            "yyyp_sell_num": 0,
            "buff_sell_price": 62.0,
            "buff_sell_num": 0,
        },
        "Zero | Stock",
    )
    assert no_stock is None


def test_rolling_sync_accumulates_and_wraps_with_steamdt_cooldown(tmp_path, monkeypatch):
    db_file = tmp_path / "rolling_sync.db"
    monkeypatch.setenv("RADAR_DB_PATH", str(db_file))
    db.init_db()
    db.update_settings(
        {
            "provider_mode": "hybrid",
            "csqaq_token": "mock_csqaq",
            "steamdt_api_key": "mock_steamdt",
            "catalog_target_items": "200",
            "sync_batch_size": "100",
            "csqaq_page_cursor": "1",
        }
    )
    # Bypass Field bounds via direct DB setting update for compact 2-page test (page 1 & 2)
    rank_pages = {
        1: [
            {"id": 1, "name": "AK-47 | Page1A", "steam_sell_price": 100.0, "steam_sell_num": 30, "steam_buy_num": 60, "yyyp_sell_price": 62.0, "yyyp_sell_num": 10},
            {"id": 2, "name": "AWP | Page1B", "steam_sell_price": 150.0, "steam_sell_num": 25, "steam_buy_num": 50, "yyyp_sell_price": 95.0, "yyyp_sell_num": 8},
        ],
        2: [
            {"id": 3, "name": "USP-S | Page2A", "steam_sell_price": 80.0, "steam_sell_num": 40, "steam_buy_num": 80, "yyyp_sell_price": 49.0, "yyyp_sell_num": 12},
            {"id": 4, "name": "M4A1-S | Page2B", "steam_sell_price": 200.0, "steam_sell_num": 20, "steam_buy_num": 40, "yyyp_sell_price": 125.0, "yyyp_sell_num": 6},
        ],
    }
    good_pages = {
        1: [
            {"csqaq_good_id": 1, "market_hash_name": "AK-47 | Page1A", "name_cn": "AK-47 | Page1A"},
            {"csqaq_good_id": 2, "market_hash_name": "AWP | Page1B", "name_cn": "AWP | Page1B"},
        ],
        2: [
            {"csqaq_good_id": 3, "market_hash_name": "USP-S | Page2A", "name_cn": "USP-S | Page2A"},
            {"csqaq_good_id": 4, "market_hash_name": "M4A1-S | Page2B", "name_cn": "M4A1-S | Page2B"},
        ],
    }

    async def fake_rank_page(self, page_index: int, page_size: int = 500):
        return rank_pages.get(page_index, [])

    async def fake_good_id_page(self, page_index: int, page_size: int = 500):
        return good_pages.get(page_index, [])

    sdt_calls = {"count": 0}

    async def fake_sdt_fetch(self, watch_items=None, respect_cooldown=True):
        sdt_calls["count"] += 1
        if sdt_calls["count"] == 2:
            raise SteamDTRateLimitError("cooldown")
        return [
            MarketItemQuote(
                market_hash_name="AK-47 | Page1A",
                name_cn="AK-47 | Page1A",
                c5_sell_price=61.0,
                c5_sell_num=7,
                c5_id="c5_1",
                source="steamdt",
            )
        ]

    monkeypatch.setattr(CSQAQProvider, "fetch_rank_page_raw", fake_rank_page)
    monkeypatch.setattr(CSQAQProvider, "fetch_good_id_page", fake_good_id_page)
    monkeypatch.setattr(SteamDTProvider, "fetch_quotes", fake_sdt_fetch)

    # Batch 1 -> fetches page 1 + SteamDT C5 merge, advances cursor to 2
    res1 = asyncio.run(sync_market_data(jitter=False, enrich_limit=0))
    assert res1["ok"] is True
    assert res1["batch_page"] == 1
    assert res1["total_pages"] == 2
    assert db.count_items() == 2
    detail_p1 = db.fetch_item_detail("AK-47 | Page1A")
    assert detail_p1 is not None and detail_p1["c5_sell_price"] == 61.0

    # Batch 2 -> fetches page 2 while SteamDT hits cooldown -> soft success, accumulates to 4 items, wraps cursor to 1
    res2 = asyncio.run(sync_market_data(jitter=False, enrich_limit=0))
    assert res2["ok"] is True
    assert res2["batch_page"] == 2
    assert res2["next_sync_page"] == 1
    assert db.count_items() == 4
    assert "cooldown" in res2["message"] or "冷却" in res2["message"]

    # Batch 3 -> wraps back to page 1 to refresh old batch without losing page 2 items
    res3 = asyncio.run(sync_market_data(jitter=False, enrich_limit=0))
    assert res3["ok"] is True
    assert res3["batch_page"] == 1
    assert db.count_items() == 4


def test_recommendations_pagination_and_settings_api(tmp_path, monkeypatch):
    db_file = tmp_path / "api_pagination.db"
    monkeypatch.setenv("RADAR_DB_PATH", str(db_file))
    with TestClient(app) as tc:
        put_res = tc.put(
            "/api/settings",
            json={"catalog_target_items": 2000, "sync_batch_size": 500},
        )
        assert put_res.status_code == 200
        st = put_res.json()["settings"]
        assert st["catalog_target_items"] == 2000
        assert st["sync_batch_size"] == 500
        assert st["total_sync_pages"] == 4
        assert st["cached_items_count"] >= 40
        assert "is_autofilling" in st
        assert "is_syncing" in st

        smart = tc.get("/api/market/smart-picks")
        assert smart.status_code == 200
        sm_summary = smart.json()["summary"]
        assert "is_autofilling" in sm_summary
        assert "is_syncing" in sm_summary

        page1 = tc.get("/api/market/recommendations?page=1&page_size=20")
        assert page1.status_code == 200
        p1 = page1.json()
        assert len(p1["items"]) == 20
        assert p1["pagination"]["page"] == 1
        assert p1["pagination"]["total_pages"] >= 2

        page2 = tc.get("/api/market/recommendations?page=2&page_size=20")
        assert page2.status_code == 200
        p2 = page2.json()
        assert len(p2["items"]) == 20
        assert p2["pagination"]["page"] == 2
        p1_names = {i["market_hash_name"] for i in p1["items"]}
        p2_names = {i["market_hash_name"] for i in p2["items"]}
        assert p1_names.isdisjoint(p2_names)


def test_autofill_eligibility_and_auto_stop(tmp_path, monkeypatch):
    db_file = tmp_path / "autofill_loop.db"
    monkeypatch.setenv("RADAR_DB_PATH", str(db_file))
    db.init_db()

    # Demo mode must never trigger autofill
    db.update_settings({"provider_mode": "demo", "catalog_target_items": "100"})
    assert scheduler.needs_autofill() is False

    # Hybrid without tokens must not trigger autofill
    db.update_settings({"provider_mode": "hybrid", "csqaq_token": "", "steamdt_api_key": ""})
    assert scheduler.needs_autofill() is False

    # Hybrid with CSQAQ token and DB < 100 must trigger autofill
    db.update_settings(
        {
            "provider_mode": "hybrid",
            "csqaq_token": "mock_csqaq",
            "steamdt_api_key": "",
            "catalog_target_items": "100",
            "sync_batch_size": "100",
            "csqaq_page_cursor": "1",
        }
    )
    assert scheduler.needs_autofill() is True

    # Build 3 pages (40 + 40 + 30 = 110 items) to verify allow_extend_pages reaches target 100 and auto-stops
    def make_page(start_id: int, count: int):
        rank_list = []
        id_list = []
        for offset in range(count):
            gid = start_id + offset
            mhn = f"AK-47 | Autofill {gid:03d}"
            rank_list.append(
                {
                    "id": gid,
                    "name": f"AK | 测试 {gid:03d}",
                    "steam_sell_price": 100.0,
                    "steam_sell_num": 30,
                    "steam_buy_num": 50,
                    "yyyp_sell_price": 62.0,
                    "yyyp_sell_num": 10,
                }
            )
            id_list.append({"csqaq_good_id": gid, "market_hash_name": mhn, "name_cn": mhn})
        return rank_list, id_list

    p1_r, p1_i = make_page(1, 40)
    p2_r, p2_i = make_page(41, 40)
    p3_r, p3_i = make_page(81, 30)
    ranks = {1: p1_r, 2: p2_r, 3: p3_r}
    ids = {1: p1_i, 2: p2_i, 3: p3_i}

    async def fake_rank_page(self, page_index: int, page_size: int = 500):
        return ranks.get(page_index, [])

    async def fake_id_page(self, page_index: int, page_size: int = 500):
        return ids.get(page_index, [])

    async def fake_good_detail(self, good_id: int):
        return None

    monkeypatch.setattr(CSQAQProvider, "fetch_rank_page_raw", fake_rank_page)
    monkeypatch.setattr(CSQAQProvider, "fetch_good_id_page", fake_id_page)
    monkeypatch.setattr(CSQAQProvider, "fetch_good_detail", fake_good_detail)
    monkeypatch.setattr(scheduler, "AUTOFILL_INTERVAL_SEC", 0.01)

    asyncio.run(scheduler._autofill_loop())

    assert db.count_items() == 110
    assert scheduler.needs_autofill() is False
    assert scheduler.get_sync_runtime_status()["is_autofilling"] is False
    assert db.get_setting("total_sync_pages") == "3"
    assert db.get_setting("csqaq_page_cursor") == "1"
