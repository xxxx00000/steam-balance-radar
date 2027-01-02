"""Pure in-memory T -> T+N rolling backtest simulation engine (zero SQLite dependency)."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
import hashlib
import heapq
import statistics
from typing import Any

from app.domain.pricing import compute_clearing_sell_price, compute_market_regime_series
from app.domain.recommendation import GOAL_TO_STRATEGY, _passes_v3_gates, score_item
from app.domain.steam_fee import calc_knife_ratio, calc_steam_net_proceeds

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




def _is_polluted_volume(vol: Any, row: dict[str, Any]) -> bool:
    if vol is None:
        return False
    try:
        v_int = int(vol)
    except (TypeError, ValueError):
        return False
    buy_num = row.get("steam_buy_num")
    sell_num = row.get("steam_sell_num")
    if buy_num is None:
        return False
    try:
        b_int = int(buy_num)
        s_int = int(sell_num or 0)
    except (TypeError, ValueError):
        return False
    return v_int == b_int and b_int > s_int * 3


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
            "median_actual_zhe": None,
            "avg_drift": None,
            "mae_ratio_drift": None,
            "mae_sell_price_pct": None,
            "max_adverse_drift": None,
            "worst_ratio": None,
            "loss_over_080_rate_pct": None,
            "heavy_loss_over_085_rate_pct": None,
            "principal_loss_rate_pct": None,
            "instant_buy_principal_loss_rate_pct": None,
            "ask_success_rate_pct": None,
        }
    wins = sum(1 for t in trades if t["is_success"])
    low_slip = sum(1 for t in trades if t.get("is_low_slippage"))
    preds = [t["predicted_ratio"] for t in trades]
    acts = [t["actual_ratio"] for t in trades]
    drifts = [t["ratio_drift"] for t in trades]
    abs_drifts = [abs(d) for d in drifts]
    abs_sell_errs = [t["abs_sell_price_error_pct"] for t in trades if t.get("abs_sell_price_error_pct") is not None]
    avg_act = round(statistics.mean(acts), 4)
    med_act = round(statistics.median(acts), 4)
    n = len(trades)
    instant_ratios = [t["instant_buy_ratio"] for t in trades if t.get("instant_buy_ratio") is not None]
    ask_wins = [t for t in trades if t.get("ask_is_success") is not None]
    return {
        "count": n,
        "success_count": wins,
        "success_rate_pct": round((wins / n) * 100.0, 1),
        "ask_success_rate_pct": round((sum(1 for t in ask_wins if t["ask_is_success"]) / len(ask_wins)) * 100.0, 1) if ask_wins else None,
        "low_slippage_rate_pct": round((low_slip / n) * 100.0, 1),
        "avg_predicted_ratio": round(statistics.mean(preds), 4),
        "avg_actual_ratio": avg_act,
        "avg_actual_zhe": round(avg_act * 10.0, 2),
        "median_actual_zhe": round(med_act * 10.0, 2),
        "avg_drift": round(statistics.mean(drifts), 4),
        "mae_ratio_drift": round(statistics.mean(abs_drifts), 4),
        "mae_sell_price_pct": round(statistics.mean(abs_sell_errs), 2) if abs_sell_errs else None,
        "max_adverse_drift": round(max(drifts), 4),
        "worst_ratio": round(max(acts), 4),
        "loss_over_080_rate_pct": round((sum(1 for a in acts if a > 0.80) / n) * 100.0, 1),
        "heavy_loss_over_085_rate_pct": round((sum(1 for a in acts if a > 0.85) / n) * 100.0, 1),
        "principal_loss_rate_pct": round((sum(1 for a in acts if a >= 1.00) / n) * 100.0, 1),
        "instant_buy_principal_loss_rate_pct": round((sum(1 for r in instant_ratios if r >= 1.00) / len(instant_ratios)) * 100.0, 1) if instant_ratios else None,
    }


def run_historical_backtest_pure(
    rows: list[dict[str, Any]],
    candles_map: dict[str, list[dict[str, Any]]],
    hold_days: int = 7,
    goal: str = "safe",
    max_success_ratio: float = 0.75,
    max_drift: float = 0.03,
    max_price_drop_pct: float = 5.0,
    cohort_filter: str = "recommended",
    sample_limit: int = 100,
    history_progress_in: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run rolling point-in-time T -> T+hold_days backtest testing <= max_success_ratio & sell-price drift."""
    strategy = GOAL_TO_STRATEGY.get(goal, "balanced")
    mkt_s_chg5, mkt_u_chg7 = compute_market_regime_series(candles_map)

    all_trades: list[dict[str, Any]] = []
    items_tested = 0

    for row in rows:
        name = row["market_hash_name"]
        candles = candles_map.get(name, [])
        candles_sorted = sorted(candles, key=lambda c: str(c.get("candle_date") or ""))
        candle_dates = [str(c.get("candle_date") or "") for c in candles_sorted]
        steam_candles = [
            c for c in candles_sorted
            if c.get("steam_price") is not None and float(c["steam_price"]) > 0
        ]
        if len(steam_candles) < hold_days + 6:
            continue

        steam_by_date: dict[date, dict[str, Any]] = {}
        for c in steam_candles:
            try:
                steam_by_date[date.fromisoformat(str(c["candle_date"]))] = c
            except ValueError:
                continue

        cur_sell = row.get("steam_sell_price")
        cur_buy = row.get("steam_buy_price")
        obs_buy_ratio: float | None = None
        if cur_sell and cur_buy and 0 < float(cur_buy) <= float(cur_sell):
            obs_buy_ratio = max(0.45, min(0.99, float(cur_buy) / float(cur_sell)))

        tp_depth = (
            int(row.get("uuyp_sell_num") or 0)
            + int(row.get("buff_sell_num") or 0)
            + int(row.get("c5_sell_num") or 0)
        )

        item_had_trade = False
        c_ptr = 0
        for idx in range(6, len(steam_candles)):
            entry = steam_candles[idx]
            entry_date_str = str(entry["candle_date"])
            while c_ptr < len(candle_dates) and candle_dates[c_ptr] <= entry_date_str:
                c_ptr += 1
            try:
                d_entry = date.fromisoformat(entry_date_str)
            except ValueError:
                continue

            exit_c = None
            for delta in (0, 1, 2):
                cand_exit = steam_by_date.get(d_entry + timedelta(days=hold_days + delta))
                if cand_exit is not None:
                    exit_c = cand_exit
                    break
            if exit_c is None:
                continue

            entry_steam = entry.get("steam_price")
            exit_steam = exit_c.get("steam_price")
            if not entry_steam or not exit_steam or entry_steam <= 0 or exit_steam <= 0:
                continue

            plat_candidates = {
                "uuyp": entry.get("uuyp_price"),
                "eco": entry.get("eco_price"),
                "buff": entry.get("buff_price"),
                "c5": entry.get("c5_price"),
            }
            valid_plats = {k: float(v) for k, v in plat_candidates.items() if v is not None and float(v) > 0}
            if not valid_plats:
                continue

            best_plat = min(valid_plats, key=lambda k: valid_plats[k])
            buy_price = valid_plats[best_plat]
            pit_candles = candles_sorted[:c_ptr]
            recent7_ohlc = [
                float(c["steam_price"])
                for c in pit_candles[-7:]
                if c.get("steam_low") is not None
                and float(c["steam_low"]) > 0
                and c.get("steam_price") is not None
                and float(c["steam_price"]) > 0
            ]
            pit_steam_avg_7d = round(sum(recent7_ohlc) / len(recent7_ohlc), 2) if len(recent7_ohlc) >= 5 else None
            snap_ssn = int(row["steam_sell_num"]) if row.get("steam_sell_num") is not None else None
            entry_raw_vol = entry.get("volume")
            if (
                entry.get("source") != "snapshot"
                and entry_raw_vol is not None
                and int(entry_raw_vol) > 0
                and not _is_polluted_volume(entry_raw_vol, row)
            ):
                pit_steam_sell_num = int(entry_raw_vol)
            else:
                pit_steam_sell_num = snap_ssn

            pit_snapshot = {
                **row,
                "steam_sell_price": float(entry_steam),
                "steam_buy_price": round(float(entry_steam) * obs_buy_ratio, 2) if obs_buy_ratio else None,
                "steam_sell_num": pit_steam_sell_num,
                "steam_volume_24h": entry_raw_vol or row.get("steam_volume_24h") or 120,
                "steam_avg_7d": pit_steam_avg_7d,
                "buff_avg_7d": None,
                "uuyp_avg_7d": None,
                "c5_avg_7d": None,
                "avg_7d_updated_at": None,
                "steam_turnover_24h": None,
                "steam_live_volume_24h": None,
                "steam_median_price": None,
                "steam_buy_updated_at": None,
                "steam_price_updated_at": None,
                "uuyp_updated_at": None,
                "buff_updated_at": None,
                "c5_updated_at": None,
                "steam_verified_at": None,
                "steam_price_source": None,
                "uuyp_sell_price": plat_candidates["uuyp"],
                "eco_sell_price": plat_candidates["eco"],
                "buff_sell_price": plat_candidates["buff"],
                "c5_sell_price": plat_candidates["c5"],
                "change_1d_hint": None,
                "change_7d_hint": None,
                "change_30d_hint": None,
            }
            scored = score_item(
                row,
                pit_snapshot,
                pit_candles or steam_candles[: idx + 1],
                strategy=strategy,
                platform_filter="best",
                include_links=False,
                market_regime=(mkt_s_chg5.get(entry_date_str, 0.0), mkt_u_chg7.get(entry_date_str, 0.0)),
            )
            pred_steam = scored.get("predicted_clearing_7d") or scored.get("predicted_steam_sell_7d") or scored.get("clearing_sell_price") or scored.get("steam_sell_price")
            pred_ratio = scored.get("predicted_ratio_7d") or scored.get("ratio_clearing") or scored.get("ratio_sell")
            if pred_ratio is None:
                continue

            exit_ask = float(exit_steam)
            exit_bid = round(exit_ask * obs_buy_ratio, 2) if obs_buy_ratio else None
            exit_raw_vol = exit_c.get("volume")
            if (
                exit_c.get("source") != "snapshot"
                and exit_raw_vol is not None
                and int(exit_raw_vol) > 0
                and not _is_polluted_volume(exit_raw_vol, row)
            ):
                exit_steam_sell_num = int(exit_raw_vol)
            else:
                exit_steam_sell_num = snap_ssn
            exit_low = exit_c.get("steam_low")
            if exit_bid is None and exit_low is not None and float(exit_low) > 0:
                exit_clearing = round(min(exit_ask, float(exit_low)), 2)
            else:
                exit_clearing = compute_clearing_sell_price(
                    steam_sell=exit_ask,
                    steam_buy=exit_bid,
                    tp_depth=tp_depth if tp_depth > 0 else None,
                    steam_sell_num=exit_steam_sell_num,
                ) or exit_ask

            outcome = evaluate_case_outcome(
                buy_price=buy_price,
                predicted_ratio=pred_ratio,
                actual_steam_price=float(exit_clearing),
                target_steam_price=pred_steam,
                max_success_ratio=max_success_ratio,
                max_drift=max_drift,
                max_price_drop_pct=max_price_drop_pct,
            )
            if outcome["actual_ratio"] is None:
                continue
            ask_outcome = evaluate_case_outcome(
                buy_price=buy_price,
                predicted_ratio=pred_ratio,
                actual_steam_price=exit_ask,
                target_steam_price=pred_steam,
                max_success_ratio=max_success_ratio,
                max_drift=max_drift,
                max_price_drop_pct=max_price_drop_pct,
            )
            instant_buy_ratio = calc_knife_ratio(buy_price, exit_bid) if exit_bid else None

            if outcome["is_success"]:
                failure_reason = ""
            elif outcome["sell_price_error_pct"] is not None and outcome["sell_price_error_pct"] < -max_price_drop_pct:
                failure_reason = "7日可成交价跌幅超5%"
            elif outcome["actual_ratio"] > max_success_ratio and (
                outcome["ratio_drift"] is None or outcome["ratio_drift"] <= max_drift
            ):
                failure_reason = f"贴边买入微跌破{max_success_ratio:.2f}"
            elif outcome["ratio_drift"] is not None and outcome["ratio_drift"] > max_drift:
                failure_reason = "实际滑点超+0.03"
            else:
                failure_reason = "折扣超标"

            item_had_trade = True
            is_recommended = _passes_v3_gates(
                scored,
                goal=goal,
                max_ratio=max_success_ratio,
                eff_min_price=5.0,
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
                    "exit_steam_ask_price": round(exit_ask, 2),
                    "sell_price_error_pct": outcome["sell_price_error_pct"],
                    "abs_sell_price_error_pct": outcome["abs_sell_price_error_pct"],
                    "predicted_ratio": pred_ratio,
                    "actual_ratio": outcome["actual_ratio"],
                    "actual_ask_ratio": ask_outcome["actual_ratio"],
                    "instant_buy_ratio": instant_buy_ratio,
                    "actual_zhe": round(outcome["actual_ratio"] * 10.0, 2),
                    "ratio_drift": outcome["ratio_drift"],
                    "is_low_slippage": outcome["is_low_slippage"],
                    "liquidity_tier": scored.get("liquidity_tier", "D"),
                    "total_score": scored["total_score"],
                    "risk_level": scored["risk_level"],
                    "is_recommended": is_recommended,
                    "is_success": outcome["is_success"],
                    "ask_is_success": ask_outcome["is_success"],
                    "failure_reason": failure_reason,
                }
            )
        if item_had_trade:
            items_tested += 1

    rec_trades = [tr for tr in all_trades if tr["is_recommended"]]
    high_score_trades = [tr for tr in rec_trades if tr["total_score"] >= 75.0]
    non_rec_trades = [tr for tr in all_trades if not tr["is_recommended"]]
    high_risk_trades = [tr for tr in all_trades if tr["risk_level"] == "high"]

    rec_summary = _summarize_cohort(rec_trades)
    high_score_summary = _summarize_cohort(high_score_trades)
    non_rec_summary = _summarize_cohort(non_rec_trades)
    base_summary = _summarize_cohort(all_trades)
    risk_summary = _summarize_cohort(high_risk_trades)

    score_bands = []
    for label, lo, hi in [
        ("0-50分", 0.0, 50.0),
        ("50-65分", 50.0, 65.0),
        ("65-75分", 65.0, 75.0),
        ("75-82分", 75.0, 82.0),
        ("82-100分", 82.0, 101.0),
    ]:
        band_trades = [tr for tr in all_trades if lo <= float(tr["total_score"]) < hi]
        score_bands.append(
            {
                "label": label,
                "min_score": lo,
                "max_score": min(100.0, hi),
                **_summarize_cohort(band_trades),
            }
        )

    failure_counts: dict[str, int] = defaultdict(int)
    for tr in rec_trades:
        if not tr["is_success"] and tr["failure_reason"]:
            failure_counts[tr["failure_reason"]] += 1
    failure_breakdown = dict(sorted(failure_counts.items(), key=lambda kv: kv[1], reverse=True))

    # Anti-overfitting Walk-Forward + Cross-Item A/B Holdout validation
    unique_dates = sorted({tr["entry_date"] for tr in all_trades})
    split_date = unique_dates[len(unique_dates) // 2] if len(unique_dates) >= 2 else None
    if split_date:
        in_sample = _summarize_cohort([tr for tr in rec_trades if tr["entry_date"] < split_date])
        out_of_sample = _summarize_cohort([tr for tr in rec_trades if tr["entry_date"] >= split_date])
        base_in = _summarize_cohort([tr for tr in all_trades if tr["entry_date"] < split_date])
        base_out = _summarize_cohort([tr for tr in all_trades if tr["entry_date"] >= split_date])
    else:
        in_sample = _summarize_cohort([])
        out_of_sample = _summarize_cohort([])
        base_in = _summarize_cohort([])
        base_out = _summarize_cohort([])

    in_sample_alpha: float | None = None
    if in_sample["success_rate_pct"] is not None and base_in["success_rate_pct"] is not None:
        in_sample_alpha = round(in_sample["success_rate_pct"] - base_in["success_rate_pct"], 1)
    out_of_sample_alpha: float | None = None
    if out_of_sample["success_rate_pct"] is not None and base_out["success_rate_pct"] is not None:
        out_of_sample_alpha = round(out_of_sample["success_rate_pct"] - base_out["success_rate_pct"], 1)

    temporal_oos_diff: float | None = None
    if in_sample["success_rate_pct"] is not None and out_of_sample["success_rate_pct"] is not None:
        temporal_oos_diff = round(out_of_sample["success_rate_pct"] - in_sample["success_rate_pct"], 1)

    group_a = _summarize_cohort(
        [tr for tr in rec_trades if hashlib.md5(tr["market_hash_name"].encode("utf-8")).digest()[0] % 2 == 0]
    )
    group_b = _summarize_cohort(
        [tr for tr in rec_trades if hashlib.md5(tr["market_hash_name"].encode("utf-8")).digest()[0] % 2 == 1]
    )
    ab_win_gap: float | None = None
    if group_a["success_rate_pct"] is not None and group_b["success_rate_pct"] is not None:
        ab_win_gap = round(abs(group_a["success_rate_pct"] - group_b["success_rate_pct"]), 1)

    overfit_warnings: list[str] = []
    if (
        items_tested < 40
        or rec_summary["count"] < 40
        or in_sample["count"] < 10
        or out_of_sample["count"] < 10
        or group_a["count"] < 10
        or group_b["count"] < 10
    ):
        overfit_warnings.append("部分验证切片样本量偏小 (<10笔或总数<40)，建议分层扩充历史案例库")
    if (
        in_sample["count"] >= 10
        and out_of_sample["count"] >= 10
        and temporal_oos_diff is not None
        and temporal_oos_diff < -10.0
    ):
        if out_of_sample_alpha is not None and out_of_sample_alpha >= 15.0:
            overfit_warnings.append("近期受大盘走弱影响绝对胜率小幅回落（样本外仍保持显著正超额）")
        else:
            overfit_warnings.append("近期样本外胜率较前期下降明显")
    if (
        group_a["count"] >= 10
        and group_b["count"] >= 10
        and ab_win_gap is not None
        and ab_win_gap > 10.0
    ):
        overfit_warnings.append("A/B 跨饰品分组胜率差距较大")

    temporal_overfit = bool(
        in_sample["count"] >= 10
        and out_of_sample["count"] >= 10
        and temporal_oos_diff is not None
        and temporal_oos_diff < -15.0
        and (
            out_of_sample_alpha is None
            or out_of_sample_alpha < 12.0
            or (in_sample_alpha is not None and out_of_sample_alpha < in_sample_alpha * 0.45)
        )
    )
    ab_overfit = bool(
        group_a["count"] >= 10
        and group_b["count"] >= 10
        and ab_win_gap is not None
        and ab_win_gap > 15.0
    )

    if temporal_overfit or ab_overfit:
        overfit_status = "high"
    elif overfit_warnings:
        overfit_status = "medium"
    else:
        overfit_status = "low"

    overfit_summary = (
        "；".join(overfit_warnings)
        if overfit_warnings
        else "时间前后段超额收益与跨饰品 A/B 盲测胜率表现一致，未见明显过拟合"
    )
    validation = {
        "split_date": split_date,
        "in_sample": in_sample,
        "out_of_sample": out_of_sample,
        "in_sample_alpha_pct": in_sample_alpha,
        "out_of_sample_alpha_pct": out_of_sample_alpha,
        "temporal_oos_diff_pct": temporal_oos_diff,
        "group_a": group_a,
        "group_b": group_b,
        "ab_win_gap_pct": ab_win_gap,
        "overfit_status": overfit_status,
        "overfit_warnings": overfit_warnings,
        "overfit_summary": overfit_summary,
    }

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

    filter_pools = {
        "recommended": rec_trades,
        "high_score": high_score_trades,
        "recommended_fail": [tr for tr in rec_trades if not tr["is_success"]],
        "non_recommended": non_rec_trades,
        "all": all_trades,
    }
    clean_filter = cohort_filter if cohort_filter in filter_pools else "recommended"
    safe_limit = max(10, min(300, int(sample_limit)))
    counts_by_cohort = {k: len(v) for k, v in filter_pools.items()}
    samples_by_cohort = {
        k: heapq.nlargest(safe_limit, v, key=lambda x: (x["entry_date"], x["total_score"]))
        for k, v in filter_pools.items()
    }
    samples = samples_by_cohort[clean_filter]

    history_progress = history_progress_in or {
        "deep_items_count": 0,
        "items_15d_count": 0,
        "target_items": 300,
        "auto_enrich_enabled": False,
        "is_history_enriching": False,
        "last_history_enrich_at": "",
        "last_history_enrich_msg": "",
    }

    return {
        "hold_days": hold_days,
        "goal": goal,
        "cohort_filter": clean_filter,
        "sample_total_in_filter": counts_by_cohort[clean_filter],
        "counts_by_cohort": counts_by_cohort,
        "samples_by_cohort": samples_by_cohort,
        "items_tested": items_tested,
        "max_success_ratio": max_success_ratio,
        "max_drift": max_drift,
        "max_price_drop_pct": max_price_drop_pct,
        "recommended_cohort": rec_summary,
        "high_score_cohort": high_score_summary,
        "non_recommended_cohort": non_rec_summary,
        "baseline_cohort": base_summary,
        "high_risk_cohort": risk_summary,
        "score_bands": score_bands,
        "alpha_success_lift": alpha_lift,
        "failure_breakdown": failure_breakdown,
        "validation": validation,
        "history_progress": history_progress,
        "feasibility_verdict": verdict,
        "samples": samples,
    }

