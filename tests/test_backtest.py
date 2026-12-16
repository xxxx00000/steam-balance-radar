"""Tests for 7-day test cases, historical rolling backtest, and mocked auto-start settings."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.services import autostart
from app.services.backtest import evaluate_case_outcome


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
