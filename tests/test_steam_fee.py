"""Unit tests for Steam exact integer-cent fee and hanging-knife ratio math."""

from __future__ import annotations

from app.services.steam_fee import (
    build_platform_links,
    calc_buyer_price_cents,
    calc_knife_ratio,
    calc_steam_net_proceeds,
)


def test_steam_fee_boundaries():
    # Minimum possible prices
    assert calc_steam_net_proceeds(0.0)["net_proceeds"] == 0.0
    assert calc_steam_net_proceeds(0.01)["net_proceeds"] == 0.0
    assert calc_steam_net_proceeds(0.02)["net_proceeds"] == 0.0

    # At 0.03 RMB buyer price -> 0.01 net + 0.01 Steam fee + 0.01 game fee
    p03 = calc_steam_net_proceeds(0.03)
    assert p03["net_proceeds"] == 0.01
    assert p03["steam_fee"] == 0.01
    assert p03["game_fee"] == 0.01

    # At 115.00 RMB buyer price -> 100.00 net + 5.00 + 10.00
    p115 = calc_steam_net_proceeds(115.00)
    assert p115["net_proceeds"] == 100.00

    # Intermediate checks
    for price in (1.00, 10.00, 100.00):
        res = calc_steam_net_proceeds(price)
        assert 0.0 < res["net_proceeds"] < price
        assert round(res["net_proceeds"] + res["steam_fee"] + res["game_fee"], 2) == round(price, 2)


def test_steam_fee_monotonicity():
    prev_net = 0.0
    for cents in range(3, 500):
        price = cents / 100.0
        net = calc_steam_net_proceeds(price)["net_proceeds"]
        assert net >= prev_net
        # Verify forward calculation does not exceed buyer cents
        net_cents = int(round(net * 100))
        buyer_cents, _, _ = calc_buyer_price_cents(net_cents)
        assert buyer_cents <= cents
        prev_net = net


def test_calc_knife_ratio_and_links():
    ratio = calc_knife_ratio(72.0, 115.0)
    assert ratio == 0.72
    assert calc_knife_ratio(0.0, 100.0) is None
    assert calc_knife_ratio(50.0, 0.0) is None
    assert calc_knife_ratio(None, 100.0) is None

    links = build_platform_links("AK-47 | Redline (Field-Tested)", "AK-47 | 红线 (久经沙场)")
    assert "steamcommunity.com/market/listings/730/AK-47" in links["steam"]
    assert "youpin898.com" in links["uuyp"]
    assert "ecosteam.cn" in links["eco"]
    assert "buff.163.com" in links["buff"]
