"""Deterministic + live-jitter CS2 demo provider using CURATED_CATALOG."""

from __future__ import annotations

import math
import random
from datetime import date, timedelta

from app.providers.base import BaseProvider, HistoryPoint, MarketItemQuote
from app.providers.catalog import CURATED_CATALOG

DEMO_CATALOG = CURATED_CATALOG


def _profile_multiplier(profile: str, day_idx: int, total_days: int, seed_idx: int) -> float:
    """Generate deterministic daily price curve multiplier by item behavior profile."""
    progress = day_idx / max(1, total_days - 1)
    wave = math.sin(day_idx * 0.65 + seed_idx * 0.9)
    if profile == "steady_gem":
        return 1.0 + 0.012 * wave + 0.01 * (progress - 0.5)
    if profile == "mild_uptrend":
        return 0.965 + 0.065 * progress + 0.014 * wave
    if profile == "low_dip_rebound":
        return 1.04 - 0.065 * math.sin(progress * math.pi * 0.85) + 0.01 * wave
    if profile == "overheated_spike":
        spike = 0.16 * max(0.0, (progress - 0.78) / 0.22)
        return 0.95 + spike + 0.022 * wave
    if profile == "steep_downtrend":
        return 1.24 - 0.24 * progress + 0.018 * wave
    if profile == "high_volatility":
        return 1.0 + 0.11 * math.sin(day_idx * 1.15 + seed_idx) + 0.04 * math.cos(day_idx * 0.5)
    if profile == "illiquid_trap":
        return 1.02 + 0.07 * math.sin(day_idx * 0.9 + seed_idx)
    return 1.0


class DemoProvider(BaseProvider):
    """Provides realistic offline CS2 prices and 30-day history candles."""

    name = "demo"

    def __init__(self, jitter: bool = False) -> None:
        self.jitter = jitter

    async def test_connection(self) -> dict[str, object]:
        return {
            "ok": True,
            "provider": "demo",
            "message": f"内置演练数据源正常（包含 {len(CURATED_CATALOG)} 件热门 CS2 饰品与 30 日历史趋势）",
        }

    async def fetch_quotes(self) -> list[MarketItemQuote]:
        today = date.today()
        days = 30
        rng = random.Random() if self.jitter else random.Random(42)
        quotes: list[MarketItemQuote] = []

        for idx, spec in enumerate(CURATED_CATALOG):
            candles: list[HistoryPoint] = []
            base_steam = float(spec["base_steam"])
            profile = spec["profile"]
            base_vol = int(spec["base_vol"])

            for d in range(days):
                c_date = (today - timedelta(days=days - 1 - d)).isoformat()
                mult = _profile_multiplier(profile, d, days, idx)
                noise = rng.uniform(-0.012, 0.012) if self.jitter and d == days - 1 else 0.0
                steam_p = round(max(0.5, base_steam * mult * (1.0 + noise)), 2)

                uuyp_jitter = 1.0 + 0.008 * math.cos(d * 0.7 + idx)
                eco_jitter = 1.0 + 0.009 * math.sin(d * 0.8 + idx)
                buff_jitter = 1.0 + 0.007 * math.sin(d * 0.6 - idx)

                uuyp_p = round(max(0.3, steam_p * spec["uuyp_ratio"] * uuyp_jitter), 2)
                eco_p = round(max(0.3, steam_p * spec["eco_ratio"] * eco_jitter), 2)
                buff_p = round(max(0.3, steam_p * spec["buff_ratio"] * buff_jitter), 2)
                day_vol = max(1, int(base_vol * (0.82 + 0.36 * abs(math.sin(d * 0.5 + idx)))))

                candles.append(
                    HistoryPoint(
                        candle_date=c_date,
                        steam_price=steam_p,
                        uuyp_price=uuyp_p,
                        eco_price=eco_p,
                        buff_price=buff_p,
                        volume=day_vol,
                    )
                )

            latest = candles[-1]
            steam_sell = latest.steam_price or base_steam
            steam_buy = round(max(0.3, steam_sell * (1.0 - float(spec["steam_spread"]))), 2)

            quotes.append(
                MarketItemQuote(
                    market_hash_name=spec["market_hash_name"],
                    name_cn=spec["name_cn"],
                    category=spec["category"],
                    rarity=spec["rarity"],
                    steam_sell_price=steam_sell,
                    steam_buy_price=steam_buy,
                    steam_volume_24h=latest.volume or base_vol,
                    steam_buy_num=max(10, int(base_vol * 0.8)),
                    steam_sell_num=max(10, int(base_vol * 0.6)),
                    uuyp_sell_price=latest.uuyp_price,
                    uuyp_buy_price=round((latest.uuyp_price or steam_sell * 0.6) * 0.94, 2),
                    uuyp_sell_num=max(8, int(base_vol * 0.35)),
                    eco_sell_price=latest.eco_price,
                    eco_sell_num=max(5, int(base_vol * 0.18)),
                    buff_sell_price=latest.buff_price,
                    buff_sell_num=max(10, int(base_vol * 0.45)),
                    c5_sell_price=round((latest.uuyp_price or steam_sell * 0.6) * 1.005, 2),
                    c5_sell_num=max(5, int(base_vol * 0.25)),
                    source="demo",
                    candles=candles,
                )
            )

        return quotes
