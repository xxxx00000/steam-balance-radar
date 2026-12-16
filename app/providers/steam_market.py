"""Public Steam Community Market priceoverview verification helper."""

from __future__ import annotations

import re
from typing import Any

import httpx


def _parse_rmb_price(text: str | None) -> float | None:
    if not text:
        return None
    cleaned = re.sub(r"[^\d.,]", "", str(text)).replace(",", "")
    if not cleaned:
        return None
    try:
        val = float(cleaned)
        return round(val, 2) if val > 0 else None
    except ValueError:
        return None


def _parse_volume(text: str | None) -> int | None:
    if not text:
        return None
    digits = re.sub(r"[^\d]", "", str(text))
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


async def fetch_price_overview(market_hash_name: str) -> dict[str, Any]:
    """Query Steam's public priceoverview endpoint in CNY (currency=23)."""
    url = "https://steamcommunity.com/market/priceoverview/"
    params = {
        "appid": "730",
        "currency": "23",
        "market_hash_name": market_hash_name,
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            resp = await client.get(url, params=params, headers=headers)
        if resp.status_code == 429:
            return {"ok": False, "error": "Steam 公开接口触发频率限制 (HTTP 429)，请稍后再试"}
        resp.raise_for_status()
        data = resp.json()
        if not data.get("success"):
            return {"ok": False, "error": "Steam 市场暂无该饰品的实时报价"}
        return {
            "ok": True,
            "lowest_price": _parse_rmb_price(data.get("lowest_price")),
            "median_price": _parse_rmb_price(data.get("median_price")),
            "volume": _parse_volume(data.get("volume")),
            "raw": {
                "lowest_price": data.get("lowest_price"),
                "median_price": data.get("median_price"),
                "volume": data.get("volume"),
            },
        }
    except Exception as exc:
        return {"ok": False, "error": f"请求 Steam 市场失败: {exc}"}
