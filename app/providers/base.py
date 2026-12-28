"""Base data models and interface for market data providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class HistoryPoint:
    """Single daily close snapshot for historical trend calculations."""

    candle_date: str
    steam_price: float | None = None
    steam_high: float | None = None
    steam_low: float | None = None
    uuyp_price: float | None = None
    eco_price: float | None = None
    buff_price: float | None = None
    c5_price: float | None = None
    volume: int | None = None


@dataclass
class MarketItemQuote:
    """Normalized multi-platform price snapshot for one CS2 item."""

    market_hash_name: str
    name_cn: str
    category: str = ""
    rarity: str = ""
    csqaq_good_id: int | None = None
    uuyp_id: str | None = None
    buff_id: str | None = None
    c5_id: str | None = None
    image_url: str | None = None
    steam_sell_price: float | None = None
    steam_buy_price: float | None = None
    steam_volume_24h: int | None = None
    steam_turnover_24h: int | None = None
    steam_buy_num: int | None = None
    steam_sell_num: int | None = None
    steam_avg_7d: float | None = None
    buff_avg_7d: float | None = None
    uuyp_avg_7d: float | None = None
    c5_avg_7d: float | None = None
    uuyp_sell_price: float | None = None
    uuyp_buy_price: float | None = None
    uuyp_sell_num: int | None = None
    eco_sell_price: float | None = None
    eco_sell_num: int | None = None
    buff_sell_price: float | None = None
    buff_sell_num: int | None = None
    c5_sell_price: float | None = None
    c5_sell_num: int | None = None
    change_1d_hint: float | None = None
    change_7d_hint: float | None = None
    change_30d_hint: float | None = None
    source: str = "demo"
    candles: list[HistoryPoint] = field(default_factory=list)


class BaseProvider(ABC):
    """Abstract interface implemented by Demo, CSQAQ, and SteamDT providers."""

    name: str = "base"

    @abstractmethod
    async def test_connection(self) -> dict[str, object]:
        """Verify provider availability / API credentials."""

    @abstractmethod
    async def fetch_quotes(self) -> list[MarketItemQuote]:
        """Fetch latest market snapshots and optional history."""
