"""SteamDT Open API adapter (https://open.steamdt.com) verified against live responses."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

import httpx

from app.providers.base import BaseProvider, HistoryPoint, MarketItemQuote
from app.providers.catalog import CURATED_CATALOG


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        num = float(val)
        return round(num, 2) if num > 0 else None
    except (TypeError, ValueError):
        return None


def _to_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        num = int(float(val))
        return num if num >= 0 else None
    except (TypeError, ValueError):
        return None


class SteamDTRateLimitError(RuntimeError):
    """Raised when SteamDT batch rate limit (~1/min) is active."""


class SteamDTProvider(BaseProvider):
    """Adapter for SteamDT Open API using Bearer token authentication."""

    name = "steamdt"
    BASE_URL = "https://open.steamdt.com"
    BATCH_COOLDOWN_SEC = 65.0
    _last_batch_ts: float = 0.0

    def __init__(self, api_key: str) -> None:
        self.api_key = (api_key or "").strip()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "User-Agent": "SteamBalanceRadar/1.0",
        }

    async def test_connection(self) -> dict[str, object]:
        if not self.api_key:
            return {"ok": False, "provider": "steamdt", "message": "请先填写 SteamDT API_KEY"}
        try:
            async with httpx.AsyncClient(base_url=self.BASE_URL, timeout=15.0) as client:
                resp = await client.get(
                    "/open/cs2/v1/price/single",
                    headers=self._headers(),
                    params={"marketHashName": "AK-47 | Redline (Field-Tested)"},
                )
            if resp.status_code in (401, 403):
                return {
                    "ok": False,
                    "provider": "steamdt",
                    "message": f"SteamDT 鉴权失败 (HTTP {resp.status_code})，请检查 API_KEY",
                }
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("success") is False:
                return {
                    "ok": False,
                    "provider": "steamdt",
                    "message": payload.get("errorMsg") or payload.get("msg") or "SteamDT 返回失败",
                }
            return {
                "ok": True,
                "provider": "steamdt",
                "message": "SteamDT 连接成功，已成功验证 Bearer Token 实时行情接口",
            }
        except Exception as exc:
            return {"ok": False, "provider": "steamdt", "message": str(exc)}

    def parse_platform_list(
        self,
        hash_name: str,
        name_cn: str,
        category: str,
        rarity: str,
        platforms: list[dict[str, Any]],
    ) -> MarketItemQuote:
        """Normalize SteamDT platform list (YOUPIN, BUFF, C5, ECO, STEAM) into MarketItemQuote."""
        quote = MarketItemQuote(
            market_hash_name=hash_name,
            name_cn=name_cn or hash_name,
            category=category,
            rarity=rarity,
            source="steamdt",
        )
        steam_sell_count = 0
        steam_buy_count = 0

        for entry in platforms:
            if not isinstance(entry, dict):
                continue
            plat = str(entry.get("platform") or entry.get("platformName") or "").upper()
            item_id = str(entry.get("platformItemId") or "").strip() or None
            sell_price = _to_float(entry.get("sellPrice") or entry.get("sell_price"))
            buy_price = _to_float(entry.get("biddingPrice") or entry.get("buyPrice") or entry.get("buy_price"))
            sell_num = _to_int(entry.get("sellCount") or entry.get("sellNum"))
            buy_num = _to_int(entry.get("biddingCount") or entry.get("buyCount"))

            if "STEAM" in plat:
                quote.steam_sell_price = sell_price
                quote.steam_buy_price = buy_price
                steam_sell_count = sell_num or 0
                steam_buy_count = buy_num or 0
                quote.steam_buy_num = buy_num
                quote.steam_sell_num = sell_num
            elif "YOUPIN" in plat or "UUYP" in plat or "悠悠" in plat:
                quote.uuyp_id = item_id or quote.uuyp_id
                quote.uuyp_sell_price = sell_price
                quote.uuyp_buy_price = buy_price
                quote.uuyp_sell_num = sell_num
            elif "BUFF" in plat:
                quote.buff_id = item_id or quote.buff_id
                quote.buff_sell_price = sell_price
                quote.buff_sell_num = sell_num
            elif "C5" in plat:
                quote.c5_id = item_id or quote.c5_id
                quote.c5_sell_price = sell_price
                quote.c5_sell_num = sell_num
            elif "ECO" in plat:
                quote.eco_sell_price = sell_price
                quote.eco_sell_num = sell_num

        # Never fabricate daily sales volume from listing/buy-order counts.
        quote.steam_turnover_24h = None
        quote.steam_volume_24h = 0

        return quote

    async def fetch_avg_price(self, market_hash_name: str) -> dict[str, Any] | None:
        """Fetch 7-day multi-platform average price from SteamDT."""
        if not self.api_key:
            return None
        try:
            async with httpx.AsyncClient(base_url=self.BASE_URL, timeout=12.0) as client:
                resp = await client.get(
                    "/open/cs2/v1/price/avg",
                    headers=self._headers(),
                    params={"marketHashName": market_hash_name},
                )
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("success") is True:
                return payload.get("data")
        except Exception:
            return None
        return None

    async def fetch_avg_prices_parsed(self, market_hash_name: str) -> dict[str, float | None]:
        """Return normalized 7-day transaction avg prices across STEAM/BUFF/YOUPIN/C5."""
        raw = await self.fetch_avg_price(market_hash_name)
        out: dict[str, float | None] = {
            "steam_avg_7d": None,
            "buff_avg_7d": None,
            "uuyp_avg_7d": None,
            "c5_avg_7d": None,
        }
        if not isinstance(raw, dict):
            return out
        for row in raw.get("dataList") or []:
            if not isinstance(row, dict):
                continue
            plat = str(row.get("platform") or "").upper()
            val = _to_float(row.get("avgPrice"))
            if val is None:
                continue
            if "STEAM" in plat:
                out["steam_avg_7d"] = val
            elif "BUFF" in plat:
                out["buff_avg_7d"] = val
            elif "YOUPIN" in plat or "UUYP" in plat:
                out["uuyp_avg_7d"] = val
            elif "C5" in plat:
                out["c5_avg_7d"] = val
        return out

    async def fetch_single_quote(
        self,
        market_hash_name: str,
        name_cn: str = "",
        category: str = "",
        rarity: str = "",
    ) -> MarketItemQuote | None:
        """Fetch live multi-platform quote for one item (60 req/min, no batch cooldown)."""
        if not self.api_key or not market_hash_name:
            return None
        try:
            async with httpx.AsyncClient(base_url=self.BASE_URL, timeout=12.0) as client:
                resp = await client.get(
                    "/open/cs2/v1/price/single",
                    headers=self._headers(),
                    params={"marketHashName": market_hash_name},
                )
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("success") is False:
                return None
            plats = payload.get("data") or []
            if not isinstance(plats, list) or not plats:
                return None
            return self.parse_platform_list(
                hash_name=market_hash_name,
                name_cn=name_cn or market_hash_name,
                category=category,
                rarity=rarity,
                platforms=plats,
            )
        except Exception:
            return None

    async def _fetch_kline_platform(
        self,
        client: httpx.AsyncClient,
        market_hash_name: str,
        platform: str,
        days: int,
    ) -> dict[str, tuple[float | None, float | None, float | None]]:
        """Fetch daily OHLC klines [ts, open, close, high, low] for one platform."""
        try:
            resp = await client.post(
                "/open/cs2/item/v1/kline",
                headers=self._headers(),
                json={"marketHashName": market_hash_name, "type": 2, "platform": platform},
            )
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("success") is not True:
                return {}
            arr = payload.get("data") or []
        except Exception:
            return {}
        by_date: dict[str, tuple[float | None, float | None, float | None]] = {}
        for row in arr[-max(days + 5, 120) :]:
            if not isinstance(row, list) or len(row) < 5:
                continue
            try:
                ts_num = float(row[0])
                if ts_num > 1e12:
                    ts_num /= 1000.0
                d_str = datetime.fromtimestamp(ts_num, tz=timezone.utc).date().isoformat()
                close_p = _to_float(row[2])
                high_p = _to_float(row[3])
                low_p = _to_float(row[4])
                if close_p is not None:
                    by_date[d_str] = (close_p, high_p, low_p)
            except (TypeError, ValueError):
                continue
        return by_date

    async def fetch_item_klines_multi(self, market_hash_name: str, days: int = 120) -> list[HistoryPoint]:
        """Fetch continuous gap-free daily OHLC klines for STEAM + YOUPIN + BUFF + C5."""
        if not self.api_key or not market_hash_name:
            return []
        async with httpx.AsyncClient(base_url=self.BASE_URL, timeout=14.0) as client:
            steam_map = await self._fetch_kline_platform(client, market_hash_name, "STEAM", days)
            uuyp_map = await self._fetch_kline_platform(client, market_hash_name, "YOUPIN", days)
            buff_map = await self._fetch_kline_platform(client, market_hash_name, "BUFF", days)
            c5_map = await self._fetch_kline_platform(client, market_hash_name, "C5", days)
        all_dates = sorted(set(steam_map) | set(uuyp_map) | set(buff_map) | set(c5_map))[-days:]
        points: list[HistoryPoint] = []
        for d in all_dates:
            s_c, s_h, s_l = steam_map.get(d, (None, None, None))
            u_c = uuyp_map.get(d, (None, None, None))[0]
            b_c = buff_map.get(d, (None, None, None))[0]
            c5_c = c5_map.get(d, (None, None, None))[0]
            points.append(
                HistoryPoint(
                    candle_date=d,
                    steam_price=s_c,
                    steam_high=s_h,
                    steam_low=s_l,
                    uuyp_price=u_c,
                    buff_price=b_c,
                    c5_price=c5_c,
                    volume=None,
                )
            )
        return points

    async def fetch_broad_market_overview(self) -> dict[str, Any] | None:
        """Fetch SteamDT broad CS2 market index and compute 1d/7d/14d trajectory."""
        if not self.api_key:
            return None
        try:
            async with httpx.AsyncClient(base_url=self.BASE_URL, timeout=10.0) as client:
                r_idx = await client.get("/open/cs2/broad/v1/index", headers=self._headers())
                r_kl = await client.post("/open/cs2/broad/v1/kline", headers=self._headers(), json={"type": 1})
            idx_data = (r_idx.json().get("data") or {}) if r_idx.status_code == 200 else {}
            kl_data = (r_kl.json().get("data") or []) if r_kl.status_code == 200 else []
            by_day: dict[str, float] = {}
            for row in kl_data:
                if isinstance(row, list) and len(row) >= 3:
                    ts = float(row[0])
                    if ts > 1e12:
                        ts /= 1000.0
                    d_str = datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
                    val = _to_float(row[2])
                    if val:
                        by_day[d_str] = val
            days = sorted(by_day)
            broad_index = _to_float(idx_data.get("broadMarketIndex")) or (by_day[days[-1]] if days else None)
            chg_1d = None
            if idx_data.get("diffYesterdayRatio") is not None:
                chg_1d = round(float(idx_data["diffYesterdayRatio"]), 2)
            chg_7d = None
            chg_14d = None
            if broad_index and len(days) >= 8 and by_day[days[-8]] > 0:
                chg_7d = round((broad_index - by_day[days[-8]]) / by_day[days[-8]] * 100.0, 2)
            if broad_index and len(days) >= 15 and by_day[days[-15]] > 0:
                chg_14d = round((broad_index - by_day[days[-15]]) / by_day[days[-15]] * 100.0, 2)
            if broad_index is None:
                return None
            return {
                "broad_index": broad_index,
                "chg_1d_pct": chg_1d,
                "chg_7d_pct": chg_7d,
                "chg_14d_pct": chg_14d,
            }
        except Exception:
            return None

    async def fetch_quotes(
        self,
        watch_items: list[dict[str, str]] | None = None,
        respect_cooldown: bool = True,
    ) -> list[MarketItemQuote]:
        if not self.api_key:
            raise ValueError("未配置 SteamDT API_KEY")

        now = time.monotonic()
        elapsed = now - SteamDTProvider._last_batch_ts
        if respect_cooldown and SteamDTProvider._last_batch_ts > 0 and elapsed < self.BATCH_COOLDOWN_SEC:
            wait_sec = int(self.BATCH_COOLDOWN_SEC - elapsed) + 1
            raise SteamDTRateLimitError(f"SteamDT 批量接口冷却中，请 {wait_sec} 秒后再试（已保留本地最新缓存）")

        targets = watch_items or [
            {
                "market_hash_name": item["market_hash_name"],
                "name_cn": item["name_cn"],
                "category": item["category"],
                "rarity": item["rarity"],
            }
            for item in CURATED_CATALOG
        ]
        meta_map = {t["market_hash_name"]: t for t in targets}
        names = [t["market_hash_name"] for t in targets][:100]

        quotes: list[MarketItemQuote] = []
        async with httpx.AsyncClient(base_url=self.BASE_URL, timeout=20.0) as client:
            resp = await client.post(
                "/open/cs2/v1/price/batch",
                headers=self._headers(),
                json={"marketHashNames": names},
            )
            SteamDTProvider._last_batch_ts = time.monotonic()
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("success") is False:
                err_code = payload.get("errorCode")
                err_msg = payload.get("errorMsg") or "SteamDT 批量查询失败"
                if err_code == 4005:
                    raise SteamDTRateLimitError(f"SteamDT 批量接口频控（约每分钟1次），请 1 分钟后再刷新: {err_msg}")
                raise RuntimeError(err_msg)

            data_list = payload.get("data") or []
            for item_row in data_list:
                if not isinstance(item_row, dict):
                    continue
                h_name = item_row.get("marketHashName") or item_row.get("market_hash_name")
                if not h_name:
                    continue
                meta = meta_map.get(h_name, {})
                platforms = item_row.get("dataList") or item_row.get("platforms") or []
                quotes.append(
                    self.parse_platform_list(
                        hash_name=h_name,
                        name_cn=meta.get("name_cn") or h_name,
                        category=meta.get("category", ""),
                        rarity=meta.get("rarity", ""),
                        platforms=platforms,
                    )
                )
        return quotes
