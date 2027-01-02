"""DAHC-V1 risk, staleness, toxic structure, and price-series utilities (pure)."""

from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any


TIER_RANK: dict[str, int] = {"S": 4, "A": 3, "B": 2, "C": 1, "D": 0}

HIGH_RISK_TAGS: frozenset[str] = frozenset(
    {
        "纪念品冷门风险",
        "高磨损低流通",
        "冷门杂项慢周转",
        "崭新卡磨损溢价陷阱",
        "高价饰品Steam成交慢",
        "Steam实测低成交",
        "低流动性",
        "买卖价差大",
        "Steam倒挂异常价",
        "缺少Steam求购价",
        "跨平台异常低价",
        "持续阴跌",
        "第三方急跌滞后风险",
        "单日异动风险",
        "Steam短期虚高",
        "高位偏贵",
        "短线暴涨防回落",
        "高波动风险",
        "低价分币税损耗",
    }
)

PLATFORM_LABELS: dict[str, str] = {
    "uuyp": "悠悠有品",
    "eco": "ECO",
    "buff": "BUFF",
    "c5": "C5",
}


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def calc_cv(values: list[float]) -> float:
    """Compute population coefficient of variation (stdev / mean)."""
    clean = [float(v) for v in values if v is not None and v > 0]
    n = len(clean)
    if n < 2:
        return 0.0
    mean = sum(clean) / n
    if mean <= 0:
        return 0.0
    variance = sum((x - mean) ** 2 for x in clean) / n
    return round(math.sqrt(max(0.0, variance)) / mean, 4)


def linear_regression_stats(values: list[float]) -> tuple[float, float]:
    """Compute (slope_pct_per_day, r_squared) on a chronological price series."""
    clean = [float(v) for v in values if v is not None and v > 0]
    n = len(clean)
    if n < 2:
        return 0.0, 0.0
    mean_y = sum(clean) / n
    if mean_y <= 0:
        return 0.0, 0.0
    mean_x = (n - 1) / 2.0
    ss_xx = sum((i - mean_x) ** 2 for i in range(n))
    ss_yy = sum((y - mean_y) ** 2 for y in clean)
    if ss_xx <= 0 or ss_yy <= 1e-12:
        return 0.0, 0.0
    ss_xy = sum((i - mean_x) * (y - mean_y) for i, y in enumerate(clean))
    slope = ss_xy / ss_xx
    r = ss_xy / math.sqrt(ss_xx * ss_yy)
    return round((slope / mean_y) * 100.0, 4), round(max(0.0, min(1.0, r * r)), 4)


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = max(0.0, min(1.0, q)) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] * (hi - pos) + sorted_vals[hi] * (pos - lo)


def _max_drawdown_pct(vals: list[float]) -> float:
    if not vals:
        return 0.0
    peak = vals[0]
    max_dd = 0.0
    for p in vals:
        if p > peak:
            peak = p
        if peak > 0:
            dd = (peak - p) / peak
            if dd > max_dd:
                max_dd = dd
    return max_dd


def _parse_iso_ts(raw: Any) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _is_platform_stale(plat_updated: Any, snap_updated: Any, max_age_sec: float = 21600.0) -> bool:
    p_dt = _parse_iso_ts(plat_updated)
    s_dt = _parse_iso_ts(snap_updated)
    if p_dt and s_dt and (s_dt - p_dt).total_seconds() > max_age_sec:
        return True
    return False


def _is_c5_stale(snapshot: dict[str, Any]) -> bool:
    c5_price = snapshot.get("c5_sell_price")
    if not c5_price or float(c5_price) <= 0:
        return False
    source = str(snapshot.get("source") or "")
    c5_updated = snapshot.get("c5_updated_at")
    if source == "csqaq" and not c5_updated:
        return True
    return _is_platform_stale(c5_updated, snapshot.get("snapshot_updated_at") or snapshot.get("updated_at"), 129600.0)


def _is_valid_fresh_bid(snapshot: dict[str, Any], steam_sell: float | None, steam_buy: float | None) -> bool:
    """Reject inverted or cross-source stale Steam buy-order prices (>6h mismatch)."""
    if not steam_sell or steam_sell <= 0 or not steam_buy or steam_buy <= 0:
        return False
    if steam_buy > steam_sell:
        return False
    buy_raw = snapshot.get("steam_buy_updated_at")
    snap_raw = snapshot.get("snapshot_updated_at") or snapshot.get("updated_at")
    if str(snapshot.get("source") or "") == "csqaq" and buy_raw and snap_raw and str(buy_raw) == str(snap_raw):
        return True
    buy_dt = _parse_iso_ts(buy_raw)
    sell_dt = _parse_iso_ts(snapshot.get("steam_price_updated_at") or snap_raw)
    if buy_dt and sell_dt and abs((sell_dt - buy_dt).total_seconds()) > 21600.0:
        return False
    if not buy_dt and str(snapshot.get("steam_price_source") or "") == "steamdt":
        if (steam_sell - steam_buy) / steam_sell > 0.14:
            return False
    return True


def _is_toxic_structure(market_hash_name: str, name_cn: str) -> tuple[bool, bool, bool, bool]:
    """Return (is_souvenir, is_bad_wear, is_misc_junk, is_container)."""
    mhn = market_hash_name or ""
    cn = name_cn or ""
    is_souvenir = ("Souvenir" in mhn) or ("纪念品" in cn)
    is_bad_wear = (
        "(Battle-Scarred)" in mhn
        or "(Well-Worn)" in mhn
        or "战痕累累" in cn
        or "破损不堪" in cn
    )
    is_container = (
        "Case" in mhn
        or "武器箱" in cn
        or "Capsule" in mhn
        or "胶囊" in cn
    )
    is_misc_junk = (
        mhn.startswith("Sticker |")
        or "印花 |" in cn
        or "Sticker Capsule" in mhn
        or "Autograph" in mhn
        or "印花胶囊" in cn
        or "签名胶囊" in cn
        or "涂鸦箱" in cn
        or "Graffiti" in mhn
        or "涂鸦" in cn
        or "Patch |" in mhn
        or "布章" in cn
        or (mhn.startswith("Pin") or ("胸章" in cn and not is_container))
        or ("StatTrak" in mhn and ("Music Kit" in mhn or "音乐盒" in cn))
    )
    return is_souvenir, is_bad_wear, is_misc_junk, is_container


def _select_buy_platform(snapshot: dict[str, Any], platform_filter: str) -> dict[str, Any]:
    is_demo = str(snapshot.get("source") or "") == "demo"
    snap_ts = snapshot.get("snapshot_updated_at") or snapshot.get("updated_at")
    raw_prices = {
        "uuyp": snapshot.get("uuyp_sell_price"),
        "eco": snapshot.get("eco_sell_price"),
        "buff": snapshot.get("buff_sell_price"),
        "c5": snapshot.get("c5_sell_price"),
    }
    raw_nums = {
        "uuyp": int(snapshot["uuyp_sell_num"]) if snapshot.get("uuyp_sell_num") is not None else None,
        "eco": int(snapshot["eco_sell_num"]) if snapshot.get("eco_sell_num") is not None else None,
        "buff": int(snapshot["buff_sell_num"]) if snapshot.get("buff_sell_num") is not None else None,
        "c5": int(snapshot["c5_sell_num"]) if snapshot.get("c5_sell_num") is not None else None,
    }
    stale_flags = {
        "uuyp": (not is_demo) and _is_platform_stale(snapshot.get("uuyp_updated_at"), snap_ts, 21600.0),
        "buff": (not is_demo) and _is_platform_stale(snapshot.get("buff_updated_at"), snap_ts, 21600.0),
        "c5": (not is_demo) and _is_c5_stale(snapshot),
        "eco": False,
    }
    c5_stale = stale_flags["c5"]

    fresh_valid = {
        k: float(v)
        for k, v in raw_prices.items()
        if v is not None and float(v) > 0 and not stale_flags.get(k, False)
    }
    platform_prices: dict[str, float | None] = dict(raw_prices)
    if platform_filter == "best" and fresh_valid:
        for k in ("uuyp", "buff", "c5", "eco"):
            if stale_flags.get(k, False):
                platform_prices[k] = None

    valid = {k: float(v) for k, v in platform_prices.items() if v is not None and float(v) > 0}

    best_plat: str | None = None
    best_price: float | None = None
    if platform_filter in ("uuyp", "eco", "buff", "c5"):
        if platform_filter in valid:
            best_plat = platform_filter
            best_price = valid[platform_filter]
    elif valid:
        deep_10 = {k: p for k, p in valid.items() if raw_nums.get(k) is None or int(raw_nums[k]) >= 10}
        deep_3 = {k: p for k, p in valid.items() if raw_nums.get(k) is None or int(raw_nums[k]) >= 3}
        pool = deep_10 if deep_10 else (deep_3 if deep_3 else valid)
        best_plat = min(pool, key=lambda k: pool[k])
        best_price = pool[best_plat]

    best_num = raw_nums.get(best_plat) if best_plat else None
    sorted_valid = sorted(valid.values())
    cross_gap_pct = 0.0
    cross_spread_pct = 0.0
    if len(sorted_valid) >= 2 and best_price is not None and sorted_valid[1] > 0:
        if abs(best_price - sorted_valid[0]) < 1e-6:
            cross_gap_pct = round(((sorted_valid[1] - sorted_valid[0]) / sorted_valid[1]) * 100.0, 2)
    if len(sorted_valid) >= 3 and sorted_valid[-1] > 0:
        cross_spread_pct = round(((sorted_valid[-1] - sorted_valid[0]) / sorted_valid[-1]) * 100.0, 2)

    return {
        "best_platform": best_plat,
        "best_buy_price": best_price,
        "platform_prices": platform_prices,
        "best_plat_sell_num": best_num,
        "c5_stale": c5_stale,
        "cross_plat_gap_pct": cross_gap_pct,
        "cross_plat_spread_pct": cross_spread_pct,
    }



def _extract_series(
    candles: list[dict[str, Any]],
    steam_sell: float | None,
) -> tuple[list[float], list[float], list[float], list[float], int, bool]:
    """Return chronological (steam_closes, steam_lows, steam_highs, cash_closes, active_k_days_14, recent_3_has_gap)."""
    ordered = sorted(candles, key=lambda c: str(c.get("candle_date") or ""))
    s_closes: list[float] = []
    s_lows: list[float] = []
    s_highs: list[float] = []
    cash_closes: list[float] = []
    for c in ordered:
        sp = c.get("steam_price")
        if sp is not None and float(sp) > 0:
            spf = float(sp)
            s_closes.append(spf)
            sl = c.get("steam_low")
            sh = c.get("steam_high")
            s_lows.append(float(sl) if (sl is not None and float(sl) > 0) else spf)
            s_highs.append(float(sh) if (sh is not None and float(sh) > 0) else spf)
        tps = [
            float(p)
            for p in (c.get("uuyp_price"), c.get("buff_price"), c.get("c5_price"))
            if p is not None and float(p) > 0
        ]
        if tps:
            cash_closes.append(min(tps))
    active_k_days_14 = sum(1 for c in ordered[-14:] if c.get("steam_price") is not None and float(c["steam_price"]) > 0)
    recent_3_has_gap = len(ordered) >= 14 and any(
        c.get("steam_price") is None or float(c["steam_price"]) <= 0 for c in ordered[-3:]
    )
    has_steamdt_recent14 = any("steamdt" in str(c.get("source") or "") for c in ordered[-14:])
    if not s_closes and steam_sell and steam_sell > 0:
        s_closes = [float(steam_sell)]
        s_lows = [float(steam_sell)]
        s_highs = [float(steam_sell)]
    return s_closes, s_lows, s_highs, cash_closes, active_k_days_14, recent_3_has_gap, has_steamdt_recent14


