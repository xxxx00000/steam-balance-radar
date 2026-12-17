"""Trend analysis, volatility (CV), multi-factor scoring, and strict <=0.75 smart-pick engine."""

from __future__ import annotations

import math
import statistics
from typing import Any

from app.services.steam_fee import build_platform_links, calc_knife_ratio, calc_steam_net_proceeds

STRATEGY_WEIGHTS: dict[str, dict[str, float]] = {
    "balanced": {"ratio": 0.38, "stability": 0.28, "trend": 0.20, "liquidity": 0.14},
    "max_discount": {"ratio": 0.56, "stability": 0.19, "trend": 0.15, "liquidity": 0.10},
    "fast_liquid": {"ratio": 0.34, "stability": 0.24, "trend": 0.14, "liquidity": 0.28},
}

GOAL_TO_STRATEGY: dict[str, str] = {
    "safe": "balanced",
    "cheap": "max_discount",
    "fast": "fast_liquid",
}

PLATFORM_LABELS: dict[str, str] = {
    "uuyp": "悠悠有品",
    "eco": "ECO",
    "buff": "BUFF",
    "c5": "C5",
}


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    """Clamp numeric score into [low, high]."""
    return max(low, min(high, value))


def calc_cv(values: list[float]) -> float:
    """Compute coefficient of variation (stdev / mean) safely."""
    clean = [float(v) for v in values if v is not None and v > 0]
    if len(clean) < 2:
        return 0.0
    mean = statistics.mean(clean)
    if mean <= 0:
        return 0.0
    stdev = statistics.pstdev(clean)
    return round(stdev / mean, 4)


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
    r_squared = max(0.0, min(1.0, r * r))
    slope_pct_per_day = (slope / mean_y) * 100.0
    return round(slope_pct_per_day, 4), round(r_squared, 4)


def _select_buy_platform(
    snapshot: dict[str, Any],
    platform_filter: str,
) -> tuple[str | None, float | None, dict[str, float | None]]:
    platform_prices = {
        "uuyp": snapshot.get("uuyp_sell_price"),
        "eco": snapshot.get("eco_sell_price"),
        "buff": snapshot.get("buff_sell_price"),
        "c5": snapshot.get("c5_sell_price"),
    }
    valid = {
        k: float(v)
        for k, v in platform_prices.items()
        if v is not None and float(v) > 0
    }
    if platform_filter in ("uuyp", "eco", "buff", "c5"):
        price = valid.get(platform_filter)
        return (platform_filter if price is not None else None), price, platform_prices

    if not valid:
        return None, None, platform_prices
    best_plat = min(valid, key=lambda k: valid[k])
    return best_plat, valid[best_plat], platform_prices


def _calc_ratio_score(ratio_sell: float | None, ratio_buy: float | None) -> float:
    """Reward <=0.75 strongly and steep-penalize >0.75."""
    if ratio_sell is None:
        return 0.0
    if ratio_sell <= 0.65:
        score = 100.0
    elif ratio_sell <= 0.75:
        # 0.65 -> 100, 0.75 -> 70
        score = 100.0 - ((ratio_sell - 0.65) / 0.10) * 30.0
    elif ratio_sell <= 0.85:
        # 0.75 -> 70, 0.85 -> 15
        score = 70.0 - ((ratio_sell - 0.75) / 0.10) * 55.0
    else:
        # 0.85 -> 15, 0.90 -> 0
        score = 15.0 - ((ratio_sell - 0.85) / 0.05) * 15.0

    score = clamp(score)
    if ratio_buy is not None and ratio_buy <= 0.78:
        score = clamp(score + 5.0)
    return score


def _estimate_conservative_7d_sell(
    steam_sell: float | None,
    steam_buy: float | None,
    ma_30d: float | None,
    median_14d: float | None,
    cv_14d: float,
    slope_pct_per_day: float,
    has_history: bool,
    spread_pct: float | None,
) -> float | None:
    """Anchor 7-day target sell price conservatively using undercut, median/MA, volatility, trend, and spread."""
    if not steam_sell or steam_sell <= 0:
        return None
    est = steam_sell * 0.98

    anchors = [v for v in (ma_30d, median_14d) if v and v > 0]
    if has_history and anchors:
        anchor = min(anchors)
        if steam_sell > anchor * 1.02:
            est = min(est, (steam_sell * 0.50 + anchor * 0.50) * 0.99)

    if has_history and cv_14d > 0.02:
        vol_haircut = min(0.05, (cv_14d - 0.02) * 0.60)
        est *= max(0.94, 1.0 - vol_haircut)

    if has_history and slope_pct_per_day < -0.20:
        trend_haircut = min(0.04, abs(slope_pct_per_day) * 0.025)
        est *= max(0.95, 1.0 - trend_haircut)

    if spread_pct is not None and spread_pct > 24.0 and steam_buy and steam_buy > 0:
        spread_haircut = min(0.04, (spread_pct - 24.0) * 0.002)
        est *= 1.0 - spread_haircut

    return round(est, 2)


def score_item(
    item: dict[str, Any],
    snapshot: dict[str, Any],
    candles: list[dict[str, Any]],
    strategy: str = "balanced",
    platform_filter: str = "best",
) -> dict[str, Any]:
    """Evaluate arbitrage ratio, conservative 7d sell prediction, stability, trend, liquidity, and risks."""
    weights = STRATEGY_WEIGHTS.get(strategy, STRATEGY_WEIGHTS["balanced"])
    market_hash_name = item["market_hash_name"]
    name_cn = item.get("name_cn") or market_hash_name

    best_platform, best_buy_price, platform_prices = _select_buy_platform(snapshot, platform_filter)
    steam_sell = float(snapshot["steam_sell_price"]) if snapshot.get("steam_sell_price") else None
    steam_buy = float(snapshot["steam_buy_price"]) if snapshot.get("steam_buy_price") else None

    raw_steam_vol = int(snapshot.get("steam_volume_24h") or 0)
    steam_buy_num = int(snapshot.get("steam_buy_num") or 0)
    uuyp_num = int(snapshot.get("uuyp_sell_num") or 0)
    buff_num = int(snapshot.get("buff_sell_num") or 0)
    c5_num = int(snapshot.get("c5_sell_num") or 0)
    effective_liquidity = max(
        raw_steam_vol,
        steam_buy_num,
        min(350, (uuyp_num + buff_num + c5_num) // 10),
    )

    steam_net_sell = calc_steam_net_proceeds(steam_sell)["net_proceeds"] if steam_sell else None
    steam_net_buy = calc_steam_net_proceeds(steam_buy)["net_proceeds"] if steam_buy else None

    ratio_sell = calc_knife_ratio(best_buy_price, steam_sell)
    ratio_buy = calc_knife_ratio(best_buy_price, steam_buy)

    ratio_by_platform = {
        plat: calc_knife_ratio(price, steam_sell)
        for plat, price in platform_prices.items()
    }

    spread_pct: float | None = None
    if steam_sell and steam_buy and steam_sell > 0:
        spread_pct = round(((steam_sell - steam_buy) / steam_sell) * 100.0, 2)

    steam_series = [
        float(c["steam_price"])
        for c in candles
        if c.get("steam_price") is not None and float(c["steam_price"]) > 0
    ]
    if not steam_series and steam_sell:
        steam_series = [steam_sell]

    has_history = len(steam_series) >= 5
    has_short_history = len(steam_series) >= 3
    cv_30d = calc_cv(steam_series[-30:])
    cv_14d = calc_cv(steam_series[-14:])
    slope_pct_per_day, r_squared = linear_regression_stats(steam_series[-30:])

    ma_30d = round(statistics.mean(steam_series[-30:]), 2) if steam_series else steam_sell
    median_14d = round(statistics.median(steam_series[-14:]), 2) if steam_series else steam_sell
    latest_price = steam_sell or (steam_series[-1] if steam_series else 0.0)

    price_percentile_30d = 50.0
    z_score_30d = 0.0
    if len(steam_series) >= 3 and latest_price > 0:
        p_min = min(steam_series[-30:])
        p_max = max(steam_series[-30:])
        if p_max > p_min:
            price_percentile_30d = round(clamp(((latest_price - p_min) / (p_max - p_min)) * 100.0), 1)
        stdev_30 = statistics.pstdev(steam_series[-30:])
        if stdev_30 > 1e-9 and ma_30d:
            z_score_30d = round((latest_price - ma_30d) / stdev_30, 2)

    change_1d_pct = 0.0
    if len(steam_series) >= 2 and steam_series[-2] > 0 and latest_price > 0:
        change_1d_pct = round(((latest_price - steam_series[-2]) / steam_series[-2]) * 100.0, 2)
    elif snapshot.get("change_1d_hint") is not None:
        change_1d_pct = float(snapshot["change_1d_hint"])

    change_7d_pct = 0.0
    if len(steam_series) >= 5 and steam_series[max(0, len(steam_series) - 8)] > 0 and latest_price > 0:
        ref_7d_idx = -8 if len(steam_series) >= 8 else 0
        change_7d_pct = round(((latest_price - steam_series[ref_7d_idx]) / steam_series[ref_7d_idx]) * 100.0, 2)
    elif snapshot.get("change_7d_hint") is not None:
        change_7d_pct = float(snapshot["change_7d_hint"])

    predicted_steam_sell_7d = _estimate_conservative_7d_sell(
        steam_sell=steam_sell,
        steam_buy=steam_buy,
        ma_30d=ma_30d,
        median_14d=median_14d,
        cv_14d=cv_14d,
        slope_pct_per_day=slope_pct_per_day,
        has_history=has_history,
        spread_pct=spread_pct,
    )
    predicted_steam_net_7d = (
        calc_steam_net_proceeds(predicted_steam_sell_7d)["net_proceeds"]
        if predicted_steam_sell_7d
        else None
    )
    predicted_ratio_7d = calc_knife_ratio(best_buy_price, predicted_steam_sell_7d)

    # 1. Ratio Score (0..100)
    ratio_score = _calc_ratio_score(ratio_sell, ratio_buy)

    # 2. Stability Score (0..100)
    if has_history:
        stability_score = clamp((0.14 - max(cv_14d, cv_30d * 0.85)) / 0.125 * 100.0)
    else:
        stability_score = 72.0
    if spread_pct is not None and spread_pct > 15.0:
        stability_score = clamp(stability_score - min(22.0, (spread_pct - 15.0) * 0.8))

    # 3. Trend Score (0..100)
    trend_score = 64.0
    if has_history:
        if 0.05 <= slope_pct_per_day <= 0.8:
            trend_score += 18.0 * (0.5 + 0.5 * r_squared)
        elif slope_pct_per_day > 0.8:
            trend_score += 6.0 - min(18.0, (slope_pct_per_day - 0.8) * 10.0)
        elif slope_pct_per_day < -0.35:
            trend_score -= min(48.0, abs(slope_pct_per_day) * 36.0 * (0.4 + 0.6 * r_squared))
        else:
            trend_score += 8.0

        if 10.0 <= price_percentile_30d <= 45.0:
            trend_score += 14.0
        elif price_percentile_30d < 10.0:
            trend_score += 6.0 if slope_pct_per_day >= -0.35 else -6.0
        elif price_percentile_30d > 85.0:
            trend_score -= 16.0
    elif change_7d_pct < -8.0:
        trend_score -= min(25.0, abs(change_7d_pct) * 1.4)
    elif -3.0 <= change_7d_pct <= 5.0:
        trend_score += 8.0
    trend_score = clamp(trend_score)

    # 4. Liquidity Score (0..100)
    if effective_liquidity <= 0:
        liquidity_score = 0.0
    else:
        vol_score = clamp((math.log10(effective_liquidity + 1) / math.log10(600.0)) * 100.0)
        if spread_pct is not None and spread_pct > 12.0:
            vol_score = clamp(vol_score - min(25.0, (spread_pct - 12.0) * 1.1))
        liquidity_score = vol_score

    total_score = round(
        ratio_score * weights["ratio"]
        + stability_score * weights["stability"]
        + trend_score * weights["trend"]
        + liquidity_score * weights["liquidity"],
        1,
    )

    risk_tags: list[str] = []
    positive_tags: list[str] = []

    is_ultra_cheap = bool(steam_sell and steam_sell < 3.0)
    vol_cv_limit = 0.14 if is_ultra_cheap else 0.095
    if has_short_history and (cv_14d > vol_cv_limit or cv_30d > (vol_cv_limit + 0.02)):
        risk_tags.append("高波动风险")
    elif has_history and cv_14d <= 0.03 and cv_30d <= 0.035:
        positive_tags.append("低波稳健")

    if (len(steam_series) >= 2 and abs(change_1d_pct) >= 8.0) or (
        has_short_history and change_1d_pct >= 6.0 and price_percentile_30d >= 85.0
    ):
        risk_tags.append("单日异动风险")

    if (
        has_history
        and (
            (slope_pct_per_day <= -0.45 and r_squared >= 0.15)
            or (slope_pct_per_day <= -0.35 and r_squared >= 0.35)
        )
    ) or (not has_history and change_7d_pct < -10.0):
        risk_tags.append("持续阴跌")

    is_souvenir = market_hash_name.startswith("Souvenir ") or "纪念品" in name_cn
    if is_souvenir:
        risk_tags.append("纪念品冷门风险")

    if has_history and (price_percentile_30d >= 85.0 or z_score_30d >= 1.5):
        risk_tags.append("高位偏贵")
    elif has_history and price_percentile_30d <= 35.0 and slope_pct_per_day >= -0.35:
        positive_tags.append("历史低位")

    if spread_pct is not None and spread_pct > 24.0:
        risk_tags.append("买卖价差大")

    if effective_liquidity < 25:
        risk_tags.append("低流动性")
    elif effective_liquidity >= 150:
        positive_tags.append("高流动性")

    if ratio_buy is not None and ratio_buy <= 0.78:
        positive_tags.append("秒出友好")

    is_extreme_spread = bool(spread_pct is not None and spread_pct > 35.0)
    if (
        len(risk_tags) >= 2
        or is_extreme_spread
        or any(t in risk_tags for t in ("持续阴跌", "高波动风险", "单日异动风险", "高位偏贵", "纪念品冷门风险"))
    ):
        risk_level = "high"
    elif len(risk_tags) == 1:
        risk_level = "medium"
    else:
        risk_level = "low"

    reasons: list[str] = []
    if best_platform and ratio_sell is not None:
        reasons.append(f"{PLATFORM_LABELS.get(best_platform, best_platform)}买入约 {ratio_sell * 10:.2f} 折")
    if "低波稳健" in positive_tags:
        reasons.append(f"近14日波动率仅 {cv_14d * 100:.1f}%")
    if "历史低位" in positive_tags:
        reasons.append(f"处于近30日 {price_percentile_30d:.0f}% 低位区间")
    if "高流动性" in positive_tags:
        reasons.append("交易活跃易出货")
    if risk_tags:
        reasons.append("需注意: " + "、".join(risk_tags))
    summary = "；".join(reasons) if reasons else "价格数据正常"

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
        "source": snapshot.get("source") or "demo",
        "updated_at": snapshot.get("snapshot_updated_at") or snapshot.get("updated_at"),
        "best_platform": best_platform,
        "best_platform_label": PLATFORM_LABELS.get(best_platform, best_platform) if best_platform else "--",
        "best_buy_price": round(best_buy_price, 2) if best_buy_price is not None else None,
        "uuyp_sell_price": platform_prices["uuyp"],
        "uuyp_buy_price": snapshot.get("uuyp_buy_price"),
        "uuyp_sell_num": snapshot.get("uuyp_sell_num"),
        "eco_sell_price": platform_prices["eco"],
        "eco_sell_num": snapshot.get("eco_sell_num"),
        "buff_sell_price": platform_prices["buff"],
        "buff_sell_num": snapshot.get("buff_sell_num"),
        "c5_sell_price": platform_prices["c5"],
        "c5_sell_num": snapshot.get("c5_sell_num"),
        "steam_sell_price": steam_sell,
        "steam_buy_price": steam_buy,
        "steam_net_sell": steam_net_sell,
        "steam_net_buy": steam_net_buy,
        "predicted_steam_sell_7d": predicted_steam_sell_7d,
        "predicted_steam_net_7d": predicted_steam_net_7d,
        "predicted_ratio_7d": predicted_ratio_7d,
        "steam_volume_24h": effective_liquidity,
        "ratio_sell": ratio_sell,
        "ratio_buy": ratio_buy,
        "ratio_by_platform": ratio_by_platform,
        "spread_pct": spread_pct,
        "cv_14d": cv_14d,
        "cv_30d": cv_30d,
        "slope_pct_per_day": slope_pct_per_day,
        "r_squared": r_squared,
        "ma_30d": ma_30d,
        "price_percentile_30d": price_percentile_30d,
        "z_score_30d": z_score_30d,
        "change_1d_pct": change_1d_pct,
        "change_7d_pct": change_7d_pct,
        "has_history": has_history,
        "sub_scores": {
            "ratio": round(ratio_score, 1),
            "stability": round(stability_score, 1),
            "trend": round(trend_score, 1),
            "liquidity": round(liquidity_score, 1),
        },
        "total_score": total_score,
        "risk_tags": risk_tags,
        "positive_tags": positive_tags,
        "risk_level": risk_level,
        "summary": summary,
        "links": build_platform_links(
            market_hash_name,
            name_cn,
            uuyp_id=item.get("uuyp_id"),
            buff_id=item.get("buff_id"),
            c5_id=item.get("c5_id"),
        ),
    }


def _plain_advice_text(it: dict[str, Any]) -> tuple[str, str, str]:
    """Return (verdict, verdict_level, plain_chinese_advice) strictly calibrated to <=0.75."""
    risk = it.get("risk_level", "medium")
    ratio = it.get("ratio_sell")
    plat = it.get("best_platform_label", "第三方平台")
    buy_p = it.get("best_buy_price") or 0.0
    net_p = it.get("predicted_steam_net_7d") or it.get("steam_net_sell") or 0.0
    zhe = round(ratio * 10, 2) if ratio else 0.0

    if risk == "high":
        verdict = "高风险慎买"
        verdict_level = "risk"
        reasons = "、".join(it.get("risk_tags") or ["价格波动较大"])
        advice = f"虽然表面约 {zhe:.2f} 折，但存在「{reasons}」，7天冷却期间容易跌价亏差价，新手建议避开。"
        return verdict, verdict_level, advice

    if ratio is not None and ratio <= 0.72 and risk == "low" and it.get("total_score", 0) >= 70:
        verdict = "极品划算"
        verdict_level = "best"
    elif ratio is not None and ratio <= 0.75:
        verdict = "强烈推荐"
        verdict_level = "best"
    elif ratio is not None and ratio <= 0.78:
        verdict = "稳妥备选"
        verdict_level = "good"
    else:
        verdict = "折扣偏高不推"
        verdict_level = "warn"

    parts = [f"去「{plat}」花 ¥{buy_p:.2f} 买，7天后保守预计 Steam 到账 ¥{net_p:.2f}（约 {zhe:.2f} 折）"]
    if "低波稳健" in (it.get("positive_tags") or []):
        parts.append("近期价格很稳不易亏折")
    if "历史低位" in (it.get("positive_tags") or []):
        parts.append("当前处于近30日低位")
    if "高流动性" in (it.get("positive_tags") or []) or "秒出友好" in (it.get("positive_tags") or []):
        parts.append("求购充足好出货")
    if it.get("risk_tags"):
        parts.append(f"注意{'、'.join(it['risk_tags'])}")
    return verdict, verdict_level, "，".join(parts) + "。"


def _decorate_pick(it: dict[str, Any], budget: float) -> dict[str, Any]:
    buy_p = float(it["best_buy_price"])
    net_p = float(it.get("predicted_steam_net_7d") or it["steam_net_sell"])
    quick_net = float(it.get("steam_net_buy") or net_p * 0.92)
    qty = max(1, int(budget // buy_p)) if buy_p <= budget else 1
    plan_cost = round(buy_p * qty, 2)
    plan_net = round(net_p * qty, 2)
    plan_quick_net = round(quick_net * qty, 2)
    plan_savings = round(max(0.0, plan_net - plan_cost), 2)
    verdict, verdict_level, advice = _plain_advice_text(it)
    return {
        **it,
        "verdict": verdict,
        "verdict_level": verdict_level,
        "plain_advice": advice,
        "discount_zhe": round(float(it["ratio_sell"]) * 10.0, 2),
        "can_afford": buy_p <= budget,
        "recommended_qty": qty,
        "plan_cost": plan_cost,
        "plan_steam_net": plan_net,
        "plan_steam_quick_net": plan_quick_net,
        "plan_savings": plan_savings,
    }


def build_smart_picks(
    scored_items: list[dict[str, Any]],
    budget: float = 500.0,
    goal: str = "safe",
    limit: int = 9,
    max_ratio: float = 0.75,
    min_unit_price: float = 5.0,
    include_cheap_cases: bool = False,
) -> dict[str, Any]:
    """Build strictly <= max_ratio smart-pick cards, near-miss candidates, and budget basket."""
    budget = max(1.0, float(budget or 500.0))
    eff_min_price = 0.0 if include_cheap_cases else min_unit_price

    def _passes_price_floor(it: dict[str, Any]) -> bool:
        p = it.get("best_buy_price")
        if p is None or float(p) <= 0:
            return False
        if float(p) < eff_min_price:
            return False
        return True

    viable = [
        it
        for it in scored_items
        if _passes_price_floor(it)
        and it.get("steam_net_sell")
        and it.get("ratio_sell") is not None
        and 0.42 <= float(it["ratio_sell"]) <= max_ratio
        and (
            goal == "cheap"
            or (
                it.get("risk_level") != "high"
                and float(it.get("predicted_ratio_7d") or it["ratio_sell"]) <= max_ratio
                and float(it.get("total_score") or 0.0) >= 68.0
            )
        )
    ]

    def _sort_rank(it: dict[str, Any]) -> tuple[int, int, float]:
        affordable_rank = 0 if float(it["best_buy_price"]) <= budget else 1
        risk_rank = 0 if it.get("risk_level") == "low" else (1 if it.get("risk_level") == "medium" else 2)
        ratio = float(it["ratio_sell"])
        score = float(it.get("total_score") or 0.0)
        if goal == "cheap":
            return (affordable_rank, 0 if it.get("risk_level") != "high" else 1, ratio)
        if goal == "fast":
            return (affordable_rank, risk_rank, -score + (ratio - 0.70) * 90.0)
        # "safe": heavily prioritize low risk + lower ratio + high stability score
        return (affordable_rank, risk_rank, -score + (ratio - 0.70) * 120.0)

    viable.sort(key=_sort_rank)
    picks = [_decorate_pick(it, budget) for it in viable[:limit]]

    # Near-miss pool (only items slightly above max_ratio so user can inspect if market has no <= 0.75 picks)
    near_miss_raw = [
        it
        for it in scored_items
        if _passes_price_floor(it)
        and it.get("steam_net_sell")
        and it.get("ratio_sell") is not None
        and it.get("risk_level") != "high"
        and max_ratio < float(it["ratio_sell"]) <= min(0.84, max_ratio + 0.05)
    ]
    near_miss_raw.sort(key=lambda x: (float(x["ratio_sell"]), -float(x.get("total_score") or 0.0)))
    near_miss_picks = [_decorate_pick(it, budget) for it in near_miss_raw[:3]]

    # Greedy diversified shopping basket strictly from qualifying <= max_ratio items
    safe_pool = [it for it in viable if it.get("risk_level") != "high" and float(it["best_buy_price"]) <= budget]
    if not safe_pool:
        safe_pool = [it for it in viable if float(it["best_buy_price"]) <= budget]

    allocations: list[dict[str, Any]] = []
    remaining = round(budget, 2)
    max_per_item = budget * 0.65 if budget >= 150 and len(safe_pool) >= 2 else budget

    for cand in safe_pool:
        if len(allocations) >= 3 or remaining < 2.0:
            break
        unit_p = float(cand["best_buy_price"])
        unit_net = float(cand.get("predicted_steam_net_7d") or cand["steam_net_sell"])
        if unit_p > remaining:
            continue
        cap_budget = min(remaining, max_per_item) if len(allocations) < 2 else remaining
        qty = int(cap_budget // unit_p)
        if qty <= 0:
            qty = 1 if unit_p <= remaining else 0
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
                "unit_price": unit_p,
                "qty": qty,
                "cost": cost,
                "est_steam_net": net,
                "ratio_sell": cand["ratio_sell"],
                "link": (cand.get("links") or {}).get(cand.get("best_platform") or "uuyp"),
            }
        )

    total_cost = round(sum(a["cost"] for a in allocations), 2)
    est_steam_net = round(sum(a["est_steam_net"] for a in allocations), 2)
    est_savings = round(max(0.0, est_steam_net - total_cost), 2)
    eff_ratio = round(total_cost / est_steam_net, 4) if est_steam_net > 0 else None

    return {
        "budget": round(budget, 2),
        "goal": goal,
        "max_ratio": round(max_ratio, 4),
        "include_cheap_cases": include_cheap_cases,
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
