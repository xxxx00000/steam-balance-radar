"""7-day paper-trading test cases & 30-day rolling 7-day historical backtest engine."""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

from app import db
from app.providers.manager import enrich_single_item_from_csqaq
from app.providers.steam_market import fetch_price_overview
from app.services.scoring import GOAL_TO_STRATEGY, build_smart_picks, score_item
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


def evaluate_case_outcome(
    buy_price: float,
    predicted_ratio: float | None,
    actual_steam_price: float | None,
    target_steam_price: float | None = None,
    max_success_ratio: float = 0.75,
    max_drift: float = 0.03,
    max_price_drop_pct: float = 5.0,
) -> dict[str, Any]:
    """Compute realized net proceeds, ratio drift, sell-price prediction error %, and pass/fail."""
    if not actual_steam_price or actual_steam_price <= 0 or not buy_price or buy_price <= 0:
        return {
            "actual_steam_sell_price": None,
            "actual_steam_net": None,
            "actual_ratio": None,
            "ratio_drift": None,
            "sell_price_error_pct": None,
            "abs_sell_price_error_pct": None,
            "is_low_slippage": False,
            "is_success": False,
        }

    net = calc_steam_net_proceeds(actual_steam_price)["net_proceeds"]
    actual_ratio = calc_knife_ratio(buy_price, actual_steam_price)
    drift = (
        round(actual_ratio - float(predicted_ratio), 4)
        if (actual_ratio is not None and predicted_ratio is not None)
        else None
    )

    sell_err_pct: float | None = None
    abs_sell_err_pct: float | None = None
    if target_steam_price and target_steam_price > 0:
        sell_err_pct = round(((float(actual_steam_price) - float(target_steam_price)) / float(target_steam_price)) * 100.0, 2)
        abs_sell_err_pct = round(abs(sell_err_pct), 2)

    is_low_slippage = bool(
        (drift is None or drift <= max_drift)
        and (sell_err_pct is None or sell_err_pct >= -max_price_drop_pct)
    )
    success = bool(
        actual_ratio is not None
        and actual_ratio <= max_success_ratio
        and is_low_slippage
    )
    return {
        "actual_steam_sell_price": round(float(actual_steam_price), 2),
        "actual_steam_net": net,
        "actual_ratio": actual_ratio,
        "ratio_drift": drift,
        "sell_price_error_pct": sell_err_pct,
        "abs_sell_price_error_pct": abs_sell_err_pct,
        "is_low_slippage": is_low_slippage,
        "is_success": success,
    }


def create_single_test_case(
    market_hash_name: str,
    buy_platform: str | None = None,
    buy_price: float | None = None,
    quantity: int = 1,
    hold_days: int = 7,
    goal: str = "safe",
    note: str = "",
) -> dict[str, Any]:
    """Create a 7-day validation test case using conservative 7d sell-price prediction."""
    row = db.fetch_item_detail(market_hash_name)
    if row is None:
        raise ValueError(f"未找到饰品: {market_hash_name}")

    candles = db.fetch_item_candles(market_hash_name, days=30)
    strategy = GOAL_TO_STRATEGY.get(goal, "balanced")
    scored = score_item(row, row, candles, strategy=strategy, platform_filter=buy_platform or "best")

    plat = buy_platform or scored.get("best_platform") or "uuyp"
    unit_buy = buy_price or scored.get("best_buy_price") or scored.get("steam_sell_price")
    if not unit_buy or unit_buy <= 0:
        raise ValueError(f"饰品 {market_hash_name} 缺少有效买入价格")

    target_steam = scored.get("predicted_steam_sell_7d") or scored.get("steam_sell_price")
    target_net = scored.get("predicted_steam_net_7d") or scored.get("steam_net_sell")
    pred_ratio = calc_knife_ratio(float(unit_buy), target_steam) if target_steam else scored.get("ratio_sell")

    verdict = (
        "高风险慎买"
        if scored.get("risk_level") == "high"
        else ("极品划算" if (pred_ratio or 9) <= 0.72 and scored.get("risk_level") == "low" else ("强烈推荐" if (pred_ratio or 9) <= 0.75 else "稳妥备选"))
    )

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
    candles_map = db.fetch_candles_grouped(days=30)
    scored = [
        score_item(r, r, candles_map.get(r["market_hash_name"], []), strategy=strategy, platform_filter=platform)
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
            exit_price = float(overview["lowest_price"])
            settle_source = "steam_live"
            db.update_snapshot_steam_price(
                case["market_hash_name"],
                exit_price,
                overview.get("volume"),
            )

    if exit_price is None:
        detail = db.fetch_item_detail(case["market_hash_name"])
        if detail and detail.get("steam_sell_price"):
            exit_price = float(detail["steam_sell_price"])
            settle_source = detail.get("source") or "snapshot"

    if exit_price is None or exit_price <= 0:
        raise ValueError(f"无法获取 {case['name_cn']} 的当前 Steam 价格进行结算")

    outcome = evaluate_case_outcome(
        buy_price=float(case["buy_price"]),
        predicted_ratio=case.get("predicted_ratio"),
        actual_steam_price=exit_price,
        target_steam_price=case.get("target_steam_price"),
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
        cur_steam = float(snap["steam_sell_price"]) if snap and snap.get("steam_sell_price") else None
        preview = evaluate_case_outcome(
            buy_price=float(c["buy_price"]),
            predicted_ratio=c.get("predicted_ratio"),
            actual_steam_price=cur_steam,
            target_steam_price=c.get("target_steam_price"),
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


def _summarize_cohort(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if not trades:
        return {
            "count": 0,
            "success_count": 0,
            "success_rate_pct": None,
            "low_slippage_rate_pct": None,
            "avg_predicted_ratio": None,
            "avg_actual_ratio": None,
            "avg_actual_zhe": None,
            "avg_drift": None,
            "mae_ratio_drift": None,
            "mae_sell_price_pct": None,
            "max_adverse_drift": None,
            "worst_ratio": None,
        }
    wins = sum(1 for t in trades if t["is_success"])
    low_slip = sum(1 for t in trades if t.get("is_low_slippage"))
    preds = [t["predicted_ratio"] for t in trades]
    acts = [t["actual_ratio"] for t in trades]
    drifts = [t["ratio_drift"] for t in trades]
    abs_drifts = [abs(d) for d in drifts]
    abs_sell_errs = [t["abs_sell_price_error_pct"] for t in trades if t.get("abs_sell_price_error_pct") is not None]
    avg_act = round(statistics.mean(acts), 4)
    return {
        "count": len(trades),
        "success_count": wins,
        "success_rate_pct": round((wins / len(trades)) * 100.0, 1),
        "low_slippage_rate_pct": round((low_slip / len(trades)) * 100.0, 1),
        "avg_predicted_ratio": round(statistics.mean(preds), 4),
        "avg_actual_ratio": avg_act,
        "avg_actual_zhe": round(avg_act * 10.0, 2),
        "avg_drift": round(statistics.mean(drifts), 4),
        "mae_ratio_drift": round(statistics.mean(abs_drifts), 4),
        "mae_sell_price_pct": round(statistics.mean(abs_sell_errs), 2) if abs_sell_errs else None,
        "max_adverse_drift": round(max(drifts), 4),
        "worst_ratio": round(max(acts), 4),
    }


def run_historical_backtest(
    hold_days: int = 7,
    goal: str = "safe",
    max_success_ratio: float = 0.75,
    max_drift: float = 0.03,
    max_price_drop_pct: float = 5.0,
) -> dict[str, Any]:
    """Run rolling point-in-time T -> T+hold_days backtest testing <= max_success_ratio & sell-price drift."""
    strategy = GOAL_TO_STRATEGY.get(goal, "balanced")
    rows = db.fetch_all_items_with_snapshots()
    candles_map = db.fetch_candles_grouped(days=60)

    all_trades: list[dict[str, Any]] = []
    items_tested = 0

    for row in rows:
        name = row["market_hash_name"]
        candles = candles_map.get(name, [])
        if len(candles) < hold_days + 4:
            continue

        item_had_trade = False
        for t in range(3, len(candles) - hold_days):
            entry = candles[t]
            exit_c = candles[t + hold_days]

            entry_steam = entry.get("steam_price")
            exit_steam = exit_c.get("steam_price")
            if not entry_steam or not exit_steam or entry_steam <= 0 or exit_steam <= 0:
                continue

            plat_candidates = {
                "uuyp": entry.get("uuyp_price"),
                "eco": entry.get("eco_price"),
                "buff": entry.get("buff_price"),
            }
            valid_plats = {k: float(v) for k, v in plat_candidates.items() if v is not None and float(v) > 0}
            if not valid_plats:
                valid_plats = {"uuyp": round(float(entry_steam) * 0.65, 2)}

            best_plat = min(valid_plats, key=lambda k: valid_plats[k])
            buy_price = valid_plats[best_plat]

            pit_snapshot = {
                **row,
                "steam_sell_price": float(entry_steam),
                "steam_buy_price": round(float(entry_steam) * 0.94, 2),
                "steam_volume_24h": entry.get("volume") or row.get("steam_volume_24h") or 120,
                "uuyp_sell_price": plat_candidates["uuyp"] if plat_candidates["uuyp"] else buy_price,
                "eco_sell_price": plat_candidates["eco"],
                "buff_sell_price": plat_candidates["buff"],
                "c5_sell_price": None,
            }
            scored = score_item(row, pit_snapshot, candles[: t + 1], strategy=strategy, platform_filter="best")
            pred_steam = scored.get("predicted_steam_sell_7d") or scored.get("steam_sell_price")
            pred_ratio = scored.get("predicted_ratio_7d") or scored.get("ratio_sell")
            if pred_ratio is None:
                continue

            outcome = evaluate_case_outcome(
                buy_price=buy_price,
                predicted_ratio=pred_ratio,
                actual_steam_price=float(exit_steam),
                target_steam_price=pred_steam,
                max_success_ratio=max_success_ratio,
                max_drift=max_drift,
                max_price_drop_pct=max_price_drop_pct,
            )
            if outcome["actual_ratio"] is None:
                continue

            item_had_trade = True
            is_recommended = (
                scored["risk_level"] != "high"
                and float(scored["ratio_sell"] or 9.0) <= max_success_ratio
                and scored["total_score"] >= 65.0
            )
            all_trades.append(
                {
                    "market_hash_name": name,
                    "name_cn": row.get("name_cn") or name,
                    "entry_date": entry["candle_date"],
                    "exit_date": exit_c["candle_date"],
                    "buy_platform": best_plat,
                    "buy_price": round(buy_price, 2),
                    "entry_steam_price": round(float(entry_steam), 2),
                    "predicted_steam_price": round(float(pred_steam or entry_steam), 2),
                    "exit_steam_price": outcome["actual_steam_sell_price"],
                    "sell_price_error_pct": outcome["sell_price_error_pct"],
                    "abs_sell_price_error_pct": outcome["abs_sell_price_error_pct"],
                    "predicted_ratio": pred_ratio,
                    "actual_ratio": outcome["actual_ratio"],
                    "actual_zhe": round(outcome["actual_ratio"] * 10.0, 2),
                    "ratio_drift": outcome["ratio_drift"],
                    "is_low_slippage": outcome["is_low_slippage"],
                    "total_score": scored["total_score"],
                    "risk_level": scored["risk_level"],
                    "is_recommended": is_recommended,
                    "is_success": outcome["is_success"],
                }
            )
        if item_had_trade:
            items_tested += 1

    rec_trades = [tr for tr in all_trades if tr["is_recommended"]]
    high_risk_trades = [tr for tr in all_trades if tr["risk_level"] == "high"]

    rec_summary = _summarize_cohort(rec_trades)
    base_summary = _summarize_cohort(all_trades)
    risk_summary = _summarize_cohort(high_risk_trades)

    alpha_lift = None
    if rec_summary["success_rate_pct"] is not None and base_summary["success_rate_pct"] is not None:
        alpha_lift = round(rec_summary["success_rate_pct"] - base_summary["success_rate_pct"], 1)

    if not all_trades:
        verdict = "当前本地历史 K 线样本不足（需先点「扩充真实历史样本」或「30天走势」），暂无法回测。"
    elif rec_summary["count"] == 0:
        verdict = (
            f"共检验 {items_tested} 件饰品、{base_summary['count']} 笔历史 {hold_days} 天模拟交易，"
            f"在严格门槛 (≤ {max_success_ratio:.2f} 折) 下暂未出现高分推荐样本，全市场对照组胜率 {base_summary['success_rate_pct']}%。"
        )
    else:
        verdict = (
            f"在 {items_tested} 件饰品、共 {base_summary['count']} 笔 {hold_days} 天滚仓模拟中（达标线 ≤ {max_success_ratio:.2f} 折且滑点 ≤ +{max_drift:.2f}）："
            f"「算法推荐组」胜率 {rec_summary['success_rate_pct']}%、防亏滑点达标率 {rec_summary['low_slippage_rate_pct']}%、"
            f"平均 {rec_summary['avg_actual_zhe']} 折、7天卖出价平均误差仅 {rec_summary['mae_sell_price_pct']}%"
            + (
                f"（胜率比盲买对照组高 {alpha_lift:+.1f}%）。"
                if alpha_lift is not None
                else "。"
            )
        )

    samples = sorted(all_trades, key=lambda x: (x["entry_date"], x["total_score"]), reverse=True)[:50]

    return {
        "hold_days": hold_days,
        "goal": goal,
        "items_tested": items_tested,
        "max_success_ratio": max_success_ratio,
        "max_drift": max_drift,
        "max_price_drop_pct": max_price_drop_pct,
        "recommended_cohort": rec_summary,
        "baseline_cohort": base_summary,
        "high_risk_cohort": risk_summary,
        "alpha_success_lift": alpha_lift,
        "feasibility_verdict": verdict,
        "samples": samples,
    }


async def enrich_history_for_backtest(limit: int = 8) -> dict[str, Any]:
    """Fetch 30-day CSQAQ historical curves for more items missing history so backtest coverage widens."""
    csqaq_token = db.get_setting("csqaq_token", "").strip()
    if not csqaq_token:
        return {"ok": False, "enriched_count": 0, "message": "未配置 CSQAQ ApiToken"}

    rows = db.fetch_all_items_with_snapshots()
    candles_map = db.fetch_candles_grouped(days=30)

    # Prioritize lower-ratio items that don't yet have >= 11 days of candles
    candidates: list[tuple[float, str]] = []
    for r in rows:
        name = r["market_hash_name"]
        if len(candles_map.get(name, [])) >= 11:
            continue
        buys = [p for p in (r.get("uuyp_sell_price"), r.get("buff_sell_price"), r.get("c5_sell_price")) if p and p > 0]
        if not buys or not r.get("steam_sell_price"):
            continue
        ratio = calc_knife_ratio(min(buys), r["steam_sell_price"])
        if ratio is None or ratio < 0.40 or ratio > 0.92:
            continue
        candidates.append((ratio, name))

    candidates.sort(key=lambda x: x[0])
    enriched = 0
    for _, name in candidates[:limit]:
        try:
            ok = await enrich_single_item_from_csqaq(name)
            if ok:
                enriched += 1
        except Exception:
            continue

    return {
        "ok": True,
        "enriched_count": enriched,
        "message": f"已新拉取 {enriched} 件饰品的 30 日真实历史走势，可立即运行回测检验",
    }
