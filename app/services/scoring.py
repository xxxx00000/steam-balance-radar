"""DAHC-V1 Dual-Anchor Hard-Currency Steam Balance Arbitrage Engine.

Replaces legacy V1–V4 scoring completely with four transparent, first-principles layers:
1. Structural hard-currency pool & toxic-item elimination (Souvenir/BS/WW/Sticker/Graffiti/sub-¥12 traps).
2. True turnover days (DOI = steam_sell_num / daily_sales) & fresh bid-spread liquidity grading (zero fake volume).
3. Cash-market-first multi-horizon anti-downtrend & anti-pump/spike veto shield.
4. Dual-anchor three-ratio transparent pricing (7d safe ratio, 7d exec avg ratio, instant bid ratio)
   plus T+7 intraday dual-price listing guidance (instant bid vs 24h recommended list price)
   and market-reality thermometer (never pushes risky near-miss items into recommendations).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import json
import math
import statistics
from typing import Any

from app.services.steam_fee import build_platform_links, calc_knife_ratio, calc_steam_net_proceeds

GOAL_TO_STRATEGY: dict[str, str] = {
    "safe": "balanced",
    "fast": "fast_liquid",
    "instant": "instant_bid",
    "cheap": "max_discount",
}

DISCOUNT_TIER_PRESETS: tuple[tuple[float, str], ...] = (
    (0.70, "≤7.0折"),
    (0.75, "≤7.5折"),
    (0.78, "≤7.8折"),
    (0.80, "≤8.0折"),
    (0.82, "≤8.2折"),
    (0.85, "≤8.5折"),
    (0.88, "≤8.8折"),
)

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


def compute_clearing_sell_price(
    steam_sell: float | None,
    steam_buy: float | None,
    tp_depth: int | None = None,
    steam_sell_num: int | None = None,
    steam_median_price: float | None = None,
) -> float | None:
    """Estimate realistic clearing price anchored between fresh highest buy order and lowest ask."""
    if not steam_sell or steam_sell <= 0:
        return None
    if not steam_buy or steam_buy <= 0 or steam_buy > steam_sell:
        return round(steam_sell * 0.94, 2)

    spread_pct = ((steam_sell - steam_buy) / steam_sell) * 100.0
    if spread_pct <= 5.0:
        w_ask = 0.55
    elif spread_pct <= 10.0:
        w_ask = 0.55 - ((spread_pct - 5.0) / 5.0) * 0.30
    elif spread_pct <= 18.0:
        w_ask = 0.25 - ((spread_pct - 10.0) / 8.0) * 0.20
    else:
        w_ask = 0.0

    if tp_depth is not None and tp_depth < 100:
        w_ask *= max(0.0, tp_depth / 100.0)
    if steam_sell_num is not None and steam_sell_num < 25:
        w_ask *= max(0.0, steam_sell_num / 25.0)

    undercut = 0.99 if spread_pct <= 6.0 else 0.98
    est = steam_buy + w_ask * (steam_sell - steam_buy)
    est = max(steam_buy, min(est, steam_sell * undercut))
    if steam_median_price and steam_median_price > 0:
        est = max(steam_buy, min(est, steam_median_price * 0.995))
    return round(est, 2)


def compute_listing_guidance(
    steam_sell: float | None,
    steam_buy: float | None,
    valid_bid: bool,
    exec_sell: float | None,
    steam_avg_7d: float | None,
    steam_highs: list[float],
) -> dict[str, float | None]:
    """Compute T+7 dual-price sell guidance: instant bid dump vs 24h intraday-sweep list price."""
    if not steam_sell or steam_sell <= 0:
        return {
            "instant_sell_price": None,
            "instant_net_proceeds": None,
            "recommended_list_price": None,
            "recommended_list_net": None,
        }
    instant_p = round(float(steam_buy), 2) if (valid_bid and steam_buy) else round(float(steam_sell) * 0.96, 2)
    instant_net = calc_steam_net_proceeds(instant_p)["net_proceeds"]

    base_exec = float(exec_sell or steam_sell)
    recent_highs = sorted(h for h in steam_highs[-7:] if h and h > 0)
    q45_high = _quantile(recent_highs, 0.45) if len(recent_highs) >= 3 else float(steam_sell)
    avg_cap = (float(steam_avg_7d) * 1.025) if (steam_avg_7d and steam_avg_7d > 0) else float(steam_sell) * 1.03
    list_p = round(max(base_exec, min(q45_high, avg_cap, float(steam_sell) * 1.03)), 2)
    list_net = calc_steam_net_proceeds(list_p)["net_proceeds"]
    return {
        "instant_sell_price": instant_p,
        "instant_net_proceeds": instant_net,
        "recommended_list_price": list_p,
        "recommended_list_net": list_net,
    }


def _calc_ratio_score(ratio_val: float | None, ratio_buy: float | None) -> float:
    if ratio_val is None:
        return 0.0
    if ratio_val <= 0.68:
        sc = 100.0
    elif ratio_val <= 0.78:
        sc = 100.0 - ((ratio_val - 0.68) / 0.10) * 28.0
    elif ratio_val <= 0.85:
        sc = 72.0 - ((ratio_val - 0.78) / 0.07) * 32.0
    elif ratio_val <= 0.92:
        sc = 40.0 - ((ratio_val - 0.85) / 0.07) * 30.0
    else:
        sc = 10.0 - ((ratio_val - 0.92) / 0.08) * 10.0
    sc = clamp(sc)
    if ratio_buy is not None and ratio_buy <= 0.82:
        sc = clamp(sc + 6.0)
    return sc


def compute_market_regime_series(
    candles_map: dict[str, list[dict[str, Any]]],
) -> tuple[dict[str, float], dict[str, float]]:
    """Compute strictly Point-in-Time macro median returns (mkt_s_chg5, mkt_u_chg7)."""
    daily_s: dict[str, dict[str, float]] = defaultdict(dict)
    daily_u: dict[str, dict[str, float]] = defaultdict(dict)
    for mhn, rows in candles_map.items():
        for c in rows:
            dt = str(c.get("candle_date") or "")
            if not dt:
                continue
            sp = c.get("steam_price")
            if sp is not None and float(sp) > 0:
                daily_s[dt][mhn] = float(sp)
            tps = [
                float(p)
                for p in (c.get("uuyp_price"), c.get("buff_price"), c.get("c5_price"))
                if p is not None and float(p) > 0
            ]
            if tps:
                daily_u[dt][mhn] = min(tps)

    active_s = sorted(dt for dt, m in daily_s.items() if len(m) >= 80)
    mkt_s_chg5: dict[str, float] = {}
    for i, dt in enumerate(active_s):
        if i < 5:
            mkt_s_chg5[dt] = 0.0
            continue
        now_m, old_m = daily_s[dt], daily_s[active_s[i - 5]]
        rets = [(now_m[k] - old_m[k]) / old_m[k] for k in now_m if k in old_m and old_m[k] > 0]
        mkt_s_chg5[dt] = statistics.median(rets) if len(rets) >= 40 else 0.0

    active_u = sorted(dt for dt, m in daily_u.items() if len(m) >= 80)
    mkt_u_chg7: dict[str, float] = {}
    for i, dt in enumerate(active_u):
        if i < 7:
            mkt_u_chg7[dt] = 0.0
            continue
        now_m, old_m = daily_u[dt], daily_u[active_u[i - 7]]
        rets = [(now_m[k] - old_m[k]) / old_m[k] for k in now_m if k in old_m and old_m[k] > 0]
        mkt_u_chg7[dt] = statistics.median(rets) if len(rets) >= 40 else 0.0

    return mkt_s_chg5, mkt_u_chg7


def latest_market_regime(candles_map: dict[str, list[dict[str, Any]]]) -> tuple[float, float]:
    ms_map, mu_map = compute_market_regime_series(candles_map)
    ms = ms_map[max(ms_map)] if ms_map else 0.0
    mu = mu_map[max(mu_map)] if mu_map else 0.0
    return (ms, mu)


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


def score_item(
    item: dict[str, Any],
    snapshot: dict[str, Any],
    candles: list[dict[str, Any]],
    strategy: str = "balanced",
    platform_filter: str = "best",
    include_links: bool = True,
    market_regime: tuple[float, float] = (0.0, 0.0),
) -> dict[str, Any]:
    """Evaluate one CS2 item with the DAHC-V1 dual-anchor hard-currency arbitrage model."""
    _ = strategy
    market_hash_name = item["market_hash_name"]
    name_cn = item.get("name_cn") or market_hash_name
    source_str = str(snapshot.get("source") or "demo")
    is_demo = source_str == "demo"

    sel = _select_buy_platform(snapshot, platform_filter)
    best_platform: str | None = sel["best_platform"]
    best_buy_price: float | None = sel["best_buy_price"]
    platform_prices: dict[str, float | None] = sel["platform_prices"]
    best_plat_sell_num: int | None = sel["best_plat_sell_num"]
    c5_stale: bool = sel["c5_stale"]
    cross_plat_gap_pct: float = sel["cross_plat_gap_pct"]
    cross_plat_spread_pct: float = sel["cross_plat_spread_pct"]

    steam_sell = float(snapshot["steam_sell_price"]) if snapshot.get("steam_sell_price") else None
    raw_steam_buy = float(snapshot["steam_buy_price"]) if snapshot.get("steam_buy_price") else None
    inverted_bid = bool(raw_steam_buy and steam_sell and raw_steam_buy > steam_sell)
    valid_bid = _is_valid_fresh_bid(snapshot, steam_sell, raw_steam_buy)
    steam_buy = raw_steam_buy if valid_bid else None

    steam_avg_7d = float(snapshot["steam_avg_7d"]) if snapshot.get("steam_avg_7d") else None
    buff_avg_7d = float(snapshot["buff_avg_7d"]) if snapshot.get("buff_avg_7d") else None
    uuyp_avg_7d = float(snapshot["uuyp_avg_7d"]) if snapshot.get("uuyp_avg_7d") else None
    c5_avg_7d = float(snapshot["c5_avg_7d"]) if snapshot.get("c5_avg_7d") else None
    best_plat_avg_7d = {
        "uuyp": uuyp_avg_7d,
        "buff": buff_avg_7d,
        "c5": c5_avg_7d,
    }.get(best_platform or "")

    steam_sell_num = int(snapshot["steam_sell_num"]) if snapshot.get("steam_sell_num") is not None else None
    steam_median_price = float(snapshot["steam_median_price"]) if snapshot.get("steam_median_price") else None
    steam_live_vol = int(snapshot["steam_live_volume_24h"]) if (snapshot.get("steam_live_volume_24h") is not None and int(snapshot["steam_live_volume_24h"]) > 0) else None
    steam_turnover_24h = int(snapshot["steam_turnover_24h"]) if (snapshot.get("steam_turnover_24h") is not None and int(snapshot["steam_turnover_24h"]) > 0) else None
    raw_steam_vol = int(snapshot.get("steam_volume_24h") or 0)
    steam_verified_at = snapshot.get("steam_verified_at")
    steam_price_source = snapshot.get("steam_price_source")

    uuyp_num = int(snapshot.get("uuyp_sell_num") or 0)
    buff_num = int(snapshot.get("buff_sell_num") or 0)
    c5_num_eff = 0 if (source_str == "csqaq" and not snapshot.get("c5_updated_at") and platform_filter == "best") else int(snapshot.get("c5_sell_num") or 0)
    tp_depth = uuyp_num + buff_num + c5_num_eff
    all_nums_missing = (
        snapshot.get("uuyp_sell_num") is None
        and snapshot.get("buff_sell_num") is None
        and snapshot.get("c5_sell_num") is None
        and snapshot.get("steam_sell_num") is None
        and snapshot.get("steam_buy_num") is None
    )

    is_souvenir, is_bad_wear, is_misc_junk, is_container = _is_toxic_structure(market_hash_name, name_cn)
    is_factory_new = "(Factory New)" in market_hash_name

    # Chronological price series (Steam OHLC + cash market minimum)
    steam_series, steam_lows, steam_highs, cash_series, active_k_days_14, recent_3_has_gap, has_steamdt_recent14 = _extract_series(candles, steam_sell)
    has_independent_low = any(
        c.get("steam_low") is not None and float(c["steam_low"]) > 0 for c in candles[-14:]
    )
    has_history = len(steam_series) >= 5
    has_short_history = len(steam_series) >= 3
    if is_demo:
        dahc_history_ready = len(steam_series) >= 10
    else:
        dahc_history_ready = len(steam_series) >= 15 and (len(cash_series) >= 14 or all_nums_missing)

    spread_pct: float | None = None
    if valid_bid and steam_sell and steam_buy:
        spread_pct = round(((steam_sell - steam_buy) / steam_sell) * 100.0, 2)

    # Layer 2: Real sales velocity & Inventory Turnover Days (DOI) — ZERO fake steam_buy_num!
    real_daily_sales = steam_live_vol or steam_turnover_24h
    is_daily_sales_estimated = real_daily_sales is None
    if all_nums_missing:
        effective_daily_sales = raw_steam_vol
        turnover_days_doi: float | None = None
    elif real_daily_sales is not None:
        effective_daily_sales = real_daily_sales
        turnover_days_doi = round(steam_sell_num / max(1, real_daily_sales), 2) if (steam_sell_num is not None and steam_sell_num > 0) else None
    else:
        sn = steam_sell_num or 0
        two_sided_base = min(sn * 0.30, tp_depth * 0.08, 120.0)
        if tp_depth > 0 and sn > tp_depth * 4:
            two_sided_base *= 0.40
        if len(candles) >= 10 and active_k_days_14 < 7:
            two_sided_base *= 0.50
        effective_daily_sales = int(round(max(0.0, two_sided_base)))
        if sn > 0:
            turnover_days_doi = round(sn / effective_daily_sales, 2) if effective_daily_sales > 0 else 999.0
        else:
            turnover_days_doi = None

    # Volatility & Multi-horizon trends
    cv_30d = calc_cv(steam_series[-30:])
    cv_14d = calc_cv(steam_series[-14:])
    slope_pct_per_day, r_squared = linear_regression_stats(steam_series[-30:])
    last_30 = steam_series[-30:]
    last_14_sorted = sorted(steam_series[-14:])
    mean_30 = (sum(last_30) / len(last_30)) if last_30 else (steam_sell or 0.0)
    ma_30d = round(mean_30, 2) if last_30 else steam_sell
    med_30d = round(_quantile(sorted(last_30), 0.50), 2) if last_30 else steam_sell
    med_14d = round(_quantile(last_14_sorted, 0.50), 2) if last_14_sorted else steam_sell
    latest_price = steam_sell or (steam_series[-1] if steam_series else 0.0)

    price_percentile_30d = 50.0
    z_score_30d = 0.0
    if len(steam_series) >= 3 and latest_price > 0:
        p_min, p_max = min(last_30), max(last_30)
        if p_max > p_min:
            price_percentile_30d = round(clamp(((latest_price - p_min) / (p_max - p_min)) * 100.0), 1)
        stdev_30 = math.sqrt(max(0.0, sum((x - mean_30) ** 2 for x in last_30) / len(last_30)))
        if stdev_30 > 1e-9 and ma_30d:
            z_score_30d = round((latest_price - ma_30d) / stdev_30, 2)

    change_1d_pct = 0.0
    if len(steam_series) >= 2 and steam_series[-2] > 0 and latest_price > 0:
        change_1d_pct = round(((latest_price - steam_series[-2]) / steam_series[-2]) * 100.0, 2)
    elif snapshot.get("change_1d_hint") is not None:
        change_1d_pct = float(snapshot["change_1d_hint"])

    change_7d_pct = 0.0
    if len(steam_series) >= 5 and steam_series[-8 if len(steam_series) >= 8 else 0] > 0 and latest_price > 0:
        ref = steam_series[-8 if len(steam_series) >= 8 else 0]
        change_7d_pct = round(((latest_price - ref) / ref) * 100.0, 2)
    elif snapshot.get("change_7d_hint") is not None:
        change_7d_pct = float(snapshot["change_7d_hint"])

    change_14d_pct = 0.0
    if len(steam_series) >= 10 and steam_series[-15 if len(steam_series) >= 15 else 0] > 0 and latest_price > 0:
        ref14 = steam_series[-15 if len(steam_series) >= 15 else 0]
        change_14d_pct = round(((latest_price - ref14) / ref14) * 100.0, 2)

    change_30d_pct = 0.0
    if len(steam_series) >= 18 and steam_series[-30 if len(steam_series) >= 30 else 0] > 0 and latest_price > 0:
        ref30 = steam_series[-30 if len(steam_series) >= 30 else 0]
        change_30d_pct = round(((latest_price - ref30) / ref30) * 100.0, 2)
    elif snapshot.get("change_30d_hint") is not None:
        change_30d_pct = float(snapshot["change_30d_hint"])

    cash_chg_7d: float | None = None
    cash_chg_14d: float | None = None
    cash_chg_30d: float | None = None
    cash_slope_14d, _ = linear_regression_stats(cash_series[-14:]) if len(cash_series) >= 6 else (0.0, 0.0)
    cash_ma7 = sum(cash_series[-7:]) / len(cash_series[-7:]) if len(cash_series) >= 7 else None
    cash_ma14 = sum(cash_series[-14:]) / len(cash_series[-14:]) if len(cash_series) >= 14 else None
    if len(cash_series) >= 5:
        r7 = cash_series[-8 if len(cash_series) >= 8 else 0]
        if r7 > 0:
            cash_chg_7d = round(((cash_series[-1] - r7) / r7) * 100.0, 2)
    if len(cash_series) >= 8:
        r14 = cash_series[-15 if len(cash_series) >= 15 else 0]
        if r14 > 0:
            cash_chg_14d = round(((cash_series[-1] - r14) / r14) * 100.0, 2)
    if len(cash_series) >= 18:
        r30 = cash_series[-30 if len(cash_series) >= 30 else 0]
        if r30 > 0:
            cash_chg_30d = round(((cash_series[-1] - r30) / r30) * 100.0, 2)

    # Layer 4: Dual-Anchor Three-Ratio Pricing
    raw_clearing = (
        compute_clearing_sell_price(
            steam_sell=steam_sell,
            steam_buy=steam_buy if valid_bid else None,
            tp_depth=None if all_nums_missing else tp_depth,
            steam_sell_num=steam_sell_num,
            steam_median_price=steam_median_price,
        )
        if (steam_sell and steam_sell > 0)
        else None
    )

    exec_sell_price: float | None = None
    if steam_sell and steam_sell > 0:
        anchors: list[float] = [steam_sell]
        if steam_avg_7d and steam_avg_7d > 0:
            anchors.append(steam_avg_7d)
        if len(steam_lows) >= 5:
            low_med = _quantile(sorted(steam_lows[-14:]), 0.50)
            anchors.append(low_med if has_independent_low else low_med * 0.99)
        if raw_clearing and raw_clearing > 0 and (
            valid_bid or (not is_demo and not (steam_avg_7d and steam_avg_7d > 0 and has_independent_low))
        ):
            anchors.append(raw_clearing)
        exec_val = min(anchors)
        if valid_bid and steam_buy:
            exec_val = max(steam_buy, exec_val)
        exec_sell_price = round(exec_val, 2)

    ms5, mu7 = market_regime
    macro_drop = min(ms5, mu7)
    macro_buf = min(0.05, max(0.0, -macro_drop * 0.65)) if macro_drop < -0.015 else 0.0
    safe_buf_7d = (0.008 + 0.35 * cv_14d) if is_demo else (0.018 + 0.55 * cv_14d + macro_buf)

    safe_steam_sell_7d: float | None = None
    if exec_sell_price and exec_sell_price > 0:
        cand_safe = exec_sell_price * (1.0 - safe_buf_7d)
        if len(steam_lows) >= 8 and not is_demo:
            q20_low = _quantile(sorted(steam_lows[-14:]), 0.20)
            if q20_low > 0:
                cand_safe = min(cand_safe, q20_low)
        safe_steam_sell_7d = round(max(0.05, cand_safe), 2)

    clearing_sell = exec_sell_price
    steam_net_sell = calc_steam_net_proceeds(steam_sell)["net_proceeds"] if steam_sell else None
    steam_net_buy = calc_steam_net_proceeds(steam_buy)["net_proceeds"] if (steam_buy and valid_bid) else None
    clearing_net_sell = calc_steam_net_proceeds(clearing_sell)["net_proceeds"] if clearing_sell else None
    predicted_steam_net_7d = calc_steam_net_proceeds(safe_steam_sell_7d)["net_proceeds"] if safe_steam_sell_7d else None

    ratio_sell = calc_knife_ratio(best_buy_price, steam_sell)
    ratio_exec = calc_knife_ratio(best_buy_price, exec_sell_price)
    ratio_clearing = ratio_exec
    ratio_safe_7d = calc_knife_ratio(best_buy_price, safe_steam_sell_7d)
    ratio_buy = calc_knife_ratio(best_buy_price, steam_buy) if valid_bid else None

    ratio_by_platform = (
        {plat: calc_knife_ratio(price, safe_steam_sell_7d or exec_sell_price or steam_sell) for plat, price in platform_prices.items()}
        if include_links
        else {}
    )

    guidance = compute_listing_guidance(
        steam_sell=steam_sell,
        steam_buy=steam_buy,
        valid_bid=valid_bid,
        exec_sell=exec_sell_price,
        steam_avg_7d=steam_avg_7d,
        steam_highs=steam_highs,
    )

    # Risk & Positive Tag Diagnostics (zero contradictions with total_score)
    risk_tags: list[str] = []
    positive_tags: list[str] = []

    if is_souvenir:
        risk_tags.append("纪念品冷门风险")
    if is_bad_wear:
        risk_tags.append("高磨损低流通")
    if is_misc_junk or (
        is_container
        and not is_demo
        and not all_nums_missing
        and ((best_buy_price is not None and best_buy_price > 80.0) or (steam_sell is not None and steam_sell > 120.0))
    ):
        risk_tags.append("冷门杂项慢周转")
    if best_buy_price is not None and best_buy_price < 8.0 and not is_container and not is_demo and not all_nums_missing:
        risk_tags.append("低价分币税损耗")

    if is_factory_new and not is_demo and not all_nums_missing:
        fn_over_avg = bool(steam_avg_7d and steam_sell and steam_sell > steam_avg_7d * 1.05)
        fn_wide_spread = bool(spread_pct is not None and spread_pct > 10.0)
        fn_thin = tp_depth < 180
        if fn_over_avg or fn_wide_spread or fn_thin:
            risk_tags.append("崭新卡磨损溢价陷阱")

    if steam_sell and steam_sell >= 1500.0:
        risk_tags.append("高价饰品Steam成交慢")

    if inverted_bid:
        risk_tags.append("Steam倒挂异常价")

    if spread_pct is not None and spread_pct > 22.0:
        risk_tags.append("买卖价差大")

    if not all_nums_missing and (cross_plat_gap_pct >= 12.0 or cross_plat_spread_pct >= 25.0):
        risk_tags.append("跨平台异常低价")

    # Liquidity Tiering (S/A/B/C/D)
    if real_daily_sales is not None and real_daily_sales < 10 and not all_nums_missing:
        liquidity_tier = "D"
        risk_tags.append("Steam实测低成交")
    elif all_nums_missing:
        if raw_steam_vol >= 150 and (spread_pct is None or spread_pct <= 12.0):
            liquidity_tier = "A"
        elif raw_steam_vol >= 40 and (spread_pct is None or spread_pct <= 16.0):
            liquidity_tier = "B"
        elif raw_steam_vol >= 25:
            liquidity_tier = "C"
        else:
            liquidity_tier = "D"
            risk_tags.append("低流动性")
    continuity_gap = False
    if not is_demo and len(candles) >= 14:
        if has_steamdt_recent14:
            continuity_gap = active_k_days_14 < 13 or recent_3_has_gap
        else:
            continuity_gap = active_k_days_14 < 8 or (
                (tp_depth < 180 or (steam_sell_num or 0) < 40) and active_k_days_14 < 12
            )
    if (
        is_souvenir
        or is_bad_wear
        or is_misc_junk
        or tp_depth < 60
        or (steam_sell_num is not None and steam_sell_num < 15)
        or (best_plat_sell_num is not None and best_plat_sell_num < 4)
        or (real_daily_sales is not None and turnover_days_doi is not None and turnover_days_doi > 18.0)
        or (spread_pct is not None and spread_pct > 22.0)
        or continuity_gap
    ):
        liquidity_tier = "D"
        risk_tags.append("低流动性")
    elif (
        tp_depth >= 350
        and (best_plat_sell_num is None or best_plat_sell_num >= 15)
        and (steam_sell_num is None or steam_sell_num >= 40)
        and (turnover_days_doi is None or turnover_days_doi <= 6.0)
        and (spread_pct is None or spread_pct <= 8.5)
        and (steam_sell or 0.0) < 800.0
    ):
        liquidity_tier = "S"
    elif (
        tp_depth >= 140
        and (best_plat_sell_num is None or best_plat_sell_num >= 10)
        and (steam_sell_num is None or steam_sell_num >= 25)
        and (turnover_days_doi is None or turnover_days_doi <= 12.0)
        and (spread_pct is None or spread_pct <= 12.0)
        and (steam_sell or 0.0) < 1000.0
    ):
        liquidity_tier = "A"
    elif (
        tp_depth >= 80
        and (best_plat_sell_num is None or best_plat_sell_num >= 6)
        and (steam_sell_num is None or steam_sell_num >= 15)
        and (turnover_days_doi is None or turnover_days_doi <= 16.0)
        and (spread_pct is None or spread_pct <= 16.0)
    ):
        liquidity_tier = "B"
    else:
        liquidity_tier = "C"

    # Layer 3: Multi-Horizon Anti-Downtrend & Cash-Market Lead Veto
    cash_downtrend = bool(
        (cash_chg_7d is not None and cash_chg_7d <= -3.2)
        or (cash_chg_14d is not None and cash_chg_14d <= -4.8)
        or (cash_chg_30d is not None and cash_chg_30d <= -8.0)
        or (len(cash_series) >= 8 and cash_slope_14d <= -0.32)
        or (cash_ma7 is not None and cash_ma14 is not None and best_buy_price is not None and best_buy_price < cash_ma7 * 0.99 and cash_ma7 < cash_ma14 * 0.99)
    )
    steam_downtrend = bool(
        (has_history and (change_7d_pct <= -3.5 or change_14d_pct <= -5.0 or change_30d_pct <= -8.5))
        or (has_history and ((slope_pct_per_day <= -0.30 and r_squared >= 0.20) or slope_pct_per_day <= -0.45))
        or (len(steam_series) >= 10 and steam_sell and steam_sell < min(steam_series[-14:-1]) * 0.985)
    )
    # Short-history fallback guard (closes CZ75 | Polymer blind spot!)
    hint_downtrend = bool(
        (snapshot.get("change_7d_hint") is not None and float(snapshot["change_7d_hint"]) <= -4.5)
        or (snapshot.get("change_30d_hint") is not None and float(snapshot["change_30d_hint"]) <= -7.5)
        or (snapshot.get("change_1d_hint") is not None and float(snapshot["change_1d_hint"]) <= -6.0)
    )
    if cash_downtrend or steam_downtrend or (not has_history and hint_downtrend):
        risk_tags.append("持续阴跌")

    if (
        (best_plat_avg_7d and best_buy_price and best_buy_price < best_plat_avg_7d * 0.95)
        or (cash_chg_7d is not None and cash_chg_7d <= -8.0)
    ):
        risk_tags.append("第三方急跌滞后风险")

    if (len(steam_series) >= 2 and abs(change_1d_pct) >= 8.0) or (has_short_history and change_1d_pct >= 6.0 and price_percentile_30d >= 85.0):
        risk_tags.append("单日异动风险")

    cv_limit = 0.048 if (is_container and not is_demo) else 0.068
    saw_tooth_14d = False
    if not is_demo and len(steam_series) >= 10:
        s14 = steam_series[-14:]
        max_1d_jump_14d = max(
            (abs(s14[i] - s14[i - 1]) / s14[i - 1] for i in range(1, len(s14)) if s14[i - 1] > 0),
            default=0.0,
        )
        if min(s14) > 0 and (max(s14) - min(s14)) / min(s14) > 0.15 and (max_1d_jump_14d >= 0.075 or cv_14d > 0.055):
            saw_tooth_14d = True
    if (has_short_history and (cv_14d > cv_limit or cv_30d > 0.085)) or saw_tooth_14d:
        risk_tags.append("高波动风险")
    elif has_history and cv_14d <= 0.03 and cv_30d <= 0.035:
        positive_tags.append("低波稳健")

    if has_history and ((price_percentile_30d >= 92.0 and z_score_30d >= 1.65 and change_7d_pct >= 6.0) or z_score_30d >= 2.2):
        risk_tags.append("高位偏贵")
    elif has_history and price_percentile_30d <= 38.0 and "持续阴跌" not in risk_tags:
        positive_tags.append("低位企稳")

    if steam_avg_7d and steam_avg_7d > 0:
        is_short_overpriced = bool(steam_sell and steam_sell > steam_avg_7d * 1.06)
    else:
        is_short_overpriced = bool(
            len(steam_series) >= 14
            and steam_sell
            and med_30d
            and steam_sell > med_30d * 1.07
            and price_percentile_30d >= 85.0
            and change_7d_pct >= 5.0
        )
    if is_short_overpriced:
        risk_tags.append("Steam短期虚高")

    if (cash_chg_7d is not None and cash_chg_7d >= 15.0) or (has_history and change_7d_pct >= 12.0):
        risk_tags.append("短线暴涨防回落")

    if c5_stale and platform_filter == "c5":
        risk_tags.append("C5报价偏旧")

    if liquidity_tier in ("S", "A"):
        positive_tags.append("高流通硬通货")
    if ratio_buy is not None and ratio_buy <= 0.82 and "持续阴跌" not in risk_tags:
        positive_tags.append("求购秒出友好")
    if not is_daily_sales_estimated and real_daily_sales is not None and real_daily_sales >= 30:
        positive_tags.append(f"实测日销{real_daily_sales}件")

    # De-duplicate preserving order
    risk_tags = list(dict.fromkeys(risk_tags))
    positive_tags = list(dict.fromkeys(positive_tags))

    if any(t in HIGH_RISK_TAGS for t in risk_tags) or liquidity_tier == "D":
        risk_level = "high"
    elif len(risk_tags) == 1:
        risk_level = "medium"
    else:
        risk_level = "low"

    # Sub-scores (0..100)
    ratio_score = _calc_ratio_score(ratio_safe_7d or ratio_exec or ratio_sell, ratio_buy)
    if all_nums_missing:
        liq_score = clamp((math.log10(max(1, raw_steam_vol) + 1) / math.log10(500.0)) * 100.0)
    else:
        depth_sc = clamp((math.log10(max(1, tp_depth) + 1) / math.log10(600.0)) * 100.0)
        doi_sc = (
            100.0
            if (turnover_days_doi is None and liquidity_tier in ("S", "A"))
            else (
                clamp((20.0 - float(turnover_days_doi or 20.0)) / 18.0 * 100.0)
                if turnover_days_doi is not None
                else 55.0
            )
        )
        spread_sc = (
            68.0
            if spread_pct is None
            else (
                100.0 - max(0.0, spread_pct - 4.0) * 5.0
                if spread_pct <= 22.0
                else 0.0
            )
        )
        liq_score = clamp(0.42 * depth_sc + 0.34 * doi_sc + 0.24 * clamp(spread_sc))

    stability_score = clamp((0.095 - max(cv_14d, cv_30d * 0.85)) / 0.08 * 100.0) if has_history else 60.0
    trend_score = 72.0
    if has_history:
        if -0.20 <= slope_pct_per_day <= 0.25 and "持续阴跌" not in risk_tags:
            trend_score += 18.0
        elif "持续阴跌" in risk_tags:
            trend_score -= 42.0
        elif slope_pct_per_day > 0.35:
            trend_score -= min(28.0, (slope_pct_per_day - 0.35) * 28.0)
        if price_percentile_30d <= 45.0 and "持续阴跌" not in risk_tags:
            trend_score += 8.0
    trend_score = clamp(trend_score)

    dahc_eligible = bool(
        risk_level != "high"
        and not is_souvenir
        and not is_bad_wear
        and not is_misc_junk
        and dahc_history_ready
        and liquidity_tier in ("S", "A", "B")
        and ratio_safe_7d is not None
    )

    total_score = round(0.45 * ratio_score + 0.25 * liq_score + 0.18 * stability_score + 0.12 * trend_score, 1)
    if not dahc_eligible and not is_demo and not all_nums_missing:
        total_score = min(total_score, 64.9)

    max_safe_qty = (
        max(1, min(30, int(best_plat_sell_num) // 5))
        if best_plat_sell_num is not None
        else 30
    )

    div_7d = round(change_7d_pct - cash_chg_7d, 2) if cash_chg_7d is not None else 0.0
    max_dd10 = round(_max_drawdown_pct(steam_series[-10:]), 4) if len(steam_series) >= 2 else 0.0
    disp_r = ratio_safe_7d or ratio_exec or ratio_sell
    reasons: list[str] = []
    if best_platform and disp_r is not None:
        reasons.append(f"{PLATFORM_LABELS.get(best_platform, best_platform)}买入 7 日稳健约 {disp_r * 10:.2f} 折（{liquidity_tier}级硬通货）")
    if turnover_days_doi is not None and turnover_days_doi < 999:
        src_tag = "实测" if not is_daily_sales_estimated else "估算"
        reasons.append(f"库存周转约 {turnover_days_doi:.1f} 天（{src_tag}日销 {effective_daily_sales} 件）")
    if steam_avg_7d:
        reasons.append(f"Steam 7日成交均价 ¥{steam_avg_7d:.2f}")
    if risk_tags:
        reasons.append("已标记风险: " + "、".join(risk_tags))
    summary = "；".join(reasons) if reasons else "数据待补全"

    return {
        "market_hash_name": market_hash_name,
        "name_cn": name_cn,
        "category": item.get("category") or "",
        "rarity": item.get("rarity") or "",
        "csqaq_good_id": item.get("csqaq_good_id"),
        "uuyp_id": item.get("uuyp_id"),
        "buff_id": item.get("buff_id"),
        "c5_id": item.get("c5_id"),
        "image_url": item.get("image_url"),
        "source": source_str,
        "updated_at": snapshot.get("snapshot_updated_at") or snapshot.get("updated_at"),
        "best_platform": best_platform,
        "best_platform_label": PLATFORM_LABELS.get(best_platform, best_platform) if best_platform else "--",
        "best_buy_price": round(best_buy_price, 2) if best_buy_price is not None else None,
        "best_plat_sell_num": best_plat_sell_num,
        "uuyp_sell_price": platform_prices["uuyp"],
        "uuyp_buy_price": snapshot.get("uuyp_buy_price"),
        "uuyp_sell_num": snapshot.get("uuyp_sell_num"),
        "eco_sell_price": platform_prices["eco"],
        "eco_sell_num": snapshot.get("eco_sell_num"),
        "buff_sell_price": platform_prices["buff"],
        "buff_sell_num": snapshot.get("buff_sell_num"),
        "c5_sell_price": platform_prices["c5"],
        "c5_sell_num": snapshot.get("c5_sell_num"),
        "c5_stale": c5_stale,
        "steam_sell_price": steam_sell,
        "steam_buy_price": steam_buy,
        "steam_sell_num": steam_sell_num,
        "steam_avg_7d": steam_avg_7d,
        "steam_median_price": steam_median_price,
        "steam_live_volume_24h": steam_live_vol,
        "steam_turnover_24h": steam_turnover_24h,
        "steam_verified_at": steam_verified_at,
        "steam_price_source": steam_price_source,
        "clearing_sell_price": clearing_sell,
        "clearing_net_sell": clearing_net_sell,
        "steam_net_sell": steam_net_sell,
        "steam_net_buy": steam_net_buy,
        "predicted_clearing_7d": safe_steam_sell_7d,
        "predicted_steam_sell_7d": safe_steam_sell_7d,
        "predicted_steam_net_7d": predicted_steam_net_7d,
        "predicted_ratio_7d": ratio_safe_7d,
        "upper_ratio_7d": ratio_safe_7d,
        "ratio_safe_7d": ratio_safe_7d,
        "ratio_exec": ratio_exec,
        "ratio_sell": ratio_sell,
        "ratio_clearing": ratio_clearing,
        "ratio_buy": ratio_buy,
        "ratio_by_platform": ratio_by_platform,
        "instant_sell_price": guidance["instant_sell_price"],
        "instant_net_proceeds": guidance["instant_net_proceeds"],
        "recommended_list_price": guidance["recommended_list_price"],
        "recommended_list_net": guidance["recommended_list_net"],
        "turnover_days_doi": turnover_days_doi,
        "daily_sales_effective": effective_daily_sales,
        "is_daily_sales_estimated": is_daily_sales_estimated,
        "is_container": is_container,
        "dahc_history_ready": dahc_history_ready,
        "dahc_eligible": dahc_eligible,
        "ebq_history_ready": dahc_history_ready,
        "ebq_passed_zero_loss": dahc_eligible,
        "steam_volume_24h": effective_daily_sales,
        "tp_depth": tp_depth,
        "liquidity_score": round(liq_score, 1),
        "liquidity_tier": liquidity_tier,
        "max_safe_qty": max_safe_qty,
        "cross_plat_gap_pct": cross_plat_gap_pct,
        "spread_pct": spread_pct,
        "cv_14d": cv_14d,
        "cv_30d": cv_30d,
        "max_dd10": max_dd10,
        "slope_pct_per_day": slope_pct_per_day,
        "r_squared": r_squared,
        "ma_30d": ma_30d,
        "price_percentile_30d": price_percentile_30d,
        "z_score_30d": z_score_30d,
        "change_1d_pct": change_1d_pct,
        "change_7d_pct": change_7d_pct,
        "uuyp_change_7d_pct": cash_chg_7d,
        "cross_market_div_7d": div_7d,
        "has_history": has_history,
        "sub_scores": {
            "ratio": round(ratio_score, 1),
            "stability": round(stability_score, 1),
            "trend": round(trend_score, 1),
            "liquidity": round(liq_score, 1),
        },
        "quality_score": round(0.45 * liq_score + 0.32 * stability_score + 0.23 * trend_score, 1),
        "total_score": total_score,
        "risk_tags": risk_tags,
        "positive_tags": positive_tags,
        "risk_level": risk_level,
        "summary": summary,
        "links": (
            build_platform_links(
                market_hash_name,
                name_cn,
                uuyp_id=item.get("uuyp_id"),
                buff_id=item.get("buff_id"),
                c5_id=item.get("c5_id"),
            )
            if include_links
            else {}
        ),
    }


def _plain_advice_text(it: dict[str, Any]) -> tuple[str, str, str]:
    risk = it.get("risk_level", "medium")
    r_safe = it.get("ratio_safe_7d") or it.get("ratio_clearing") or it.get("ratio_sell")
    r_exec = it.get("ratio_exec") or r_safe
    r_buy = it.get("ratio_buy")
    tier = it.get("liquidity_tier", "C")
    plat = it.get("best_platform_label", "第三方平台")
    buy_p = it.get("best_buy_price") or 0.0
    net_p = it.get("predicted_steam_net_7d") or it.get("clearing_net_sell") or it.get("steam_net_sell") or 0.0
    doi = it.get("turnover_days_doi")
    avg7 = it.get("steam_avg_7d")
    list_p = it.get("recommended_list_price")
    zhe_safe = round(r_safe * 10, 2) if r_safe else 0.0

    if risk == "high":
        verdict = "高风险拦截"
        verdict_level = "risk"
        reasons = "、".join(it.get("risk_tags") or ["不满足硬通货风控"])
        return verdict, verdict_level, f"已拦截：存在「{reasons}」，容易出现卖不出去或解禁后跌折，建议避开。"

    if r_buy is not None and r_buy <= 0.82 and tier in ("S", "A"):
        verdict = "求购秒出优选"
        verdict_level = "best"
    elif r_safe is not None and r_safe <= 0.78 and tier in ("S", "A"):
        verdict = "硬通货极品"
        verdict_level = "best"
    elif r_safe is not None and r_safe <= 0.82 and tier in ("S", "A"):
        verdict = "硬通货稳选"
        verdict_level = "best"
    elif r_safe is not None and r_safe <= 0.88:
        verdict = "稳健备选"
        verdict_level = "good"
    else:
        verdict = "折数偏高"
        verdict_level = "warn"

    parts = [f"去「{plat}」¥{buy_p:.2f} 买（{tier}级硬通货），7日稳健折 {zhe_safe:.2f}折（预计税后 ¥{net_p:.2f}）"]
    if r_exec is not None:
        parts.append(f"均价折 {r_exec * 10:.2f}折")
    if avg7 is not None:
        parts.append(f"Steam 7日均价 ¥{avg7:.2f}")
    if doi is not None and doi < 999:
        src_lbl = "估算" if it.get("is_daily_sales_estimated") else "实测"
        parts.append(f"周转约 {doi:.1f}天({src_lbl})")
    if r_buy is not None:
        parts.append(f"解禁秒出 {r_buy * 10:.2f}折")
    if list_p is not None:
        parts.append(f"24h建议挂 ¥{list_p:.2f}")
    return verdict, verdict_level, "，".join(parts) + "。"


def _decorate_pick(it: dict[str, Any], budget: float) -> dict[str, Any]:
    buy_p = float(it["best_buy_price"])
    net_p = float(it.get("predicted_steam_net_7d") or it.get("clearing_net_sell") or it["steam_net_sell"])
    quick_net = float(it.get("instant_net_proceeds") or it.get("steam_net_buy") or net_p * 0.94)
    max_safe_qty = int(it.get("max_safe_qty") or 30)
    raw_qty = max(1, int(budget // buy_p)) if buy_p <= budget else 1
    qty = min(raw_qty, max_safe_qty)
    plan_cost = round(buy_p * qty, 2)
    plan_net = round(net_p * qty, 2)
    plan_quick_net = round(quick_net * qty, 2)
    plan_savings = round(max(0.0, plan_net - plan_cost), 2)
    verdict, verdict_level, advice = _plain_advice_text(it)
    disp_ratio = float(it.get("ratio_safe_7d") or it.get("ratio_clearing") or it["ratio_sell"])
    return {
        **it,
        "verdict": verdict,
        "verdict_level": verdict_level,
        "plain_advice": advice,
        "discount_zhe": round(disp_ratio * 10.0, 2),
        "can_afford": buy_p <= budget,
        "recommended_qty": qty,
        "plan_cost": plan_cost,
        "plan_steam_net": plan_net,
        "plan_steam_quick_net": plan_quick_net,
        "plan_savings": plan_savings,
    }


def _passes_dahc_gates(
    it: dict[str, Any],
    goal: str,
    max_ratio: float,
    eff_min_price: float,
    eff_max_price: float = 600.0,
) -> bool:
    """DAHC-V1 uniform hard gate across all tiers and goals (never leaks toxic/downtrend items)."""
    p = it.get("best_buy_price")
    if p is None or float(p) < max(0.01, eff_min_price):
        return False
    is_demo = it.get("source") == "demo"
    if not is_demo and float(p) > eff_max_price:
        return False
    if it.get("risk_level") == "high":
        return False
    if not (it.get("predicted_steam_net_7d") or it.get("clearing_net_sell") or it.get("steam_net_sell")):
        return False

    mhn = str(it.get("market_hash_name") or "")
    name_cn = str(it.get("name_cn") or "")
    is_souv, is_bad_w, is_junk, _ = _is_toxic_structure(mhn, name_cn)
    if is_souv or is_bad_w or is_junk:
        return False

    if goal == "instant":
        r_buy = it.get("ratio_buy")
        if r_buy is None or float(r_buy) < 0.40 or float(r_buy) > max_ratio:
            return False
        if int(it.get("tp_depth") or 0) < 100 and not is_demo:
            return False
        return True

    r_safe = it.get("ratio_safe_7d") or it.get("ratio_clearing") or it.get("ratio_sell")
    if r_safe is None or float(r_safe) < 0.40 or float(r_safe) > max_ratio:
        return False

    if is_demo:
        return it.get("liquidity_tier") in ("S", "A", "B")

    if not it.get("dahc_history_ready"):
        return False

    tier = it.get("liquidity_tier", "D")
    doi = it.get("turnover_days_doi")
    if goal == "fast":
        return tier == "S" or (tier == "A" and (doi is None or float(doi) <= 6.0))
    if goal == "cheap":
        return tier in ("S", "A", "B")
    return tier in ("S", "A")


_passes_v3_gates = _passes_dahc_gates
_passes_v21_gates = _passes_dahc_gates


def build_market_thermometer(
    scored_items: list[dict[str, Any]],
    macro_raw: str | dict[str, Any] = "",
    eff_min_price: float = 12.0,
    eff_max_price: float = 600.0,
) -> dict[str, Any]:
    """Summarize macro CS2 market health and today's lowest genuinely safe achievable ratio."""
    macro: dict[str, Any] = {}
    if isinstance(macro_raw, dict):
        macro = macro_raw
    elif isinstance(macro_raw, str) and macro_raw.strip():
        try:
            macro = json.loads(macro_raw)
        except Exception:
            macro = {}

    chg_7d = macro.get("chg_7d_pct")
    chg_1d = macro.get("chg_1d_pct")
    if chg_7d is not None and float(chg_7d) <= -5.0:
        regime, label = "bear", "系统性普跌预警（建议观望或仅选求购秒出）"
    elif chg_7d is not None and float(chg_7d) >= 5.0:
        regime, label = "choppy", "现金盘走强/特卖期（Steam滞后，安全折数上移）"
    elif chg_1d is not None and float(chg_1d) <= -2.5:
        regime, label = "choppy", "短线波动偏大（收紧防跌安全垫）"
    else:
        regime, label = "normal", "大盘平稳期（硬通货常规操作）"

    safe_ratios = [
        float(it["ratio_safe_7d"])
        for it in scored_items
        if it.get("ratio_safe_7d") is not None
        and _passes_dahc_gates(it, "safe", 0.95, eff_min_price, eff_max_price)
    ]
    instant_ratios = [
        float(it["ratio_buy"])
        for it in scored_items
        if it.get("ratio_buy") is not None
        and _passes_dahc_gates(it, "instant", 0.95, eff_min_price, eff_max_price)
    ]
    best_safe = round(min(safe_ratios), 4) if safe_ratios else None
    best_instant = round(min(instant_ratios), 4) if instant_ratios else None
    safe_total_88 = sum(
        1 for it in scored_items if _passes_dahc_gates(it, "safe", 0.88, eff_min_price, eff_max_price)
    )
    return {
        "regime": regime,
        "label": label,
        "broad_index": macro.get("broad_index"),
        "chg_1d_pct": chg_1d,
        "chg_7d_pct": chg_7d,
        "csqaq_index": macro.get("csqaq_index"),
        "breadth_7d_pct": macro.get("breadth_7d_pct"),
        "greedy_score": macro.get("greedy_score"),
        "greedy_label": macro.get("greedy_label") or "",
        "best_safe_ratio": best_safe,
        "best_safe_zhe": round(best_safe * 10.0, 2) if best_safe else None,
        "best_instant_ratio": best_instant,
        "best_instant_zhe": round(best_instant * 10.0, 2) if best_instant else None,
        "safe_total_count": safe_total_88,
    }


def build_smart_picks(
    scored_items: list[dict[str, Any]],
    budget: float = 500.0,
    goal: str = "safe",
    limit: int = 9,
    max_ratio: float = 0.80,
    min_unit_price: float = 12.0,
    include_cheap_cases: bool = False,
    macro_raw: str | dict[str, Any] = "",
) -> dict[str, Any]:
    """Build DAHC-V1 dual-track smart picks, safe near-miss preview, basket plan & market thermometer."""
    budget = max(1.0, float(budget or 500.0))
    eff_min_price = min(min_unit_price, 5.0) if include_cheap_cases else min_unit_price
    eff_max_price = 900.0 if budget >= 2000.0 else 600.0

    viable = [it for it in scored_items if _passes_dahc_gates(it, goal, max_ratio, eff_min_price, eff_max_price)]

    discount_tier_counts = [
        {
            "max_ratio": preset_r,
            "label": preset_label,
            "count": sum(
                1 for it in scored_items if _passes_dahc_gates(it, goal, preset_r, eff_min_price, eff_max_price)
            ),
        }
        for preset_r, preset_label in DISCOUNT_TIER_PRESETS
    ]

    def _sort_rank(it: dict[str, Any]) -> tuple[int, int, float]:
        affordable_rank = 0 if float(it["best_buy_price"]) <= budget else 1
        risk_rank = 0 if it.get("risk_level") == "low" else 1
        tier_bonus = TIER_RANK.get(it.get("liquidity_tier", "D"), 0) * 3.0
        r_safe = float(it.get("ratio_safe_7d") or it.get("ratio_clearing") or it["ratio_sell"])
        if goal == "instant":
            return (affordable_rank, risk_rank, float(it.get("ratio_buy") or 9.0))
        if goal == "cheap":
            return (affordable_rank, risk_rank, r_safe)
        if goal == "fast":
            doi_v = float(it["turnover_days_doi"]) if it.get("turnover_days_doi") is not None else 8.0
            return (affordable_rank, risk_rank, doi_v * 0.015 + r_safe - tier_bonus * 0.005)
        score = float(it.get("total_score") or 0.0)
        return (affordable_rank, risk_rank, -(score + tier_bonus * 0.6) + (r_safe - 0.75) * 90.0)

    viable.sort(key=_sort_rank)
    picks = [_decorate_pick(it, budget) for it in viable[:limit]]

    # Near-miss pool STRICTLY passes every DAHC safety gate — only ratio sits slightly above max_ratio!
    upper_nm = min(0.92, max_ratio + 0.08)
    nm_goal = goal if goal in ("instant", "fast", "cheap") else "safe"
    near_miss_raw = [
        it
        for it in scored_items
        if _passes_dahc_gates(it, nm_goal, upper_nm, eff_min_price, eff_max_price)
        and not _passes_dahc_gates(it, nm_goal, max_ratio, eff_min_price, eff_max_price)
    ]
    near_miss_raw.sort(
        key=lambda x: float((x.get("ratio_buy") if goal == "instant" else x.get("ratio_safe_7d")) or 9.0)
    )
    near_miss_picks = [_decorate_pick(it, budget) for it in near_miss_raw[:3]]

    # Diversified basket allocation across 2–4 distinct hard-currency items
    safe_pool = [it for it in viable if float(it["best_buy_price"]) <= budget]
    allocations: list[dict[str, Any]] = []
    remaining = round(budget, 2)
    max_per_item = budget * 0.55 if budget >= 150 and len(safe_pool) >= 2 else budget

    for cand in safe_pool:
        if len(allocations) >= 4 or remaining < max(5.0, eff_min_price):
            break
        unit_p = float(cand["best_buy_price"])
        unit_net = float(cand.get("predicted_steam_net_7d") or cand.get("clearing_net_sell") or cand["steam_net_sell"])
        if unit_p > remaining:
            continue
        cap_budget = min(remaining, max_per_item) if len(allocations) < 3 else remaining
        raw_qty = int(cap_budget // unit_p)
        if raw_qty <= 0:
            raw_qty = 1 if unit_p <= remaining else 0
        qty = min(raw_qty, int(cand.get("max_safe_qty") or 30))
        if qty <= 0:
            continue
        cost = round(unit_p * qty, 2)
        net = round(unit_net * qty, 2)
        remaining = round(remaining - cost, 2)
        allocations.append(
            {
                "market_hash_name": cand["market_hash_name"],
                "name_cn": cand["name_cn"],
                "platform": cand["best_platform"],
                "platform_label": cand["best_platform_label"],
                "liquidity_tier": cand.get("liquidity_tier", "A"),
                "turnover_days_doi": cand.get("turnover_days_doi"),
                "unit_price": unit_p,
                "qty": qty,
                "cost": cost,
                "est_steam_net": net,
                "ratio_sell": cand["ratio_sell"],
                "ratio_safe_7d": cand.get("ratio_safe_7d") or cand["ratio_sell"],
                "ratio_clearing": cand.get("ratio_clearing") or cand["ratio_sell"],
                "link": (cand.get("links") or {}).get(cand.get("best_platform") or "uuyp"),
            }
        )

    total_cost = round(sum(a["cost"] for a in allocations), 2)
    est_steam_net = round(sum(a["est_steam_net"] for a in allocations), 2)
    est_savings = round(max(0.0, est_steam_net - total_cost), 2)
    eff_ratio = round(total_cost / est_steam_net, 4) if est_steam_net > 0 else None

    thermometer = build_market_thermometer(scored_items, macro_raw, eff_min_price, eff_max_price)

    return {
        "budget": round(budget, 2),
        "goal": goal,
        "max_ratio": round(max_ratio, 4),
        "include_cheap_cases": include_cheap_cases,
        "algorithm_version": "DAHC-V1",
        "market_thermometer": thermometer,
        "discount_tier_counts": discount_tier_counts,
        "picks": picks,
        "near_miss_picks": near_miss_picks,
        "budget_plan": {
            "allocations": allocations,
            "total_cost": total_cost,
            "remaining_budget": remaining,
            "est_steam_net": est_steam_net,
            "est_savings": est_savings,
            "effective_ratio": eff_ratio,
            "effective_zhe": round(eff_ratio * 10.0, 2) if eff_ratio else None,
        },
    }
