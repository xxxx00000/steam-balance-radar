"""End-to-end FastAPI integration tests using an isolated temporary SQLite database."""

from __future__ import annotations

from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test_radar.db"
    monkeypatch.setenv("RADAR_DB_PATH", str(db_file))
    with TestClient(app) as tc:
        yield tc


def test_health_and_dashboard_and_market(client: TestClient):
    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert "Steam 倒余额助手" in root_resp.text

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["items_count"] >= 40

    smart = client.get("/api/market/smart-picks?budget=500&goal=safe&platform=best&max_ratio=0.75")
    assert smart.status_code == 200
    s_json = smart.json()
    assert len(s_json["picks"]) > 0
    assert all(p["ratio_sell"] <= 0.75 for p in s_json["picks"])
    assert s_json["budget_plan"]["total_cost"] <= 500.0
    assert s_json["picks"][0]["plain_advice"]

    recs = client.get("/api/market/recommendations?strategy=balanced&hide_high_risk=true")
    assert recs.status_code == 200
    data = recs.json()
    assert len(data["items"]) > 0
    for it in data["items"]:
        assert it["risk_level"] != "high"
        assert 0.0 <= it["total_score"] <= 100.0

    first_name = data["items"][0]["market_hash_name"]
    detail = client.get(f"/api/market/items/{quote(first_name, safe='')}?enrich=false")
    assert detail.status_code == 200
    d_json = detail.json()
    assert d_json["item"]["market_hash_name"] == first_name
    assert len(d_json["candles"]) == 30
    assert "steam" in d_json["item"]["links"]


def test_alerts_crud_and_evaluation(client: TestClient):
    recs = client.get("/api/market/recommendations").json()
    target = recs["items"][0]

    create_resp = client.post(
        "/api/alerts/rules",
        json={
            "market_hash_name": target["market_hash_name"],
            "rule_type": "ratio_below",
            "platform": "best",
            "threshold": 0.99,
            "note": "integration test rule",
        },
    )
    assert create_resp.status_code == 200
    rule_id = create_resp.json()["rule"]["id"]

    eval_resp = client.post("/api/alerts/evaluate")
    assert eval_resp.status_code == 200
    assert eval_resp.json()["triggered_count"] >= 1

    events_resp = client.get("/api/alerts/events")
    assert events_resp.status_code == 200
    assert events_resp.json()["unread_count"] >= 1

    read_resp = client.post("/api/alerts/events/read-all")
    assert read_resp.status_code == 200
    assert read_resp.json()["unread_count"] == 0

    patch_resp = client.patch(f"/api/alerts/rules/{rule_id}", json={"enabled": False})
    assert patch_resp.status_code == 200
    assert patch_resp.json()["rule"]["enabled"] == 0

    del_resp = client.delete(f"/api/alerts/rules/{rule_id}")
    assert del_resp.status_code == 200


def test_holdings_lifecycle_and_sell(client: TestClient):
    create_resp = client.post(
        "/api/holdings",
        json={
            "market_hash_name": "AK-47 | Redline (Field-Tested)",
            "buy_platform": "uuyp",
            "buy_price": 72.0,
            "quantity": 2,
            "trade_lock_days": 7,
            "note": "test batch",
        },
    )
    assert create_resp.status_code == 200
    holding = create_resp.json()["holding"]
    h_id = holding["id"]
    assert holding["total_cost"] == 144.0
    assert holding["is_unlocked"] is False
    assert 0.0 < holding["remaining_hours"] <= 168.0

    sell_resp = client.post(
        f"/api/holdings/{h_id}/sell",
        json={"sold_steam_price": 115.0},
    )
    assert sell_resp.status_code == 200
    sold = sell_resp.json()["holding"]
    assert sold["status"] == "sold"
    assert sold["sold_net_proceeds"] == 200.0
    assert sold["realized_ratio"] == 0.72

    list_resp = client.get("/api/holdings").json()
    assert list_resp["summary"]["sold_avg_ratio"] == 0.72

    del_resp = client.delete(f"/api/holdings/{h_id}")
    assert del_resp.status_code == 200


def test_settings_masking_and_sync(client: TestClient):
    put_resp = client.put(
        "/api/settings",
        json={
            "provider_mode": "demo",
            "csqaq_token": "secret_token_123456",
            "poll_interval_minutes": 10,
        },
    )
    assert put_resp.status_code == 200
    st = put_resp.json()["settings"]
    assert "secret_token_123456" not in st["csqaq_token_masked"]
    assert st["has_csqaq_token"] is True
    assert st["poll_interval_minutes"] == 10

    test_resp = client.post("/api/settings/test-provider", json={"provider": "demo"})
    assert test_resp.status_code == 200
    assert test_resp.json()["ok"] is True

    sync_resp = client.post("/api/settings/sync")
    assert sync_resp.status_code == 200
    assert sync_resp.json()["ok"] is True
    assert sync_resp.json()["synced_count"] >= 40
