"""Tests for 7-day test cases, historical rolling backtest, and mocked auto-start settings."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import asyncio

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.providers.base import HistoryPoint
from app.providers.csqaq import CSQAQProvider
from app.services import autostart, backtest as backtest_svc, scheduler
from app.services.backtest import evaluate_case_outcome
from app.services.scoring import score_item


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test_backtest.db"
    monkeypatch.setenv("RADAR_DB_PATH", str(db_file))
    with TestClient(app) as tc:
        yield tc


def test_evaluate_case_outcome_rules():
    # Pass: actual ratio 0.72 <= 0.75, drift 0.0 <= 0.03, and sell price matches target (0% error)
    ok = evaluate_case_outcome(
        buy_price=72.0,
        predicted_ratio=0.72,
        actual_steam_price=115.0,
        target_steam_price=115.0,
    )
    assert ok["actual_steam_net"] == 100.0
    assert ok["actual_ratio"] == 0.72
    assert ok["ratio_drift"] == 0.0
    assert ok["sell_price_error_pct"] == 0.0
    assert ok["is_low_slippage"] is True
    assert ok["is_success"] is True

    # Fail on high ratio (> 0.75)
    bad_ratio = evaluate_case_outcome(
        buy_price=78.0,
        predicted_ratio=0.77,
        actual_steam_price=115.0,
        target_steam_price=115.0,
    )
    assert bad_ratio["actual_ratio"] == 0.78
    assert bad_ratio["is_success"] is False

    # Fail on excessive upward drift (> +0.03) or >5% sell price drop even if ratio <= 0.75
    bad_drift = evaluate_case_outcome(
        buy_price=74.0,
        predicted_ratio=0.69,
        actual_steam_price=115.0,
        target_steam_price=125.0,
    )
    assert bad_drift["actual_ratio"] == 0.74
    assert bad_drift["ratio_drift"] == 0.05
    assert bad_drift["sell_price_error_pct"] == -8.0
    assert bad_drift["is_low_slippage"] is False
    assert bad_drift["is_success"] is False


def test_backtest_cases_lifecycle_and_due_settlement(client: TestClient):
    cap_resp = client.post(
        "/api/backtest/cases/capture-top",
        json={"top_n": 3, "budget": 500.0, "goal": "safe", "platform": "best"},
    )
    assert cap_resp.status_code == 200
    assert cap_resp.json()["captured_count"] == 3

    list_resp = client.get("/api/backtest/cases")
    assert list_resp.status_code == 200
    cases = list_resp.json()["cases"]
    assert len(cases) == 3
    assert cases[0]["preview_ratio"] is not None
    assert list_resp.json()["summary"]["pending_count"] == 3

    # Manual settle first case with explicit Steam price
    c1_id = cases[0]["id"]
    c1_buy = cases[0]["buy_price"]
    target_steam_for_good_ratio = round(c1_buy / 0.72 * 1.15, 2)
    s1 = client.post(
        f"/api/backtest/cases/{c1_id}/settle",
        json={"actual_steam_price": target_steam_for_good_ratio, "verify_live_steam": False},
    )
    assert s1.status_code == 200
    assert s1.json()["case"]["status"] == "settled"
    assert s1.json()["case"]["is_success"] == 1

    # Backdate second case settle_at to past and verify settle-due resolves it automatically
    c2_id = cases[1]["id"]
    past_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    db.update_test_case(c2_id, {"settle_at": past_iso})

    due_resp = client.post("/api/backtest/cases/settle-due")
    assert due_resp.status_code == 200
    assert due_resp.json()["settled_count"] >= 1

    after = client.get("/api/backtest/cases").json()
    assert after["summary"]["settled_count"] == 2
    assert after["summary"]["success_rate_pct"] is not None

    del_resp = client.delete(f"/api/backtest/cases/{cases[2]['id']}")
    assert del_resp.status_code == 200


def test_historical_rolling_backtest(client: TestClient):
    resp = client.post(
        "/api/backtest/historical",
        json={"hold_days": 7, "goal": "safe"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["max_success_ratio"] == 0.75
    assert data["items_tested"] >= 40
    assert data["baseline_cohort"]["count"] > 200
    assert data["recommended_cohort"]["count"] > 0
    assert data["recommended_cohort"]["success_rate_pct"] is not None
    assert data["recommended_cohort"]["mae_sell_price_pct"] is not None
    assert data["recommended_cohort"]["max_adverse_drift"] is not None
    assert data["recommended_cohort"]["low_slippage_rate_pct"] is not None
    assert len(data["samples"]) > 0
    assert "算法推荐组" in data["feasibility_verdict"]
    assert "failure_breakdown" in data
    val = data["validation"]
    assert "in_sample" in val and "out_of_sample" in val
    assert "group_a" in val and "group_b" in val
    assert val["overfit_status"] in ("low", "medium", "high")
    assert val["in_sample"]["count"] > 0 and val["out_of_sample"]["count"] > 0


def test_clear_demo_market_data_purges_demo_candles_and_inverted_spread(tmp_path):
    db_file = tmp_path / "cleanup_demo.db"
    db.init_db(db_file)

    now = db.utc_now_iso()
    db.upsert_items_and_snapshots(
        [
            {
                "market_hash_name": "Live Item",
                "name_cn": "真实饰品",
                "category": "步枪",
                "rarity": "保密",
                "csqaq_good_id": 100,
                "uuyp_id": None,
                "buff_id": None,
                "c5_id": None,
                "image_url": None,
                "updated_at": now,
            }
        ],
        [
            {
                "market_hash_name": "Live Item",
                "steam_sell_price": 30.0,
                "steam_buy_price": 60.0,  # inverted stale demo buy price > sell price
                "steam_volume_24h": 100,
                "steam_buy_num": 50,
                "uuyp_sell_price": 20.0,
                "uuyp_buy_price": None,
                "uuyp_sell_num": 10,
                "eco_sell_price": 19.0,
                "eco_sell_num": 5,
                "buff_sell_price": 21.0,
                "buff_sell_num": 10,
                "c5_sell_price": None,
                "c5_sell_num": None,
                "change_1d_hint": 0.0,
                "change_7d_hint": 0.0,
                "change_30d_hint": 0.0,
                "source": "steamdt",
                "updated_at": now,
            }
        ],
        db_path=db_file,
    )
    db.upsert_candles(
        [
            {
                "market_hash_name": "Live Item",
                "candle_date": "2026-11-20",
                "steam_price": 60.0,
                "uuyp_price": 38.0,
                "eco_price": None,
                "buff_price": 39.0,
                "volume": 100,
                "source": "demo",
            },
            {
                "market_hash_name": "Live Item",
                "candle_date": "2026-12-16",
                "steam_price": 30.0,
                "uuyp_price": 20.0,
                "eco_price": None,
                "buff_price": None,
                "volume": 100,
                "source": "csqaq",
            },
        ],
        db_path=db_file,
    )

    db.clear_demo_market_data(db_path=db_file)
    detail = db.fetch_item_detail("Live Item", db_path=db_file)
    assert detail is not None
    assert detail["eco_sell_price"] is None
    assert detail["steam_buy_price"] is None
    candles = db.fetch_item_candles("Live Item", days=60, db_path=db_file)
    assert len(candles) == 1
    assert candles[0]["candle_date"] == "2026-12-16"


def test_spike_and_short_window_high_risk_detection():
    item = {"market_hash_name": "Spike | Test (Minimal Wear)", "name_cn": "短线暴涨测试", "category": "步枪"}
    snap = {
        "steam_sell_price": 120.0,
        "steam_buy_price": 112.0,
        "steam_volume_24h": 200,
        "uuyp_sell_price": 75.0,
        "source": "csqaq",
    }
    # Only 4 candles with a huge 1-day jump (+20%) should still flag high risk (not bypassed by short history)
    candles = [
        {"candle_date": "2026-12-01", "steam_price": 100.0},
        {"candle_date": "2026-12-02", "steam_price": 100.5},
        {"candle_date": "2026-12-03", "steam_price": 100.0},
        {"candle_date": "2026-12-04", "steam_price": 120.0},
    ]
    scored = score_item(item, snap, candles, strategy="balanced")
    assert "单日异动风险" in scored["risk_tags"]
    assert scored["risk_level"] == "high"

    souvenir_item = {"market_hash_name": "Souvenir Dual Berettas | Briar (Field-Tested)", "name_cn": "纪念品 双持贝瑞塔 | 蔷薇", "category": "手枪"}
    steady = [{"candle_date": f"2026-12-{d:02d}", "steam_price": 18.0} for d in range(1, 10)]
    souv_scored = score_item(souvenir_item, {**snap, "steam_sell_price": 18.0, "steam_buy_price": 16.5, "uuyp_sell_price": 10.0}, steady, strategy="balanced")
    assert "纪念品冷门风险" in souv_scored["risk_tags"]
    assert souv_scored["risk_level"] == "high"


def test_autostart_and_tray_settings_mocked(client: TestClient, monkeypatch):
    reg_state = {"enabled": False}

    def fake_is_enabled() -> bool:
        return reg_state["enabled"]

    def fake_set(enabled: bool) -> dict:
        reg_state["enabled"] = bool(enabled)
        return {"ok": True, "enabled": reg_state["enabled"], "command": "mocked"}

    monkeypatch.setattr(autostart, "is_autostart_enabled", fake_is_enabled)
    monkeypatch.setattr(autostart, "set_autostart", fake_set)

    put_resp = client.put(
        "/api/settings",
        json={"auto_start": True, "minimize_to_tray": False},
    )
    assert put_resp.status_code == 200
    st = put_resp.json()["settings"]
    assert st["auto_start"] is True
    assert st["minimize_to_tray"] is False
    assert reg_state["enabled"] is True

    put_off = client.put("/api/settings", json={"auto_start": False})
    assert put_off.status_code == 200
    assert put_off.json()["settings"]["auto_start"] is False
    assert reg_state["enabled"] is False


def test_cohort_filter_score_bands_and_loss_metrics(client: TestClient):
    rec_resp = client.post(
        "/api/backtest/historical",
        json={"hold_days": 7, "goal": "safe", "cohort_filter": "recommended", "sample_limit": 50},
    )
    assert rec_resp.status_code == 200
    rec_data = rec_resp.json()
    assert rec_data["cohort_filter"] == "recommended"
    assert all(s["is_recommended"] is True for s in rec_data["samples"])
    assert len(rec_data["score_bands"]) == 5
    assert "loss_over_080_rate_pct" in rec_data["recommended_cohort"]
    assert "principal_loss_rate_pct" in rec_data["recommended_cohort"]
    assert "high_score_cohort" in rec_data and "non_recommended_cohort" in rec_data
    assert "deep_items_count" in rec_data["history_progress"]

    non_resp = client.post(
        "/api/backtest/historical",
        json={"hold_days": 7, "goal": "safe", "cohort_filter": "non_recommended", "sample_limit": 50},
    )
    assert non_resp.status_code == 200
    non_data = non_resp.json()
    assert non_data["cohort_filter"] == "non_recommended"
    assert all(s["is_recommended"] is False for s in non_data["samples"])

    high_resp = client.post(
        "/api/backtest/historical",
        json={"hold_days": 7, "goal": "safe", "cohort_filter": "high_score", "sample_limit": 50},
    )
    assert high_resp.status_code == 200
    high_data = high_resp.json()
    assert all(s["is_recommended"] is True and s["total_score"] >= 75.0 for s in high_data["samples"])


def test_background_slow_history_enrichment_and_settings(tmp_path, monkeypatch):
    db_file = tmp_path / "bg_hist.db"
    monkeypatch.setenv("RADAR_DB_PATH", str(db_file))
    with TestClient(app) as tc:
        # Demo mode skips slow history enrich
        assert scheduler.needs_history_enrich() is False

        put_resp = tc.put(
            "/api/settings",
            json={"history_auto_enrich": False, "history_target_items": 500},
        )
        assert put_resp.status_code == 200
        st = put_resp.json()["settings"]
        assert st["history_auto_enrich"] is False
        assert st["history_target_items"] == 500
        assert "history_deep_items" in st

    # Switch to hybrid with CSQAQ token and market cache already filled (target=100 vs seeded items >= 40; set target=40)
    db.update_settings(
        {
            "provider_mode": "hybrid",
            "csqaq_token": "mock_csqaq",
            "catalog_target_items": "40",
            "history_auto_enrich": "true",
            "history_target_items": "300",
        }
    )
    monkeypatch.setattr(scheduler, "needs_autofill", lambda: False)
    assert scheduler.needs_history_enrich() is True

    called = {"limit": None}

    async def fake_enrich(limit: int = 20):
        called["limit"] = limit
        return {"ok": True, "enriched_count": limit}

    monkeypatch.setattr(backtest_svc, "enrich_history_for_backtest", fake_enrich)
    res = asyncio.run(scheduler.run_history_enrich_step(batch_size=3))
    assert res["ok"] is True
    assert called["limit"] == 3
    assert scheduler.get_sync_runtime_status()["is_history_enriching"] is False


def test_enrich_history_never_loops_on_sparse_item(tmp_path, monkeypatch):
    db_file = tmp_path / "no_loop.db"
    monkeypatch.setenv("RADAR_DB_PATH", str(db_file))
    db.init_db()
    db.update_settings({"provider_mode": "hybrid", "csqaq_token": "mock_csqaq"})

    now = db.utc_now_iso()
    items = []
    snaps = []
    for idx in range(6):
        mhn = f"AK-47 | SparseTest {idx:02d}"
        items.append(
            {
                "market_hash_name": mhn,
                "name_cn": f"AK | 稀疏测试 {idx:02d}",
                "category": "步枪",
                "rarity": "保密",
                "csqaq_good_id": 5000 + idx,
                "uuyp_id": None,
                "buff_id": None,
                "c5_id": None,
                "image_url": None,
                "updated_at": now,
            }
        )
        snaps.append(
            {
                "market_hash_name": mhn,
                "steam_sell_price": 100.0,
                "steam_buy_price": 90.0,
                "steam_volume_24h": 200 - idx * 10,
                "steam_buy_num": 50,
                "uuyp_sell_price": 62.0,
                "uuyp_buy_price": None,
                "uuyp_sell_num": 40,
                "eco_sell_price": None,
                "eco_sell_num": None,
                "buff_sell_price": 64.0,
                "buff_sell_num": 40,
                "c5_sell_price": None,
                "c5_sell_num": None,
                "change_1d_hint": 0.0,
                "change_7d_hint": 0.0,
                "change_30d_hint": 0.0,
                "source": "csqaq",
                "updated_at": now,
            }
        )
    db.upsert_items_and_snapshots(items, snaps)

    # Mock CSQAQ returning only 20 sparse Steam days (< 30) per item; previously this looped infinitely
    async def fake_history_multi(self, good_id: int, days: int = 90):
        return [
            HistoryPoint(candle_date=f"2026-11-{d + 1:02d}", steam_price=100.0, uuyp_price=62.0, volume=80)
            for d in range(20)
        ]

    monkeypatch.setattr(CSQAQProvider, "fetch_history_multi", fake_history_multi)

    r1 = asyncio.run(backtest_svc.enrich_history_for_backtest(limit=3))
    r2 = asyncio.run(backtest_svc.enrich_history_for_backtest(limit=3))
    assert r1["enriched_count"] == 3
    assert r2["enriched_count"] == 3
    assert set(r1["enriched_items"]).isdisjoint(set(r2["enriched_items"]))
