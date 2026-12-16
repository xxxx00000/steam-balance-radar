"""CSQAQ Open API adapter (https://api.csqaq.com) verified against live responses."""

from __future__ import annotations

import asyncio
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


def _to_signed_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return round(float(val), 2)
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


def _infer_category(market_hash_name: str, name_cn: str = "") -> str:
    """Infer simplified CS2 category label from English market hash name or Chinese name."""
    h = market_hash_name or ""
    cn = name_cn or ""
    if "★" in h or "★" in cn:
        if any(k in h for k in ("Gloves", "Wraps")) or any(k in cn for k in ("手套", "裹手")):
            return "手套"
        return "匕首"
    if h.startswith("Sticker |") or "印花" in cn:
        return "印花"
    if "Case" in h or "武器箱" in cn:
        return "武器箱"
    if "Music Kit" in h or "音乐盒" in cn:
        return "音乐盒"
    if (
        "Agent" in h
        or "探员" in cn
        or ("|" in h and any(tag in h for tag in ("SAS", "FBI", "GIGN", "Sabre", "Guerrilla", "SWAT", "Seal")))
    ):
        return "探员"
    if any(w in h for w in ("AK-47", "M4A4", "M4A1-S", "AWP", "AUG", "SG 553", "FAMAS", "Galil AR", "SSG 08")):
        return "步枪"
    if any(w in h for w in ("USP-S", "Glock-18", "Desert Eagle", "P250", "Five-SeveN", "Tec-9", "CZ75-Auto", "P2000", "Dual Berettas", "R8 Revolver")):
        return "手枪"
    return "其他饰品"


class CSQAQProvider(BaseProvider):
    """Adapter for CSQAQ Open API with 1.35s strict rate limiting & 429 retry."""

    name = "csqaq"
    BASE_URL = "https://api.csqaq.com"
    _global_lock: asyncio.Lock | None = None
    _last_request_ts: float = 0.0

    def __init__(self, api_token: str, min_interval: float = 1.35) -> None:
        self.api_token = (api_token or "").strip()
        self.min_interval = min_interval

    @classmethod
    def _get_lock(cls) -> asyncio.Lock:
        if cls._global_lock is None:
            cls._global_lock = asyncio.Lock()
        return cls._global_lock

    def _headers(self) -> dict[str, str]:
        return {
            "ApiToken": self.api_token,
            "Content-Type": "application/json",
            "User-Agent": "SteamBalanceRadar/1.0",
        }

    async def _request(
        self,
        method: str,
        path: str,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.api_token:
            raise ValueError("未配置 CSQAQ ApiToken")

        lock = self._get_lock()
        for attempt in range(2):
            async with lock:
                elapsed = time.monotonic() - CSQAQProvider._last_request_ts
                if elapsed < self.min_interval:
                    await asyncio.sleep(self.min_interval - elapsed)
                async with httpx.AsyncClient(base_url=self.BASE_URL, timeout=15.0) as client:
                    resp = await client.request(
                        method=method,
                        url=path,
                        headers=self._headers(),
                        json=json_body,
                        params=params,
                    )
                CSQAQProvider._last_request_ts = time.monotonic()

            if resp.status_code == 429 and attempt == 0:
                await asyncio.sleep(1.6)
                continue
            if resp.status_code in (401, 403):
                raise PermissionError(f"CSQAQ 鉴权失败 (HTTP {resp.status_code})，请检查 ApiToken 或 IP 白名单绑定")
            resp.raise_for_status()
            payload = resp.json()
            code = payload.get("code")
            if code is not None and code not in (200, 0, "200", "0"):
                msg = payload.get("msg") or payload.get("message") or str(payload)
                raise RuntimeError(f"CSQAQ 接口返回异常 (code={code}): {msg}")
            return payload

        raise RuntimeError("CSQAQ 请求超出频控限制 (429)")

    async def test_connection(self) -> dict[str, object]:
        if not self.api_key_ready():
            return {"ok": False, "provider": "csqaq", "message": "请先填写 CSQAQ ApiToken"}
        try:
            payload = await self._request("GET", "/api/v1/info/good", params={"id": 135})
            info = (payload.get("data") or {}).get("goods_info") or {}
            name = info.get("name") or "测试饰品"
            return {
                "ok": True,
                "provider": "csqaq",
                "message": f"CSQAQ 连接成功（实测饰品：{name}，Steam ¥{info.get('steam_sell_price')} / 悠悠 ¥{info.get('yyyp_sell_price')}）",
            }
        except Exception as exc:
            return {"ok": False, "provider": "csqaq", "message": str(exc)}

    def api_key_ready(self) -> bool:
        return bool(self.api_token)

    async def resolve_good_id(self, market_hash_name: str, name_cn: str = "") -> int | None:
        """Resolve CSQAQ good_id via POST /api/v1/info/get_good_id."""
        queries = [market_hash_name]
        if name_cn and name_cn != market_hash_name:
            queries.append(name_cn.split("(")[0].strip())

        for query in queries:
            if not query:
                continue
            try:
                payload = await self._request(
                    "POST",
                    "/api/v1/info/get_good_id",
                    json_body={"page_index": 1, "page_size": 10, "search": query},
                )
                data_map = (payload.get("data") or {}).get("data") or {}
                candidates = list(data_map.values()) if isinstance(data_map, dict) else (data_map if isinstance(data_map, list) else [])
                for cand in candidates:
                    if str(cand.get("market_hash_name", "")).strip() == market_hash_name.strip():
                        return _to_int(cand.get("id"))
                if candidates and query == market_hash_name:
                    return _to_int(candidates[0].get("id"))
            except Exception:
                continue
        return None

    def parse_good_info(self, info: dict[str, Any]) -> MarketItemQuote | None:
        """Parse CSQAQ GET /api/v1/info/good data.goods_info into MarketItemQuote."""
        hash_name = info.get("market_hash_name")
        if not hash_name:
            return None
        name_cn = info.get("name") or hash_name
        turnover = _to_int(info.get("turnover_number"))
        steam_buy_num = _to_int(info.get("steam_buy_num"))
        steam_sell_num = _to_int(info.get("steam_sell_num"))
        # Estimate activity cleanly when turnover_number is 0 in CSQAQ response
        est_vol = turnover if (turnover and turnover > 0) else max(steam_buy_num or 0, min(400, (steam_sell_num or 0) // 3))

        return MarketItemQuote(
            market_hash_name=str(hash_name),
            name_cn=str(name_cn),
            category=str(info.get("type_localized_name") or ""),
            rarity=str(info.get("rarity_localized_name") or ""),
            csqaq_good_id=_to_int(info.get("id")),
            uuyp_id=str(info.get("yyyp_id")) if info.get("yyyp_id") else None,
            buff_id=str(info.get("buff_id")) if info.get("buff_id") else None,
            image_url=info.get("img") or None,
            steam_sell_price=_to_float(info.get("steam_sell_price")),
            steam_buy_price=_to_float(info.get("steam_buy_price")),
            steam_volume_24h=est_vol,
            steam_buy_num=steam_buy_num,
            uuyp_sell_price=_to_float(info.get("yyyp_sell_price")),
            uuyp_buy_price=_to_float(info.get("yyyp_buy_price")),
            uuyp_sell_num=_to_int(info.get("yyyp_sell_num")),
            buff_sell_price=_to_float(info.get("buff_sell_price")),
            buff_sell_num=_to_int(info.get("buff_sell_num")),
            change_1d_hint=_to_signed_float(info.get("sell_price_rate_1") or info.get("yyyp_sell_price_rate_1")),
            change_7d_hint=_to_signed_float(info.get("sell_price_rate_7") or info.get("yyyp_sell_price_rate_7")),
            change_30d_hint=_to_signed_float(info.get("sell_price_rate_30") or info.get("yyyp_sell_price_rate_30")),
            source="csqaq",
        )

    async def fetch_good_detail(self, good_id: int) -> MarketItemQuote | None:
        """Fetch full item quote & image from GET /api/v1/info/good?id=..."""
        if not good_id or not self.api_token:
            return None
        payload = await self._request("GET", "/api/v1/info/good", params={"id": int(good_id)})
        info = (payload.get("data") or {}).get("goods_info") or {}
        if not info:
            return None
        return self.parse_good_info(info)

    async def _fetch_chart_series(self, good_id: int, platform: int, days: int = 30) -> dict[str, tuple[float | None, int | None]]:
        """Fetch daily price series for a CSQAQ platform (3=Steam, 2=悠悠有品, 1=BUFF)."""
        payload = await self._request(
            "POST",
            "/api/v1/info/chart",
            json_body={
                "good_id": str(good_id),
                "key": "sell_price",
                "platform": int(platform),
                "period": int(days),
                "style": "all_style",
            },
        )
        raw = payload.get("data") or {}
        timestamps = raw.get("timestamp") or []
        prices = raw.get("main_data") or []
        volumes = raw.get("num_data") or []

        by_date: dict[str, tuple[float | None, int | None]] = {}
        for idx, ts in enumerate(timestamps):
            price_val = _to_float(prices[idx] if idx < len(prices) else None)
            vol_val = _to_int(volumes[idx] if idx < len(volumes) else None)
            if ts is None or price_val is None:
                continue
            ts_num = float(ts)
            if ts_num > 1e12:
                ts_num /= 1000.0
            c_date = datetime.fromtimestamp(ts_num, tz=timezone.utc).date().isoformat()
            by_date[c_date] = (price_val, vol_val)
        return by_date

    async def fetch_history_multi(self, good_id: int, days: int = 30) -> list[HistoryPoint]:
        """Fetch and merge Steam (platform=3) + 悠悠有品 (platform=2) 30-day charts."""
        if not good_id or not self.api_token:
            return []
        try:
            steam_map = await self._fetch_chart_series(good_id, platform=3, days=days)
        except Exception:
            steam_map = {}
        try:
            uuyp_map = await self._fetch_chart_series(good_id, platform=2, days=days)
        except Exception:
            uuyp_map = {}

        all_dates = sorted(set(steam_map.keys()) | set(uuyp_map.keys()))[-days:]
        points: list[HistoryPoint] = []
        for d in all_dates:
            s_p, s_v = steam_map.get(d, (None, None))
            u_p, _ = uuyp_map.get(d, (None, None))
            points.append(
                HistoryPoint(
                    candle_date=d,
                    steam_price=s_p,
                    uuyp_price=u_p,
                    volume=s_v,
                )
            )
        return points

    async def fetch_good_id_page(self, page_index: int, page_size: int = 500) -> list[dict[str, Any]]:
        """Fetch a page of CSQAQ good_id <-> market_hash_name mappings."""
        payload = await self._request(
            "POST",
            "/api/v1/info/get_good_id",
            json_body={"page_index": int(page_index), "page_size": int(page_size), "search": ""},
        )
        data_map = (payload.get("data") or {}).get("data") or {}
        raw_items = (
            list(data_map.values())
            if isinstance(data_map, dict)
            else (data_map if isinstance(data_map, list) else [])
        )
        results: list[dict[str, Any]] = []
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            gid = _to_int(entry.get("id"))
            mhn = str(entry.get("market_hash_name") or "").strip()
            name_cn = str(entry.get("name") or "").strip()
            if gid and mhn:
                results.append(
                    {
                        "csqaq_good_id": gid,
                        "market_hash_name": mhn,
                        "name_cn": name_cn,
                    }
                )
        return results

    async def fetch_rank_page_raw(self, page_index: int, page_size: int = 500) -> list[dict[str, Any]]:
        """Fetch raw CSQAQ rank-list page containing multi-platform quotes."""
        payload = await self._request(
            "POST",
            "/api/v1/info/get_rank_list",
            json_body={
                "page_index": int(page_index),
                "page_size": int(page_size),
                "show_recently_price": False,
                "filter": {},
            },
        )
        rows = (payload.get("data") or {}).get("data") or []
        return [r for r in rows if isinstance(r, dict)]

    def parse_rank_row(self, row: dict[str, Any], market_hash_name: str) -> MarketItemQuote | None:
        """Convert one CSQAQ get_rank_list row + cached market_hash_name into MarketItemQuote."""
        mhn = (market_hash_name or "").strip()
        if not mhn:
            return None

        steam_sell_price = _to_float(row.get("steam_sell_price"))
        uuyp_sell_num = _to_int(row.get("yyyp_sell_num"))
        buff_sell_num = _to_int(row.get("buff_sell_num"))
        steam_sell_num = _to_int(row.get("steam_sell_num"))

        raw_uuyp_price = _to_float(row.get("yyyp_sell_price"))
        raw_buff_price = _to_float(row.get("buff_sell_price"))
        uuyp_sell_price = raw_uuyp_price if (uuyp_sell_num is None or uuyp_sell_num > 0) else None
        buff_sell_price = raw_buff_price if (buff_sell_num is None or buff_sell_num > 0) else None

        if steam_sell_price is None or steam_sell_price <= 1.0:
            return None
        if uuyp_sell_price is None and buff_sell_price is None:
            return None
        if (steam_sell_num or 0) <= 0 and (uuyp_sell_num or 0) <= 0 and (buff_sell_num or 0) <= 0:
            return None

        name_cn = str(row.get("name") or mhn).strip()
        steam_buy_num = _to_int(row.get("steam_buy_num"))
        turnover = _to_int(row.get("turnover_number"))
        est_vol = turnover if (turnover and turnover > 0) else max(steam_buy_num or 0, min(400, (steam_sell_num or 0) // 3))

        return MarketItemQuote(
            market_hash_name=mhn,
            name_cn=name_cn,
            category=_infer_category(mhn, name_cn),
            rarity=str(row.get("rarity_localized_name") or ""),
            csqaq_good_id=_to_int(row.get("id")),
            image_url=str(row.get("img") or "") or None,
            steam_sell_price=steam_sell_price,
            steam_buy_price=_to_float(row.get("steam_buy_price")),
            steam_volume_24h=est_vol,
            steam_buy_num=steam_buy_num,
            uuyp_sell_price=uuyp_sell_price,
            uuyp_sell_num=uuyp_sell_num,
            buff_sell_price=buff_sell_price,
            buff_sell_num=buff_sell_num,
            change_1d_hint=_to_signed_float(row.get("sell_price_rate_1")),
            change_7d_hint=_to_signed_float(row.get("sell_price_rate_7")),
            change_30d_hint=_to_signed_float(row.get("sell_price_rate_30")),
            source="csqaq",
        )

    async def fetch_quotes(self, max_items: int = 10) -> list[MarketItemQuote]:
        """Fetch top curated items directly via CSQAQ when operating in standalone csqaq mode."""
        quotes: list[MarketItemQuote] = []
        for spec in CURATED_CATALOG[:max_items]:
            good_id = await self.resolve_good_id(spec["market_hash_name"], spec["name_cn"])
            if not good_id:
                continue
            quote = await self.fetch_good_detail(good_id)
            if quote is None:
                continue
            quote.candles = await self.fetch_history_multi(good_id, days=30)
            quotes.append(quote)
        return quotes
