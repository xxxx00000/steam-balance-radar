"""DAHC-V1 dual-anchor pricing, listing guidance, regime & thermometer (pure)."""

from __future__ import annotations

from collections import defaultdict
import json
import statistics
from typing import Any

from app.domain.risk import _is_toxic_structure, _quantile, clamp
from app.domain.steam_fee import calc_steam_net_proceeds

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



def build_market_thermometer(
    scored_items: list[dict[str, Any]],
    macro_raw: str | dict[str, Any] = "",
    eff_min_price: float = 12.0,
    eff_max_price: float = 600.0,
) -> dict[str, Any]:
    """Summarize macro CS2 market health and today's lowest genuinely safe achievable ratio."""
    from app.domain.recommendation import _passes_dahc_gates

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

