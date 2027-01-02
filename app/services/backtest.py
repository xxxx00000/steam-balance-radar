"""7-day paper-trading test cases & 30-day rolling 7-day historical backtest engine."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import hashlib
import heapq
import statistics
from typing import Any

from app import db
from app.providers.manager import enrich_item_history_only
from app.providers.steam_market import fetch_price_overview
from app.services.scoring import (
    GOAL_TO_STRATEGY,
    _passes_v3_gates,
    _plain_advice_text,
    build_smart_picks,
    compute_clearing_sell_price,
    compute_market_regime_series,
    latest_market_regime,
    score_item,
)
from app.services.steam_fee import calc_knife_ratio, calc_steam_net_proceeds


def _parse_iso(ts: str | None) -> datetime:
    if not ts:
        return datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return datetime.now(timezone.utc)


from app.domain.backtest_engine import (
    _is_polluted_volume,
    _summarize_cohort,
    evaluate_case_outcome,
    run_historical_backtest_pure,
)

def _snapshot_clearing_price(snap: dict[str, Any] | None) -> float | None:
    """Compute realistic clearing sell price from a DB snapshot row."""
    if not snap or not snap.get("steam_sell_price"):
        return None
    steam_sell = float(snap["steam_sell_price"])
    steam_buy = float(snap["steam_buy_price"]) if snap.get("steam_buy_price") else None
    tp_depth = (
        int(snap.get("uuyp_sell_num") or 0)
        + int(snap.get("buff_sell_num") or 0)
        + int(snap.get("c5_sell_num") or 0)
    )
    steam_sell_num = int(snap["steam_sell_num"]) if snap.get("steam_sell_num") is not None else None
    median_p = float(snap["steam_median_price"]) if snap.get("steam_median_price") else None
    return compute_clearing_sell_price(
        steam_sell=steam_sell,
        steam_buy=steam_buy,
        tp_depth=tp_depth if tp_depth > 0 else None,
        steam_sell_num=steam_sell_num,
        steam_median_price=median_p,
    ) or steam_sell


def _case_target_max_ratio(case: dict[str, Any]) -> float:
    """Resolve the target discount threshold recorded when a test case was captured."""
    raw = case.get("target_max_ratio")
    if raw is not None:
        try:
            val = float(raw)
            if 0.40 <= val <= 1.0:
                return round(val, 4)
        except (TypeError, ValueError):
            pass
    pred = case.get("predicted_ratio")
    if pred is not None:
        try:
            pred_f = float(pred)
            if pred_f > 0.75:
                return round(min(0.95, pred_f + 0.01), 2)
        except (TypeError, ValueError):
            pass
    return 0.75






def create_single_test_case(
    market_hash_name: str,
    buy_platform: str | None = None,
    buy_price: float | None = None,
    quantity: int = 1,
    hold_days: int = 7,
    goal: str = "safe",
    max_ratio: float = 0.78,
    note: str = "",
) -> dict[str, Any]:
    """Create a 7-day validation test case using V3 clearing-price prediction & target tier."""
    row = db.fetch_item_detail(market_hash_name)
    if row is None:
        raise ValueError(f"未找到饰品: {market_hash_name}")

    candles = db.fetch_item_candles(market_hash_name, days=60)
    strategy = GOAL_TO_STRATEGY.get(goal, "balanced")
    scored = score_item(row, row, candles, strategy=strategy, platform_filter=buy_platform or "best")

    plat = buy_platform or scored.get("best_platform") or "uuyp"
    unit_buy = buy_price or scored.get("best_buy_price") or scored.get("clearing_sell_price") or scored.get("steam_sell_price")
    if not unit_buy or unit_buy <= 0:
        raise ValueError(f"饰品 {market_hash_name} 缺少有效买入价格")

    target_steam = scored.get("predicted_steam_sell_7d") or scored.get("clearing_sell_price") or scored.get("steam_sell_price")
    target_net = scored.get("predicted_steam_net_7d") or scored.get("clearing_net_sell") or scored.get("steam_net_sell")
    pred_ratio = calc_knife_ratio(float(unit_buy), target_steam) if target_steam else (scored.get("ratio_clearing") or scored.get("ratio_sell"))
    verdict, _, _ = _plain_advice_text(scored)

    now = datetime.now(timezone.utc).replace(microsecond=0)
    settle_dt = now + timedelta(days=max(0, int(hold_days)))

    return db.create_test_case(
        {
            "market_hash_name": market_hash_name,
            "name_cn": scored["name_cn"],
            "buy_platform": plat,
            "buy_price": round(float(unit_buy), 2),
            "quantity": max(1, int(quantity)),
            "target_steam_price": target_steam,
            "target_steam_net": target_net,
            "predicted_ratio": pred_ratio,
            "predicted_score": scored.get("total_score"),
            "predicted_verdict": verdict,
            "strategy_goal": goal,
            "target_max_ratio": round(float(max_ratio), 4),
            "hold_days": max(0, int(hold_days)),
            "created_at": now.isoformat(),
            "settle_at": settle_dt.isoformat(),
            "note": note,
        }
    )


def capture_top_recommendations_as_cases(
    top_n: int = 3,
    budget: float = 500.0,
    goal: str = "safe",
    platform: str = "best",
    hold_days: int = 7,
    max_ratio: float = 0.75,
    note: str = "",
) -> list[dict[str, Any]]:
    """Snapshot qualifying TOP N recommended items (<= max_ratio) into 7-day validation test cases."""
    strategy = GOAL_TO_STRATEGY.get(goal, "balanced")
    rows = db.fetch_all_items_with_snapshots()
    candles_map = db.fetch_candles_grouped(days=60)
    mkt_regime = latest_market_regime(candles_map)
    scored = [
        score_item(r, r, candles_map.get(r["market_hash_name"], []), strategy=strategy, platform_filter=platform, market_regime=mkt_regime)
        for r in rows
    ]
    smart = build_smart_picks(
        scored,
        budget=budget,
        goal=goal,
        limit=max(1, min(10, top_n)),
        max_ratio=max_ratio,
    )
    created: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc).replace(microsecond=0)
    settle_dt = now + timedelta(days=max(0, int(hold_days)))

    for pick in smart["picks"][:top_n]:
        target_steam = pick.get("predicted_steam_sell_7d") or pick.get("steam_sell_price")
        target_net = pick.get("predicted_steam_net_7d") or pick.get("steam_net_sell")
        pred_ratio = pick.get("predicted_ratio_7d") or pick.get("ratio_sell")
        case = db.create_test_case(
            {
                "market_hash_name": pick["market_hash_name"],
                "name_cn": pick["name_cn"],
                "buy_platform": pick.get("best_platform") or "uuyp",
                "buy_price": pick["best_buy_price"],
                "quantity": 1,
                "target_steam_price": target_steam,
                "target_steam_net": target_net,
                "predicted_ratio": pred_ratio,
                "predicted_score": pick.get("total_score"),
                "predicted_verdict": pick.get("verdict") or "",
                "strategy_goal": goal,
                "target_max_ratio": round(float(max_ratio), 4),
                "hold_days": max(0, int(hold_days)),
                "created_at": now.isoformat(),
                "settle_at": settle_dt.isoformat(),
                "note": note or f"自动收录 <= {max_ratio:.2f} 推荐 ({goal})",
            }
        )
        created.append(case)
    return created


async def settle_test_case(
    case_id: int,
    actual_steam_price: float | None = None,
    verify_live_steam: bool = True,
) -> dict[str, Any] | None:
    """Settle a test case using explicit price, live Steam overview, or latest DB snapshot."""
    case = db.get_test_case(case_id)
    if case is None:
        return None

    exit_price = actual_steam_price
    settle_source = "manual"

    if exit_price is None and verify_live_steam:
        overview = await fetch_price_overview(case["market_hash_name"])
        if overview.get("ok") and overview.get("lowest_price"):
            lowest_p = float(overview["lowest_price"])
            median_p = float(overview["median_price"]) if overview.get("median_price") else None
            exit_price = min(lowest_p, median_p) if (median_p and median_p > 0) else lowest_p
            settle_source = "steam_live"
            db.update_snapshot_steam_price(
                case["market_hash_name"],
                lowest_p,
                overview.get("volume"),
                steam_median_price=median_p,
            )
        else:
            sdt_key = db.get_setting("steamdt_api_key", "").strip()
            if sdt_key:
                from app.providers.steamdt import SteamDTProvider
                try:
                    sdt = SteamDTProvider(sdt_key)
                    q = await sdt.fetch_single_quote(case["market_hash_name"])
                    avg_m = await sdt.fetch_avg_prices_parsed(case["market_hash_name"])
                    if q and q.steam_sell_price:
                        a7 = avg_m.get("steam_avg_7d")
                        exit_price = min(q.steam_sell_price, a7) if (a7 and a7 > 0) else q.steam_sell_price
                        settle_source = "steamdt_live"
                except Exception:
                    pass

    if exit_price is None:
        detail = db.fetch_item_detail(case["market_hash_name"])
        clearing_p = _snapshot_clearing_price(detail)
        if clearing_p:
            exit_price = clearing_p
            settle_source = detail.get("source") or "snapshot"

    if exit_price is None or exit_price <= 0:
        raise ValueError(f"无法获取 {case['name_cn']} 的当前 Steam 价格进行结算")

    outcome = evaluate_case_outcome(
        buy_price=float(case["buy_price"]),
        predicted_ratio=case.get("predicted_ratio"),
        actual_steam_price=exit_price,
        target_steam_price=case.get("target_steam_price"),
        max_success_ratio=_case_target_max_ratio(case),
    )
    updated = db.update_test_case(
        case_id,
        {
            "status": "settled",
            "actual_steam_sell_price": outcome["actual_steam_sell_price"],
            "actual_steam_net": outcome["actual_steam_net"],
            "actual_ratio": outcome["actual_ratio"],
            "ratio_drift": outcome["ratio_drift"],
            "is_success": 1 if outcome["is_success"] else 0,
            "settled_at": db.utc_now_iso(),
            "settle_source": settle_source,
        },
    )
    return updated


async def settle_due_test_cases(verify_live_steam: bool = True) -> list[dict[str, Any]]:
    """Automatically settle all pending test cases whose settle_at <= now."""
    now = datetime.now(timezone.utc)
    settled: list[dict[str, Any]] = []
    for case in db.list_test_cases():
        if case.get("status") != "pending":
            continue
        settle_dt = _parse_iso(case.get("settle_at"))
        if now >= settle_dt:
            try:
                res = await settle_test_case(case["id"], verify_live_steam=verify_live_steam)
                if res:
                    settled.append(res)
            except Exception:
                continue
    return settled


def build_test_cases_view() -> dict[str, Any]:
    """Build enriched test cases list with countdowns, floating preview, and prediction accuracy KPIs."""
    raw_cases = db.list_test_cases()
    snapshots = {r["market_hash_name"]: r for r in db.fetch_all_items_with_snapshots()}
    now = datetime.now(timezone.utc)

    enriched: list[dict[str, Any]] = []
    due_count = 0

    for c in raw_cases:
        created_dt = _parse_iso(c["created_at"])
        settle_dt = _parse_iso(c["settle_at"])
        total_sec = max(1.0, (settle_dt - created_dt).total_seconds())
        elapsed_sec = max(0.0, (now - created_dt).total_seconds())
        rem_sec = max(0.0, (settle_dt - now).total_seconds())
        is_due = c["status"] == "pending" and rem_sec <= 0.0
        if is_due:
            due_count += 1

        snap = snapshots.get(c["market_hash_name"])
        cur_steam = _snapshot_clearing_price(snap)
        case_mr = _case_target_max_ratio(c)
        preview = evaluate_case_outcome(
            buy_price=float(c["buy_price"]),
            predicted_ratio=c.get("predicted_ratio"),
            actual_steam_price=cur_steam,
            target_steam_price=c.get("target_steam_price"),
            max_success_ratio=case_mr,
        )
        settled_err_pct: float | None = None
        if c["status"] == "settled" and c.get("actual_steam_sell_price") and c.get("target_steam_price"):
            settled_err_pct = round(
                ((float(c["actual_steam_sell_price"]) - float(c["target_steam_price"])) / float(c["target_steam_price"])) * 100.0,
                2,
            )

        enriched.append(
            {
                **c,
                "remaining_hours": round(rem_sec / 3600.0, 1),
                "is_due": is_due,
                "progress_pct": round(min(100.0, (elapsed_sec / total_sec) * 100.0), 1),
                "sell_price_error_pct": settled_err_pct,
                "preview_steam_price": preview["actual_steam_sell_price"],
                "preview_steam_net": preview["actual_steam_net"],
                "preview_ratio": preview["actual_ratio"],
                "preview_drift": preview["ratio_drift"],
                "preview_sell_error_pct": preview["sell_price_error_pct"],
                "preview_would_succeed": preview["is_success"],
            }
        )

    settled = [c for c in enriched if c["status"] == "settled"]
    pending = [c for c in enriched if c["status"] == "pending"]
    success_list = [c for c in settled if c.get("is_success")]
    fail_list = [c for c in settled if not c.get("is_success")]

    pred_ratios = [float(c["predicted_ratio"]) for c in settled if c.get("predicted_ratio") is not None]
    act_ratios = [float(c["actual_ratio"]) for c in settled if c.get("actual_ratio") is not None]
    drifts = [float(c["ratio_drift"]) for c in settled if c.get("ratio_drift") is not None]
    abs_errs = [abs(float(c["sell_price_error_pct"])) for c in settled if c.get("sell_price_error_pct") is not None]

    avg_actual_ratio = round(statistics.mean(act_ratios), 4) if act_ratios else None

    return {
        "cases": enriched,
        "summary": {
            "total_cases": len(enriched),
            "pending_count": len(pending),
            "due_count": due_count,
            "settled_count": len(settled),
            "success_count": len(success_list),
            "fail_count": len(fail_list),
            "success_rate_pct": round((len(success_list) / len(settled)) * 100.0, 1) if settled else None,
            "avg_predicted_ratio": round(statistics.mean(pred_ratios), 4) if pred_ratios else None,
            "avg_actual_ratio": avg_actual_ratio,
            "avg_actual_zhe": round(avg_actual_ratio * 10.0, 2) if avg_actual_ratio else None,
            "avg_ratio_drift": round(statistics.mean(drifts), 4) if drifts else None,
            "mae_sell_price_pct": round(statistics.mean(abs_errs), 2) if abs_errs else None,
        },
    }




def run_historical_backtest(
    hold_days: int = 7,
    goal: str = "safe",
    max_success_ratio: float = 0.75,
    max_drift: float = 0.03,
    max_price_drop_pct: float = 5.0,
    cohort_filter: str = "recommended",
    sample_limit: int = 100,
) -> dict[str, Any]:
    """Orchestrate DB load, history progress metadata, and pure rolling backtest simulation."""
    from app.services.scheduler import get_sync_runtime_status

    rows = db.fetch_all_items_with_snapshots()
    candles_map = db.fetch_candles_grouped(days=120)
    settings_now = db.get_all_settings()
    deep_30 = db.count_deep_history_items(min_steam_days=30)
    total_15 = db.count_deep_history_items(min_steam_days=15)
    history_progress = {
        "deep_items_count": deep_30,
        "items_15d_count": total_15,
        "target_items": max(50, min(1000, int(settings_now.get("history_target_items", "300") or 300))),
        "auto_enrich_enabled": settings_now.get("history_auto_enrich", "true") == "true",
        "is_history_enriching": get_sync_runtime_status().get("is_history_enriching", False),
        "last_history_enrich_at": settings_now.get("last_history_enrich_at", ""),
        "last_history_enrich_msg": settings_now.get("last_history_enrich_msg", ""),
    }
    return run_historical_backtest_pure(
        rows=rows,
        candles_map=candles_map,
        hold_days=hold_days,
        goal=goal,
        max_success_ratio=max_success_ratio,
        max_drift=max_drift,
        max_price_drop_pct=max_price_drop_pct,
        cohort_filter=cohort_filter,
        sample_limit=sample_limit,
        history_progress_in=history_progress,
    )


def _round_robin_pick(buckets: dict[tuple[str, str], list[dict[str, Any]]], max_count: int) -> tuple[list[str], set[tuple[str, str]]]:
    """Spread items across categories inside each bucket and round-robin across buckets."""
    ordered_buckets: dict[tuple[str, str], list[str]] = {}
    for b_key, cands in buckets.items():
        by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for c in sorted(cands, key=lambda x: x["vol"], reverse=True):
            by_cat[c["category"]].append(c)
        spread_names: list[str] = []
        cat_keys = sorted(by_cat.keys())
        while cat_keys:
            next_cats = []
            for ck in cat_keys:
                if by_cat[ck]:
                    spread_names.append(by_cat[ck].pop(0)["name"])
                if by_cat[ck]:
                    next_cats.append(ck)
            cat_keys = next_cats
        ordered_buckets[b_key] = spread_names

    selected: list[str] = []
    covered: set[tuple[str, str]] = set()
    bucket_keys = sorted(ordered_buckets.keys())
    while len(selected) < max_count and bucket_keys:
        next_keys = []
        for bk in bucket_keys:
            if len(selected) >= max_count:
                break
            if ordered_buckets[bk]:
                selected.append(ordered_buckets[bk].pop(0))
                covered.add(bk)
            if ordered_buckets[bk]:
                next_keys.append(bk)
        bucket_keys = next_keys
    return selected, covered


async def enrich_history_for_backtest(limit: int = 20) -> dict[str, Any]:
    """Fetch 120-day gap-free OHLC curves prioritizing SteamDT klines + 7d avg, fallback to CSQAQ."""
    csqaq_token = db.get_setting("csqaq_token", "").strip()
    steamdt_key = db.get_setting("steamdt_api_key", "").strip()
    if not csqaq_token and not steamdt_key:
        return {"ok": False, "enriched_count": 0, "message": "未配置 SteamDT API_KEY 或 CSQAQ ApiToken"}

    rows = db.fetch_all_items_with_snapshots()
    candles_map = db.fetch_candles_grouped(days=120)
    cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=7)).replace(microsecond=0).isoformat()

    tier1_buckets: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    tier2_buckets: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for r in rows:
        name = r["market_hash_name"]
        fetched_at = str(r.get("history_90d_fetched_at") or "").strip()
        if fetched_at and fetched_at >= cutoff_iso:
            continue
        item_candles = candles_map.get(name, [])
        has_avg7 = bool(r.get("steam_avg_7d") and float(r["steam_avg_7d"]) > 0)
        has_ohlc = any(c.get("steam_low") is not None and float(c["steam_low"]) > 0 for c in item_candles[-14:])
        if len(item_candles) >= 60 and (not steamdt_key or (has_avg7 and has_ohlc)):
            continue
        if not r.get("steam_sell_price") or float(r["steam_sell_price"]) < 5.0:
            continue
        if not steamdt_key and not r.get("csqaq_good_id"):
            continue
        supply = max(int(r.get("uuyp_sell_num") or 0), int(r.get("buff_sell_num") or 0), int(r.get("c5_sell_num") or 0))
        if supply < 5:
            continue
        buys = [float(p) for p in (r.get("uuyp_sell_price"), r.get("buff_sell_price"), r.get("c5_sell_price")) if p and float(p) > 0]
        if not buys:
            continue
        best_buy = min(buys)
        if best_buy < 5.0 or best_buy > 1500.0:
            continue
        ratio = calc_knife_ratio(best_buy, r["steam_sell_price"])
        if ratio is None or ratio < 0.45 or ratio > 0.95:
            continue

        steam_sell_p = float(r["steam_sell_price"])
        steam_buy_p = float(r.get("steam_buy_price") or 0.0)
        spread_pct = ((steam_sell_p - steam_buy_p) / steam_sell_p * 100.0) if (0 < steam_buy_p <= steam_sell_p) else 99.0
        tp_depth = (
            int(r.get("uuyp_sell_num") or 0)
            + int(r.get("buff_sell_num") or 0)
            + int(r.get("c5_sell_num") or 0)
        )
        price_tier = (
            "5-30"
            if best_buy < 30.0
            else ("30-100" if best_buy < 100.0 else ("100-300" if best_buy < 300.0 else "300+"))
        )
        cand = {
            "name": name,
            "category": r.get("category") or "其他饰品",
            "vol": tp_depth,
        }
        is_souvenir = ("Souvenir" in name) or ("纪念品" in str(r.get("name_cn") or ""))
        is_bad_wear = ("(Battle-Scarred)" in name) or ("(Well-Worn)" in name)
        min_ssn_req = 150 if "(Factory New)" in name else 60
        ssn_val = int(r.get("steam_sell_num") or 0)
        if not is_souvenir and not is_bad_wear and ssn_val >= min_ssn_req and tp_depth >= 60 and spread_pct <= 15.0 and ratio <= 0.85:
            ratio_tier = "actionable<=0.78" if ratio <= 0.78 else "control<=0.85"
            tier1_buckets[(price_tier, ratio_tier)].append(cand)
        else:
            tier2_buckets[(price_tier, "fallback")].append(cand)

    selected, covered_buckets = _round_robin_pick(tier1_buckets, limit)
    if len(selected) < limit:
        extra, extra_buckets = _round_robin_pick(tier2_buckets, limit - len(selected))
        selected.extend(extra)
        covered_buckets |= extra_buckets

    enriched = 0
    enriched_names: list[str] = []
    for name in selected:
        try:
            ok = await enrich_item_history_only(name, days=90)
            if ok:
                enriched += 1
                enriched_names.append(name)
        except Exception:
            continue

    total_history_items = db.count_deep_history_items(min_steam_days=15)
    deep_history_items = db.count_deep_history_items(min_steam_days=30)
    return {
        "ok": True,
        "enriched_count": enriched,
        "attempted_count": len(selected),
        "enriched_items": enriched_names,
        "total_history_items": total_history_items,
        "deep_history_items": deep_history_items,
        "buckets_covered": len(covered_buckets),
        "message": (
            f"已按分层新拉取 {enriched} 件真实 90 日曲线"
            f"（深度 ≥30天 {deep_history_items} 件 · ≥15天 {total_history_items} 件）"
        ),
    }
