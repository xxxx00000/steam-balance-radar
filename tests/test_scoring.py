"""Unit tests for DAHC-V1 dual-anchor hard-currency scoring, liquidity DOI, anti-downtrend & regression traps."""

from __future__ import annotations

from app import db
from app.providers.csqaq import CSQAQProvider
from app.providers.steamdt import SteamDTProvider
from app.services.scoring import (
    build_smart_picks,
    calc_cv,
    linear_regression_stats,
    score_item,
)
from app.services.steam_fee import build_platform_links


def test_linear_regression_and_cv():
    assert linear_regression_stats([]) == (0.0, 0.0)
    assert linear_regression_stats([100.0]) == (0.0, 0.0)
    assert linear_regression_stats([100.0, 100.0, 100.0]) == (0.0, 0.0)
    assert calc_cv([100.0, 100.0, 100.0]) == 0.0

    up_series = [100.0 + i * 2.0 for i in range(15)]
    slope_up, r2_up = linear_regression_stats(up_series)
    assert slope_up > 0
    assert r2_up > 0.99

    down_series = [120.0 - i * 2.0 for i in range(15)]
    slope_dn, r2_dn = linear_regression_stats(down_series)
    assert slope_dn < 0
    assert r2_dn > 0.99


def _make_candles(prices: list[float], cash_ratio: float = 0.62) -> list[dict]:
    return [
        {
            "candle_date": f"2026-11-{i + 1:02d}",
            "steam_price": p,
            "steam_high": round(p * 1.015, 2),
            "steam_low": round(p * 0.985, 2),
            "uuyp_price": round(p * cash_ratio, 2),
            "eco_price": round(p * (cash_ratio + 0.01), 2),
            "buff_price": round(p * (cash_ratio + 0.02), 2),
            "volume": 200,
            "source": "steamdt_kline",
        }
        for i, p in enumerate(prices)
    ]


def test_risk_tags_and_dual_track_smart_picks():
    item = {
        "market_hash_name": "AK-47 | Slate (Field-Tested)",
        "name_cn": "AK-47 | 墨岩 (久经沙场)",
        "category": "步枪",
        "rarity": "受限",
        "uuyp_id": "1414",
        "buff_id": "769178",
        "c5_id": "22499",
    }

    volatile_down = [150.0, 120.0, 145.0, 110.0, 130.0, 95.0, 115.0, 80.0, 96.0, 72.0]
    snap_risky = {
        "steam_sell_price": 72.0,
        "steam_buy_price": 50.0,
        "steam_volume_24h": 0,
        "steam_sell_num": 15,
        "uuyp_sell_price": 45.0,
        "uuyp_sell_num": 10,
        "buff_sell_price": 48.0,
        "buff_sell_num": 10,
        "c5_sell_price": 44.5,
        "c5_sell_num": 10,
        "source": "steamdt",
    }
    scored_risky = score_item(item, snap_risky, _make_candles(volatile_down))
    assert "高波动风险" in scored_risky["risk_tags"]
    assert "持续阴跌" in scored_risky["risk_tags"]
    assert "低流动性" in scored_risky["risk_tags"]
    assert "买卖价差大" in scored_risky["risk_tags"]
    assert scored_risky["risk_level"] == "high"
    assert scored_risky["total_score"] <= 64.9
    assert scored_risky["dahc_eligible"] is False
    assert "goodInfo?id=1414" in scored_risky["links"]["uuyp"]
    assert "/goods/769178" in scored_risky["links"]["buff"]
    assert "/csgo/22499/1.html" in scored_risky["links"]["c5"]

    steady_prices = [100.0 + (i % 2) * 0.4 for i in range(18)] + [100.2, 100.1]
    snap_steady = {
        "steam_sell_price": 100.1,
        "steam_buy_price": 96.0,
        "steam_sell_num": 180,
        "steam_turnover_24h": 45,
        "steam_avg_7d": 99.8,
        "uuyp_sell_price": 63.0,
        "uuyp_sell_num": 160,
        "buff_sell_price": 64.0,
        "buff_sell_num": 220,
        "c5_sell_price": 64.5,
        "c5_sell_num": 120,
        "source": "steamdt",
    }
    steady_candles = [
        {**c, "uuyp_price": 63.0, "buff_price": 64.0}
        for c in _make_candles(steady_prices)
    ]
    scored_steady = score_item(item, snap_steady, steady_candles)
    assert "低波稳健" in scored_steady["positive_tags"]
    assert "高流通硬通货" in scored_steady["positive_tags"]
    assert scored_steady["dahc_history_ready"] is True
    assert scored_steady["dahc_eligible"] is True
    assert scored_steady["turnover_days_doi"] == 4.0
    assert scored_steady["is_daily_sales_estimated"] is False
    assert scored_steady["liquidity_tier"] == "S"
    assert scored_steady["ratio_safe_7d"] is not None
    assert scored_steady["ratio_exec"] is not None
    assert scored_steady["ratio_buy"] is not None
    assert scored_steady["recommended_list_price"] >= scored_steady["clearing_sell_price"]
    assert scored_steady["instant_sell_price"] == 96.0
    assert scored_steady["total_score"] >= 70.0

    # Safe track picks healthy item and excludes risky item
    smart = build_smart_picks([scored_risky, scored_steady], budget=300.0, goal="safe", max_ratio=0.80)
    assert smart["algorithm_version"] == "DAHC-V1"
    assert len(smart["picks"]) == 1
    assert smart["picks"][0]["market_hash_name"] == item["market_hash_name"]
    assert len(smart["discount_tier_counts"]) == 7
    assert [c["max_ratio"] for c in smart["discount_tier_counts"]] == [0.70, 0.75, 0.78, 0.80, 0.82, 0.85, 0.88]
    assert smart["market_thermometer"]["best_safe_ratio"] == scored_steady["ratio_safe_7d"]

    # Instant-bid track filters directly on ratio_buy
    inst_smart = build_smart_picks([scored_risky, scored_steady], budget=300.0, goal="instant", max_ratio=0.80)
    assert len(inst_smart["picks"]) == 1
    assert inst_smart["picks"][0]["ratio_buy"] <= 0.80

    # Tighter tier (0.70) moves healthy ~0.76 item into near_miss_picks, never leaks risky item
    strict_smart = build_smart_picks([scored_risky, scored_steady], budget=300.0, goal="safe", max_ratio=0.70)
    assert len(strict_smart["picks"]) == 0
    assert len(strict_smart["near_miss_picks"]) == 1
    assert strict_smart["near_miss_picks"][0]["market_hash_name"] == item["market_hash_name"]


def test_real_provider_schema_parsers_never_fabricate_volume():
    steamdt = SteamDTProvider("dummy")
    q1 = steamdt.parse_platform_list(
        hash_name="AWP | Atheris (Field-Tested)",
        name_cn="AWP | 树蝰 (久经沙场)",
        category="狙击枪",
        rarity="受限",
        platforms=[
            {"platform": "YOUPIN", "platformItemId": "414", "sellPrice": 23.88, "sellCount": 1038, "biddingPrice": 23.8, "biddingCount": 21},
            {"platform": "BUFF", "platformItemId": "769178", "sellPrice": 24.90, "sellCount": 1582, "biddingPrice": 24.0, "biddingCount": 188},
            {"platform": "C5", "platformItemId": "553482431", "sellPrice": 24.24, "sellCount": 723, "biddingPrice": 31.4, "biddingCount": 178},
            {"platform": "STEAM", "platformItemId": "", "sellPrice": 36.80, "sellCount": 890, "biddingPrice": 0.0, "biddingCount": 0},
        ],
    )
    assert q1.uuyp_id == "414"
    assert q1.steam_sell_price == 36.80
    # Never fabricate daily sales volume from listing/buy-order counts
    assert q1.steam_turnover_24h is None
    assert q1.steam_volume_24h == 0

    csqaq = CSQAQProvider("dummy")
    q2 = csqaq.parse_good_info(
        {
            "id": 135,
            "name": "AK-47 | 红线 (久经沙场)",
            "market_hash_name": "AK-47 | Redline (Field-Tested)",
            "img": "https://example.com/redline.png",
            "type_localized_name": "步枪",
            "rarity_localized_name": "保密",
            "yyyp_id": 1414,
            "buff_id": 33960,
            "yyyp_sell_price": 154.4,
            "yyyp_sell_num": 1000,
            "buff_sell_price": 155.0,
            "buff_sell_num": 1200,
            "steam_sell_price": 238.0,
            "steam_buy_price": 225.0,
            "steam_sell_num": 300,
            "steam_buy_num": 15000,
            "turnover_number": 0,
            "sell_price_rate_1": -0.5,
            "sell_price_rate_7": 1.8,
        }
    )
    assert q2 is not None
    assert q2.steam_turnover_24h is None
    assert q2.steam_volume_24h == 0

    q3 = csqaq.parse_good_info(
        {
            "id": 135,
            "name": "AK-47 | 红线 (久经沙场)",
            "market_hash_name": "AK-47 | Redline (Field-Tested)",
            "steam_sell_price": 238.0,
            "turnover_number": 82,
        }
    )
    assert q3 is not None
    assert q3.steam_turnover_24h == 82
    assert q3.steam_volume_24h == 82

    links = build_platform_links("AK-47 | Redline (Field-Tested)", "AK-47 | 红线", uuyp_id="1414", buff_id="33960", c5_id="22499")
    assert links["uuyp"] == "https://www.youpin898.com/goodInfo?id=1414"
    assert links["buff"] == "https://buff.163.com/goods/33960"
    assert links["c5"] == "https://www.c5game.com/csgo/22499/1.html"


def test_user_real_pitfall_items_all_blocked():
    """Verify the 4 real trap patterns that hurt the user are 100% blocked by DAHC-V1."""
    # 1. MP7 | Urban Hazard (FT) ¥1.67 cheap no-bid item
    mp7 = score_item(
        {"market_hash_name": "MP7 | Urban Hazard (Field-Tested)", "name_cn": "MP7 | 都市危机 (久经沙场)"},
        {
            "steam_sell_price": 2.88,
            "steam_buy_price": None,
            "steam_sell_num": 314,
            "uuyp_sell_price": 1.99,
            "uuyp_sell_num": 65,
            "buff_sell_price": 1.89,
            "buff_sell_num": 42,
            "c5_sell_price": 1.67,
            "c5_sell_num": 48,
            "source": "steamdt",
        },
        _make_candles([3.01, 3.01, 3.01, 2.88]),
    )
    assert mp7["risk_level"] == "high"
    assert "低价分币税损耗" in mp7["risk_tags"]
    assert "缺少Steam求购价" not in mp7["risk_tags"]

    # 2. CZ75-Auto | Polymer (FT) short Steam history but -9.87% 30d downtrend hint
    cz = score_item(
        {"market_hash_name": "CZ75-Auto | Polymer (Field-Tested)", "name_cn": "CZ75 | 聚合物 (久经沙场)"},
        {
            "steam_sell_price": 3.08,
            "steam_buy_price": None,
            "steam_sell_num": 584,
            "uuyp_sell_price": 2.26,
            "uuyp_sell_num": 126,
            "buff_sell_price": 2.01,
            "buff_sell_num": 79,
            "c5_sell_price": 2.16,
            "c5_sell_num": 112,
            "change_1d_hint": -8.22,
            "change_7d_hint": -8.64,
            "change_30d_hint": -9.87,
            "source": "steamdt",
        },
        [{"candle_date": "2026-12-19", "steam_price": 3.1}, {"candle_date": "2026-12-20", "steam_price": 3.08}],
    )
    assert cz["risk_level"] == "high"
    assert "持续阴跌" in cz["risk_tags"]
    assert "低价分币税损耗" in cz["risk_tags"]

    # 3. Community Sticker Capsule 1: zombie buy orders (11,247) + 30d downtrend (-10%)
    cap_candles = [
        {"candle_date": f"2026-11-{i + 1:02d}", "steam_price": round(19.5 - i * 0.14, 2), "uuyp_price": round(13.8 - i * 0.08, 2)}
        for i in range(20)
    ]
    cap = score_item(
        {"market_hash_name": "Community Sticker Capsule 1", "name_cn": "1 号社区印花胶囊"},
        {
            "steam_sell_price": 16.58,
            "steam_buy_price": None,
            "steam_buy_num": 11247,
            "steam_sell_num": 553,
            "uuyp_sell_price": 12.40,
            "uuyp_sell_num": 1458,
            "buff_sell_price": 12.50,
            "buff_sell_num": 156,
            "c5_sell_price": 12.19,
            "c5_sell_num": 134,
            "source": "steamdt",
        },
        cap_candles,
    )
    assert cap["risk_level"] == "high"
    assert "持续阴跌" in cap["risk_tags"]
    assert cap["daily_sales_effective"] < 150

    # 4. MAC-10 | Tatter (Well-Worn): bad wear + thin depth + cross-platform anomaly
    mac = score_item(
        {"market_hash_name": "MAC-10 | Tatter (Well-Worn)", "name_cn": "MAC-10 | 烧尽 (破损不堪)"},
        {
            "steam_sell_price": 39.59,
            "steam_buy_price": 34.01,
            "steam_sell_num": 12,
            "buff_sell_price": 22.99,
            "buff_sell_num": 12,
            "uuyp_sell_price": 58.78,
            "uuyp_sell_num": 8,
            "source": "csqaq",
        },
        _make_candles([39.59] * 20),
    )
    assert mac["risk_level"] == "high"
    assert "高磨损低流通" in mac["risk_tags"]
    assert "跨平台异常低价" in mac["risk_tags"]

    res = build_smart_picks([mp7, cz, cap, mac], budget=500.0, goal="safe", max_ratio=0.88, include_cheap_cases=True)
    assert res["picks"] == []
    assert res["near_miss_picks"] == []


def test_steam_spike_over_avg7_and_fn_trap_and_stale_bid_cleanup(tmp_path):
    # 1. Single-point Steam ask spike over 7d average transaction price
    spike_candles = _make_candles([30.0] * 18 + [31.0, 34.5], cash_ratio=0.68)
    sp = score_item(
        {"market_hash_name": "SG 553 | Cyrex (Field-Tested)", "name_cn": "SG 553 | 次时代 (久经沙场)"},
        {
            "steam_sell_price": 34.50,
            "steam_avg_7d": 31.15,
            "steam_buy_price": None,
            "steam_sell_num": 98,
            "uuyp_sell_price": 22.90,
            "uuyp_sell_num": 180,
            "buff_sell_price": 23.00,
            "buff_sell_num": 180,
            "source": "steamdt",
        },
        spike_candles,
    )
    assert "Steam短期虚高" in sp["risk_tags"]
    assert sp["clearing_sell_price"] <= 31.15
    assert sp["risk_level"] == "high"

    # 2. DB upsert clears cross-source stale Steam buy order when SteamDT updates without bid
    db_file = tmp_path / "stale_bid_test.db"
    db.init_db(db_file)
    db.upsert_items_and_snapshots(
        [{"market_hash_name": "AK-47 | Redline (Field-Tested)", "name_cn": "AK-47 | 红线", "category": "步枪", "rarity": "保密", "csqaq_good_id": 135, "uuyp_id": None, "buff_id": None, "c5_id": None, "image_url": None, "updated_at": "2026-12-20T00:00:00+00:00"}],
        [{"market_hash_name": "AK-47 | Redline (Field-Tested)", "steam_sell_price": 175.0, "steam_buy_price": 160.0, "steam_volume_24h": 0, "steam_buy_num": 100, "steam_sell_num": 500, "uuyp_sell_price": 155.0, "uuyp_buy_price": None, "uuyp_sell_num": 500, "eco_sell_price": None, "eco_sell_num": None, "buff_sell_price": 156.0, "buff_sell_num": 500, "c5_sell_price": None, "c5_sell_num": None, "change_1d_hint": 0.0, "change_7d_hint": 0.0, "change_30d_hint": 0.0, "source": "csqaq", "updated_at": "2026-12-20T00:00:00+00:00"}],
        db_path=db_file,
    )
    # 6 days later SteamDT updates sell price to 195.44 with steam_buy_price=None -> stale 160.0 MUST be cleared!
    db.upsert_items_and_snapshots(
        [],
        [{"market_hash_name": "AK-47 | Redline (Field-Tested)", "steam_sell_price": 195.44, "steam_buy_price": None, "steam_volume_24h": 0, "steam_buy_num": 0, "steam_sell_num": 1255, "uuyp_sell_price": 173.4, "uuyp_buy_price": None, "uuyp_sell_num": 1000, "eco_sell_price": None, "eco_sell_num": None, "buff_sell_price": 170.0, "buff_sell_num": 1000, "c5_sell_price": None, "c5_sell_num": None, "change_1d_hint": 0.0, "change_7d_hint": 0.0, "change_30d_hint": 0.0, "source": "steamdt", "updated_at": "2026-12-26T12:00:00+00:00"}],
        db_path=db_file,
    )
    row = db.fetch_item_detail("AK-47 | Redline (Field-Tested)", db_path=db_file)
    assert row is not None
    assert row["steam_sell_price"] == 195.44
    assert row["steam_buy_price"] is None


def test_continuity_gap_and_speculative_container_gates():
    # 1. Gappy 14-day Steam trade continuity forces D tier & blocks eligibility
    gappy_candles = _make_candles([50.0] * 18, cash_ratio=0.65)
    gappy_candles[-5]["steam_price"] = None
    gappy_candles[-10]["steam_price"] = None
    snap_base = {
        "steam_sell_price": 50.0,
        "steam_buy_price": 47.0,
        "steam_sell_num": 150,
        "uuyp_sell_price": 32.5,
        "uuyp_sell_num": 200,
        "buff_sell_price": 33.0,
        "buff_sell_num": 200,
        "source": "steamdt",
    }
    gappy = score_item(
        {"market_hash_name": "AK-47 | Slate (Field-Tested)", "name_cn": "AK-47 | 墨岩 (久经沙场)"},
        snap_base,
        gappy_candles,
    )
    assert gappy["liquidity_tier"] == "D"
    assert "低流动性" in gappy["risk_tags"]
    assert gappy["dahc_eligible"] is False

    # 2. Speculative sticker capsule & >¥80 rare case structurally blocked even on flat prices
    flat_sticker_candles = _make_candles([20.0] * 20, cash_ratio=0.65)
    sticker_cap = score_item(
        {"market_hash_name": "Community Sticker Capsule 1", "name_cn": "1 号社区印花胶囊"},
        {
            "steam_sell_price": 20.0,
            "steam_buy_price": 19.0,
            "steam_sell_num": 400,
            "uuyp_sell_price": 13.0,
            "uuyp_sell_num": 600,
            "buff_sell_price": 13.2,
            "buff_sell_num": 500,
            "source": "steamdt",
        },
        flat_sticker_candles,
    )
    assert "冷门杂项慢周转" in sticker_cap["risk_tags"]
    assert sticker_cap["risk_level"] == "high"
    assert sticker_cap["dahc_eligible"] is False

    flat_case_candles = _make_candles([420.0] * 20, cash_ratio=0.68)
    bravo = score_item(
        {"market_hash_name": "Operation Bravo Case", "name_cn": "“英勇大行动”武器箱"},
        {
            "steam_sell_price": 420.0,
            "steam_buy_price": 400.0,
            "steam_sell_num": 300,
            "uuyp_sell_price": 285.0,
            "uuyp_sell_num": 400,
            "buff_sell_price": 290.0,
            "buff_sell_num": 400,
            "source": "steamdt",
        },
        flat_case_candles,
    )
    assert "冷门杂项慢周转" in bravo["risk_tags"]
    assert bravo["risk_level"] == "high"
    assert bravo["dahc_eligible"] is False

    # 3. Collectible Pins Capsule Series 2 (¥38.62) remains eligible as a normal hard-currency container
    pins_candles = _make_candles([56.5] * 20, cash_ratio=0.68)
    pins = score_item(
        {"market_hash_name": "Collectible Pins Capsule Series 2", "name_cn": "系列 2 收藏胸章胶囊"},
        {
            "steam_sell_price": 56.5,
            "steam_buy_price": 53.5,
            "steam_sell_num": 150,
            "steam_turnover_24h": 45,
            "steam_avg_7d": 56.8,
            "uuyp_sell_price": 39.89,
            "uuyp_sell_num": 200,
            "buff_sell_price": 40.5,
            "buff_sell_num": 150,
            "c5_sell_price": 38.62,
            "c5_sell_num": 100,
            "source": "steamdt",
        },
        pins_candles,
    )
    assert "冷门杂项慢周转" not in pins["risk_tags"]
    assert pins["dahc_eligible"] is True


def test_mixed_source_c5_csqaq_continuity_and_mild_uptrend():
    # 1. SteamDT C5 quote 24h older than CSQAQ sync is NOT discarded (<=36h window & c5_sell_num kept)
    pins_mixed = score_item(
        {"market_hash_name": "Collectible Pins Capsule Series 2", "name_cn": "系列 2 收藏胸章胶囊"},
        {
            "steam_sell_price": 56.33,
            "steam_buy_price": 47.4,
            "steam_buy_updated_at": "2026-12-28T14:24:37+00:00",
            "steam_price_updated_at": "2026-12-27T14:00:50+00:00",
            "steam_avg_7d": 56.89,
            "steam_sell_num": 59,
            "uuyp_sell_price": 40.0,
            "uuyp_sell_num": 19,
            "uuyp_updated_at": "2026-12-28T14:24:37+00:00",
            "buff_sell_price": 44.0,
            "buff_sell_num": 29,
            "buff_updated_at": "2026-12-28T14:24:37+00:00",
            "c5_sell_price": 39.0,
            "c5_sell_num": 296,
            "c5_updated_at": "2026-12-27T14:00:50+00:00",
            "source": "csqaq",
            "snapshot_updated_at": "2026-12-28T14:24:37+00:00",
        },
        _make_candles([56.5] * 20, cash_ratio=0.68),
    )
    assert pins_mixed["c5_stale"] is False
    assert pins_mixed["best_platform"] == "c5"
    assert pins_mixed["tp_depth"] == 344
    assert pins_mixed["steam_buy_price"] == 47.4
    assert pins_mixed["liquidity_tier"] in ("S", "A", "B")
    assert pins_mixed["dahc_eligible"] is True
    assert pins_mixed["ratio_exec"] <= 0.82
    assert pins_mixed["ratio_safe_7d"] <= 0.85
    assert pins_mixed["ratio_buy"] >= 0.90

    # 2. Legacy CSQAQ 10/14 sparse candles on a deep-supply item is NOT falsely demoted to Tier D
    csqaq_sparse = [
        {
            "candle_date": f"2026-11-{i + 1:02d}",
            "steam_price": None if i in (8, 12, 15, 18) else 200.0,
            "uuyp_price": 135.0,
            "source": "csqaq",
        }
        for i in range(20)
    ]
    deep_snap = {
        "steam_sell_price": 200.0,
        "steam_buy_price": 190.0,
        "steam_sell_num": 198,
        "uuyp_sell_price": 135.0,
        "uuyp_sell_num": 300,
        "buff_sell_price": 136.0,
        "buff_sell_num": 400,
        "source": "csqaq",
    }
    asiimov = score_item(
        {"market_hash_name": "AWP | Asiimov (Field-Tested)", "name_cn": "AWP | 二西莫夫 (久经沙场)"},
        deep_snap,
        csqaq_sparse,
    )
    assert asiimov["liquidity_tier"] != "D"
    assert "低流动性" not in asiimov["risk_tags"]

    # Contrast: SteamDT 11/14 gap IS still demoted to Tier D
    sdt_gappy = [
        {
            "candle_date": f"2026-11-{i + 1:02d}",
            "steam_price": None if i in (8, 12, 15) else 200.0,
            "steam_low": None if i in (8, 12, 15) else 198.0,
            "uuyp_price": 135.0,
            "source": "steamdt_kline",
        }
        for i in range(20)
    ]
    sdt_gap_res = score_item(
        {"market_hash_name": "AWP | Asiimov (Field-Tested)", "name_cn": "AWP | 二西莫夫 (久经沙场)"},
        {**deep_snap, "source": "steamdt"},
        sdt_gappy,
    )
    assert sdt_gap_res["liquidity_tier"] == "D"
    assert "低流动性" in sdt_gap_res["risk_tags"]

    # 3. Smooth mild uptrend within 4% of steam_avg_7d is NOT falsely banned by 高位偏贵 / Steam短期虚高
    mild_up = [180.0 + i * 0.6 for i in range(20)]  # ends at 191.4 (+2.3% 7d, low CV, pct30 ~100%)
    mild_res = score_item(
        {"market_hash_name": "AK-47 | Redline (Field-Tested)", "name_cn": "AK-47 | 红线 (久经沙场)"},
        {
            "steam_sell_price": 191.4,
            "steam_avg_7d": 188.0,
            "steam_buy_price": 183.0,
            "steam_sell_num": 150,
            "uuyp_sell_price": 130.0,
            "uuyp_sell_num": 300,
            "buff_sell_price": 131.0,
            "buff_sell_num": 300,
            "source": "steamdt",
        },
        _make_candles(mild_up, cash_ratio=0.68),
    )
    assert "高位偏贵" not in mild_res["risk_tags"]
    assert "Steam短期虚高" not in mild_res["risk_tags"]
    assert "高波动风险" not in mild_res["risk_tags"]


