"""DAHC-V1 scoring, gating, budget allocation, and smart-pick advice (pure)."""

from __future__ import annotations

import math
from typing import Any

from app.domain.pricing import (
    _calc_ratio_score,
    build_market_thermometer,
    compute_clearing_sell_price,
    compute_listing_guidance,
    latest_market_regime,
)
from app.domain.risk import (
    HIGH_RISK_TAGS,
    PLATFORM_LABELS,
    TIER_RANK,
    _extract_series,
    _is_c5_stale,
    _is_toxic_structure,
    _is_valid_fresh_bid,
    _max_drawdown_pct,
    _quantile,
    _select_buy_platform,
    calc_cv,
    clamp,
    linear_regression_stats,
)
from app.domain.steam_fee import build_platform_links, calc_knife_ratio, calc_steam_net_proceeds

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
        if raw_clearing and raw_clearing > 0 and not (steam_avg_7d and steam_avg_7d > 0 and has_independent_low) and (valid_bid or not is_demo):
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
        if min(s14) > 0 and (max(s14) - min(s14)) / min(s14) > 0.15 and (max_1d_jump_14d >= 0.11 or cv_14d > 0.055):
            saw_tooth_14d = True
    if (has_short_history and (cv_14d > cv_limit or (cv_30d > 0.085 and cv_14d > 0.05))) or saw_tooth_14d:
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
