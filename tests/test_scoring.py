"""Unit tests for CV, linear regression, risk flags, scoring strategies, and smart picks."""

from __future__ import annotations

from app.providers.csqaq import CSQAQProvider
from app.providers.steamdt import SteamDTProvider
from app.services.scoring import build_smart_picks, calc_cv, linear_regression_stats, score_item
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


def _make_candles(prices: list[float]) -> list[dict]:
    return [
        {
            "candle_date": f"2026-11-{i + 1:02d}",
            "steam_price": p,
            "uuyp_price": round(p * 0.62, 2),
            "eco_price": round(p * 0.63, 2),
            "buff_price": round(p * 0.64, 2),
            "volume": 200,
        }
        for i, p in enumerate(prices)
    ]


def test_risk_tags_and_strategy_ordering():
    item = {
        "market_hash_name": "Test | Skin (Field-Tested)",
        "name_cn": "测试饰品",
        "category": "步枪",
        "rarity": "保密",
        "uuyp_id": "1414",
        "buff_id": "769178",
        "c5_id": "22499",
    }

    volatile_down = [150.0, 120.0, 145.0, 110.0, 130.0, 95.0, 115.0, 80.0, 96.0, 72.0]
    snap_risky = {
        "steam_sell_price": 72.0,
        "steam_buy_price": 50.0,
        "steam_volume_24h": 15,
        "uuyp_sell_price": 45.0,
        "eco_sell_price": 46.0,
        "buff_sell_price": 48.0,
        "c5_sell_price": 44.5,
        "source": "test",
    }
    scored_risky = score_item(item, snap_risky, _make_candles(volatile_down), strategy="balanced")
    assert "高波动风险" in scored_risky["risk_tags"]
    assert "持续阴跌" in scored_risky["risk_tags"]
    assert "低流动性" in scored_risky["risk_tags"]
    assert "买卖价差大" in scored_risky["risk_tags"]
    assert scored_risky["risk_level"] == "high"
    assert scored_risky["best_platform"] == "c5"
    assert "goodInfo?id=1414" in scored_risky["links"]["uuyp"]
    assert "/goods/769178" in scored_risky["links"]["buff"]
    assert "/csgo/22499/1.html" in scored_risky["links"]["c5"]

    steady_prices = [100.0 + (i % 2) * 0.5 for i in range(18)] + [100.3, 100.2]
    snap_steady = {
        "steam_sell_price": 100.2,
        "steam_buy_price": 96.0,
        "steam_volume_24h": 500,
        "uuyp_sell_price": 63.0,
        "eco_sell_price": 64.0,
        "buff_sell_price": 65.0,
        "source": "test",
    }
    scored_bal = score_item(item, snap_steady, _make_candles(steady_prices), strategy="balanced")
    scored_disc = score_item(item, snap_steady, _make_candles(steady_prices), strategy="max_discount")
    scored_liq = score_item(item, snap_steady, _make_candles(steady_prices), strategy="fast_liquid")

    assert "低波稳健" in scored_bal["positive_tags"]
    assert "高流动性" in scored_bal["positive_tags"]
    assert scored_bal["total_score"] != scored_disc["total_score"]
    assert scored_liq["total_score"] != scored_disc["total_score"]

    # Smart picks basket allocation test: strict <= 0.75 + excludes high-risk traps under goal='safe'
    smart = build_smart_picks([scored_risky, scored_bal], budget=200.0, goal="safe", max_ratio=0.75, min_unit_price=1.0)
    assert len(smart["picks"]) == 1
    assert smart["picks"][0]["risk_level"] == "low"
    assert all(p["ratio_sell"] <= 0.75 for p in smart["picks"])
    assert smart["budget_plan"]["total_cost"] <= 200.0

    # When max_ratio is tighter (0.70), 0.72 item must NOT leak into picks and lands in near_miss_picks
    strict_smart = build_smart_picks([scored_bal], budget=200.0, goal="safe", max_ratio=0.70, min_unit_price=1.0)
    assert len(strict_smart["picks"]) == 0
    assert len(strict_smart["near_miss_picks"]) == 1


def test_real_provider_schema_parsers():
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
            {"platform": "STEAM", "platformItemId": "", "sellPrice": 36.80, "sellCount": 890, "biddingPrice": 33.10, "biddingCount": 312},
        ],
    )
    assert q1.uuyp_id == "414"
    assert q1.uuyp_sell_price == 23.88
    assert q1.buff_id == "769178"
    assert q1.c5_id == "553482431"
    assert q1.c5_sell_price == 24.24
    assert q1.steam_sell_price == 36.80
    assert q1.steam_volume_24h >= 312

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
            "steam_buy_num": 150,
            "sell_price_rate_1": -0.5,
            "sell_price_rate_7": 1.8,
        }
    )
    assert q2 is not None
    assert q2.csqaq_good_id == 135
    assert q2.image_url == "https://example.com/redline.png"
    assert q2.uuyp_id == "1414"
    assert q2.change_7d_hint == 1.8

    links = build_platform_links("AK-47 | Redline (Field-Tested)", "AK-47 | 红线", uuyp_id="1414", buff_id="33960", c5_id="22499")
    assert links["uuyp"] == "https://www.youpin898.com/goodInfo?id=1414"
    assert links["buff"] == "https://buff.163.com/goods/33960"
    assert links["c5"] == "https://www.c5game.com/csgo/22499/1.html"
