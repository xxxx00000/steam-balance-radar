"""Exact Steam Community Market integer-cent fee and arbitrage ratio calculations."""

from __future__ import annotations

from functools import lru_cache
from urllib.parse import quote


def calc_buyer_price_cents(seller_net_cents: int) -> tuple[int, int, int]:
    """Compute (buyer_cents, steam_fee_cents, game_fee_cents) from seller net cents.

    Steam takes a 5% platform fee and a 10% CS2 publisher fee, each floored to
    integer cents with a minimum of 1 cent whenever seller_net_cents > 0.
    """
    if seller_net_cents <= 0:
        return 0, 0, 0
    steam_fee = max(1, seller_net_cents // 20)
    game_fee = max(1, seller_net_cents // 10)
    return seller_net_cents + steam_fee + game_fee, steam_fee, game_fee


@lru_cache(maxsize=65536)
def _invert_buyer_cents(buyer_cents: int) -> tuple[int, int, int, int]:
    """Find largest seller_net_cents whose total buyer_cents <= target via bracketed O(1) search."""
    if buyer_cents <= 2:
        return 0, 0, 0, 0
    approx = max(1, (buyer_cents * 100) // 115)
    lo = max(1, approx - 4)
    hi = min(buyer_cents - 2, approx + 4)
    if calc_buyer_price_cents(lo)[0] > buyer_cents:
        lo = 1
    if calc_buyer_price_cents(hi)[0] <= buyer_cents:
        hi = buyer_cents - 2

    best_net = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        total, _, _ = calc_buyer_price_cents(mid)
        if total <= buyer_cents:
            best_net = mid
            lo = mid + 1
        else:
            hi = mid - 1

    if best_net <= 0:
        return 0, 0, 0, 0
    total_cents, steam_fee_cents, game_fee_cents = calc_buyer_price_cents(best_net)
    return best_net, total_cents, steam_fee_cents, game_fee_cents


def calc_steam_net_proceeds(buyer_price: float) -> dict[str, float]:
    """Invert Steam's buyer price into exact seller net proceeds and fees (in RMB)."""
    if buyer_price is None or buyer_price <= 0:
        return {
            "buyer_price": 0.0,
            "net_proceeds": 0.0,
            "steam_fee": 0.0,
            "game_fee": 0.0,
            "effective_fee_rate": 0.0,
        }

    buyer_cents = int(round(buyer_price * 100))
    best_net, total_cents, steam_fee_cents, game_fee_cents = _invert_buyer_cents(buyer_cents)
    if best_net <= 0:
        return {
            "buyer_price": round(buyer_cents / 100.0, 2),
            "net_proceeds": 0.0,
            "steam_fee": 0.0,
            "game_fee": 0.0,
            "effective_fee_rate": 1.0,
        }
    remainder_cents = max(0, buyer_cents - total_cents)
    total_fee_cents = steam_fee_cents + game_fee_cents + remainder_cents
    net_yuan = round(best_net / 100.0, 2)
    actual_buyer_yuan = round(buyer_cents / 100.0, 2)
    eff_rate = round(total_fee_cents / buyer_cents, 4) if buyer_cents > 0 else 0.0

    return {
        "buyer_price": actual_buyer_yuan,
        "net_proceeds": net_yuan,
        "steam_fee": round(steam_fee_cents / 100.0, 2),
        "game_fee": round((game_fee_cents + remainder_cents) / 100.0, 2),
        "effective_fee_rate": eff_rate,
    }


def calc_knife_ratio(buy_price: float | None, steam_price: float | None) -> float | None:
    """Calculate hanging-knife ratio = buy_price / steam_net_proceeds."""
    if buy_price is None or steam_price is None:
        return None
    if buy_price <= 0 or steam_price <= 0:
        return None
    net_info = calc_steam_net_proceeds(steam_price)
    net = net_info["net_proceeds"]
    if net <= 0:
        return None
    return round(buy_price / net, 4)


def build_platform_links(
    market_hash_name: str,
    name_cn: str,
    uuyp_id: str | None = None,
    buff_id: str | None = None,
    c5_id: str | None = None,
) -> dict[str, str]:
    """Build direct item URLs when platform IDs are known, falling back to search URLs."""
    hash_enc = quote(market_hash_name or "", safe="")
    cn_enc = quote(name_cn or market_hash_name or "", safe="")

    uuyp_url = (
        f"https://www.youpin898.com/goodInfo?id={quote(str(uuyp_id), safe='')}"
        if uuyp_id
        else f"https://www.youpin898.com/market/csgo?listType=10&keyword={cn_enc}"
    )
    buff_url = (
        f"https://buff.163.com/goods/{quote(str(buff_id), safe='')}"
        if buff_id
        else f"https://buff.163.com/market/csgo#tab=selling&page_num=1&search={cn_enc}"
    )
    c5_url = (
        f"https://www.c5game.com/csgo/{quote(str(c5_id), safe='')}/1.html"
        if c5_id
        else f"https://www.c5game.com/csgo/default/result.html?keyword={cn_enc}"
    )

    return {
        "steam": f"https://steamcommunity.com/market/listings/730/{hash_enc}",
        "uuyp": uuyp_url,
        "eco": f"https://www.ecosteam.cn/goods/730-1-1-0-0-0-0.html?keyword={cn_enc}",
        "buff": buff_url,
        "c5": c5_url,
    }
