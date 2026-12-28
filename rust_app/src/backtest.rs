use crate::config::{round1, round2, round4, utc_now_iso};
use crate::db::{self, CandleRow, ItemSnapshotRow, TestCaseRow};
use crate::providers::{enrich_item_history_only, fetch_price_overview};
use crate::scoring::{
    build_smart_picks, compute_clearing_sell_price, compute_market_regime_series, goal_to_strategy,
    latest_market_regime, passes_v3_gates, plain_advice_text, score_item, score_item_with_regime,
    snapshot_clearing_price,
};
use crate::steam_fee::{calc_knife_ratio, calc_steam_net_proceeds};
use chrono::{DateTime, Duration, NaiveDate, NaiveDateTime, Utc};
use md5::{Digest, Md5};
use serde::Serialize;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet, HashMap};

fn parse_iso(ts: &str) -> DateTime<Utc> {
    if let Ok(dt) = DateTime::parse_from_rfc3339(ts) {
        return dt.with_timezone(&Utc);
    }
    let cleaned = ts.replace('Z', "");
    NaiveDateTime::parse_from_str(&cleaned, "%Y-%m-%dT%H:%M:%S")
        .ok()
        .map(|ndt| DateTime::<Utc>::from_naive_utc_and_offset(ndt, Utc))
        .unwrap_or_else(Utc::now)
}

#[derive(Debug, Clone, Serialize)]
pub struct CaseOutcome {
    pub actual_steam_sell_price: Option<f64>,
    pub actual_steam_net: Option<f64>,
    pub actual_ratio: Option<f64>,
    pub ratio_drift: Option<f64>,
    pub sell_price_error_pct: Option<f64>,
    pub abs_sell_price_error_pct: Option<f64>,
    pub is_low_slippage: bool,
    pub is_success: bool,
}

pub fn evaluate_case_outcome(
    buy_price: f64,
    predicted_ratio: Option<f64>,
    actual_steam_price: Option<f64>,
    target_steam_price: Option<f64>,
    max_success_ratio: f64,
    max_drift: f64,
    max_price_drop_pct: f64,
) -> CaseOutcome {
    let Some(act_p) = actual_steam_price.filter(|&v| v > 0.0) else {
        return CaseOutcome {
            actual_steam_sell_price: None,
            actual_steam_net: None,
            actual_ratio: None,
            ratio_drift: None,
            sell_price_error_pct: None,
            abs_sell_price_error_pct: None,
            is_low_slippage: false,
            is_success: false,
        };
    };
    if buy_price <= 0.0 {
        return CaseOutcome {
            actual_steam_sell_price: None,
            actual_steam_net: None,
            actual_ratio: None,
            ratio_drift: None,
            sell_price_error_pct: None,
            abs_sell_price_error_pct: None,
            is_low_slippage: false,
            is_success: false,
        };
    }
    let net = calc_steam_net_proceeds(act_p).net_proceeds;
    let actual_ratio = calc_knife_ratio(Some(buy_price), Some(act_p));
    let drift = match (actual_ratio, predicted_ratio) {
        (Some(ar), Some(pr)) => Some(round4(ar - pr)),
        _ => None,
    };
    let (sell_err, abs_err) = match target_steam_price.filter(|&t| t > 0.0) {
        Some(t) => {
            let e = round2(((act_p - t) / t) * 100.0);
            (Some(e), Some(round2(e.abs())))
        }
        None => (None, None),
    };
    let is_low_slippage = drift.map(|d| d <= max_drift).unwrap_or(true)
        && sell_err.map(|e| e >= -max_price_drop_pct).unwrap_or(true);
    let is_success = actual_ratio.map(|r| r <= max_success_ratio).unwrap_or(false) && is_low_slippage;

    CaseOutcome {
        actual_steam_sell_price: Some(round2(act_p)),
        actual_steam_net: Some(net),
        actual_ratio,
        ratio_drift: drift,
        sell_price_error_pct: sell_err,
        abs_sell_price_error_pct: abs_err,
        is_low_slippage,
        is_success,
    }
}

fn case_target_max_ratio(c: &TestCaseRow) -> f64 {
    if let Some(v) = c.target_max_ratio {
        if (0.40..=1.0).contains(&v) {
            return round4(v);
        }
    }
    if let Some(p) = c.predicted_ratio {
        if p > 0.75 {
            return round2((p + 0.01).min(0.95));
        }
    }
    0.75
}

pub fn create_single_test_case(
    market_hash_name: &str,
    buy_platform: Option<&str>,
    buy_price: Option<f64>,
    quantity: i64,
    hold_days: i64,
    goal: &str,
    max_ratio: f64,
    note: &str,
) -> Result<TestCaseRow, String> {
    let row = db::fetch_item_detail(market_hash_name)
        .map_err(|e| e.to_string())?
        .ok_or_else(|| format!("未找到饰品: {market_hash_name}"))?;
    let candles = db::fetch_item_candles(market_hash_name, 60).unwrap_or_default();
    let strategy = goal_to_strategy(goal);
    let scored = score_item(&row, &candles, strategy, buy_platform.unwrap_or("best"), true);
    let plat = buy_platform
        .map(|s| s.to_string())
        .or_else(|| scored.best_platform.clone())
        .unwrap_or_else(|| "uuyp".to_string());
    let unit_buy = buy_price
        .or(scored.best_buy_price)
        .or(scored.clearing_sell_price)
        .or(scored.steam_sell_price)
        .ok_or_else(|| format!("饰品 {market_hash_name} 缺少有效买入价格"))?;
    let target_steam = scored
        .predicted_steam_sell_7d
        .or(scored.clearing_sell_price)
        .or(scored.steam_sell_price);
    let target_net = scored
        .predicted_steam_net_7d
        .or(scored.clearing_net_sell)
        .or(scored.steam_net_sell);
    let pred_ratio = calc_knife_ratio(Some(unit_buy), target_steam)
        .or(scored.ratio_clearing)
        .or(scored.ratio_sell);
    let (verdict, _, _) = plain_advice_text(&scored);
    let now = Utc::now();
    let settle_at = (now + Duration::days(hold_days.max(0))).format("%Y-%m-%dT%H:%M:%S+00:00").to_string();
    let created_at = now.format("%Y-%m-%dT%H:%M:%S+00:00").to_string();

    db::create_test_case(
        market_hash_name,
        &scored.name_cn,
        &plat,
        round2(unit_buy),
        quantity.max(1),
        target_steam,
        target_net,
        pred_ratio,
        Some(scored.total_score),
        &verdict,
        goal,
        Some(round4(max_ratio)),
        hold_days.max(0),
        &created_at,
        &settle_at,
        note,
    )
    .map_err(|e| e.to_string())
}

pub fn capture_top_recommendations_as_cases(
    top_n: usize,
    budget: f64,
    goal: &str,
    platform: &str,
    hold_days: i64,
    max_ratio: f64,
    note: &str,
) -> Vec<TestCaseRow> {
    let strategy = goal_to_strategy(goal);
    let rows = db::fetch_all_items_with_snapshots().unwrap_or_default();
    let candles_map = db::fetch_candles_grouped(60).unwrap_or_default();
    let mkt_regime = latest_market_regime(&candles_map);
    let scored: Vec<_> = rows
        .iter()
        .map(|r| {
            let cs = candles_map.get(&r.market_hash_name).map(|v| v.as_slice()).unwrap_or(&[]);
            score_item_with_regime(r, cs, strategy, platform, true, mkt_regime)
        })
        .collect();
    let smart = build_smart_picks(&scored, budget, goal, top_n.clamp(1, 10), max_ratio, 5.0, false);
    let now = Utc::now();
    let created_at = now.format("%Y-%m-%dT%H:%M:%S+00:00").to_string();
    let settle_at = (now + Duration::days(hold_days.max(0))).format("%Y-%m-%dT%H:%M:%S+00:00").to_string();
    let default_note = format!("自动收录 <= {max_ratio:.2} 推荐 ({goal})");
    let use_note = if note.is_empty() { default_note.as_str() } else { note };
    let mut out = Vec::new();
    for pick in smart.picks.iter().take(top_n) {
        let it = &pick.item;
        let ts = it.predicted_steam_sell_7d.or(it.steam_sell_price);
        let tn = it.predicted_steam_net_7d.or(it.steam_net_sell);
        let pr = it.predicted_ratio_7d.or(it.ratio_sell);
        if let Ok(tc) = db::create_test_case(
            &it.market_hash_name,
            &it.name_cn,
            it.best_platform.as_deref().unwrap_or("uuyp"),
            it.best_buy_price.unwrap_or(0.0),
            1,
            ts,
            tn,
            pr,
            Some(it.total_score),
            &pick.verdict,
            goal,
            Some(round4(max_ratio)),
            hold_days.max(0),
            &created_at,
            &settle_at,
            use_note,
        ) {
            out.push(tc);
        }
    }
    out
}

pub async fn settle_test_case(
    case_id: i64,
    actual_steam_price: Option<f64>,
    verify_live_steam: bool,
) -> Result<Option<TestCaseRow>, String> {
    let Some(case) = db::get_test_case(case_id).map_err(|e| e.to_string())? else {
        return Ok(None);
    };
    let mut exit_price = actual_steam_price;
    let mut settle_source = "manual".to_string();

    if exit_price.is_none() && verify_live_steam {
        let ov = fetch_price_overview(&case.market_hash_name).await;
        if ov.get("ok").and_then(|v| v.as_bool()) == Some(true) {
            if let Some(low) = ov.get("lowest_price").and_then(|v| v.as_f64()) {
                let med = ov.get("median_price").and_then(|v| v.as_f64());
                let vol = ov.get("volume").and_then(|v| v.as_i64());
                exit_price = Some(match med {
                    Some(m) if m > 0.0 => low.min(m),
                    _ => low,
                });
                settle_source = "steam_live".to_string();
                let _ = db::update_snapshot_steam_price(&case.market_hash_name, Some(low), vol, med);
            }
        }
    }

    if exit_price.is_none() {
        if let Ok(Some(u)) = db::fetch_item_detail(&case.market_hash_name) {
            if let Some(clr) = snapshot_clearing_price(&u) {
                exit_price = Some(clr);
                settle_source = u.source.unwrap_or_else(|| "snapshot".to_string());
            }
        }
    }

    let Some(ep) = exit_price.filter(|&v| v > 0.0) else {
        return Err(format!("无法获取 {} 的当前 Steam 价格进行结算", case.name_cn));
    };

    let outcome = evaluate_case_outcome(
        case.buy_price,
        case.predicted_ratio,
        Some(ep),
        case.target_steam_price,
        case_target_max_ratio(&case),
        0.03,
        5.0,
    );
    db::update_test_case_settled(
        case_id,
        outcome.actual_steam_sell_price,
        outcome.actual_steam_net,
        outcome.actual_ratio,
        outcome.ratio_drift,
        outcome.is_success,
        &utc_now_iso(),
        &settle_source,
    )
    .map_err(|e| e.to_string())
}

pub async fn settle_due_test_cases(verify_live_steam: bool) -> Vec<TestCaseRow> {
    let now = Utc::now();
    let mut settled = Vec::new();
    for c in db::list_test_cases().unwrap_or_default() {
        if c.status != "pending" {
            continue;
        }
        if now >= parse_iso(&c.settle_at) {
            if let Ok(Some(u)) = settle_test_case(c.id, None, verify_live_steam).await {
                settled.push(u);
            }
        }
    }
    settled
}

pub fn build_test_cases_view() -> Value {
    let raw = db::list_test_cases().unwrap_or_default();
    let snaps: HashMap<String, ItemSnapshotRow> = db::fetch_all_items_with_snapshots()
        .unwrap_or_default()
        .into_iter()
        .map(|r| (r.market_hash_name.clone(), r))
        .collect();
    let now = Utc::now();
    let mut enriched = Vec::with_capacity(raw.len());
    let mut due_count = 0usize;
    let mut settled_count = 0usize;
    let mut pending_count = 0usize;
    let mut success_count = 0usize;
    let mut pred_ratios = Vec::new();
    let mut act_ratios = Vec::new();
    let mut drifts = Vec::new();
    let mut abs_errs = Vec::new();

    for c in &raw {
        let cdt = parse_iso(&c.created_at);
        let sdt = parse_iso(&c.settle_at);
        let total_s = (sdt - cdt).num_seconds().max(1) as f64;
        let elapsed_s = (now - cdt).num_seconds().max(0) as f64;
        let rem_s = (sdt - now).num_seconds().max(0) as f64;
        let is_due = c.status == "pending" && rem_s <= 0.0;
        if is_due { due_count += 1; }
        let cur_steam = snaps.get(&c.market_hash_name).and_then(snapshot_clearing_price);
        let preview = evaluate_case_outcome(
            c.buy_price,
            c.predicted_ratio,
            cur_steam,
            c.target_steam_price,
            case_target_max_ratio(c),
            0.03,
            5.0,
        );
        let settled_err_pct = if c.status == "settled" {
            match (c.actual_steam_sell_price, c.target_steam_price) {
                (Some(a), Some(t)) if t > 0.0 => Some(round2(((a - t) / t) * 100.0)),
                _ => None,
            }
        } else {
            None
        };
        if c.status == "settled" {
            settled_count += 1;
            if c.is_success == Some(1) { success_count += 1; }
            if let Some(p) = c.predicted_ratio { pred_ratios.push(p); }
            if let Some(a) = c.actual_ratio { act_ratios.push(a); }
            if let Some(d) = c.ratio_drift { drifts.push(d); }
            if let Some(e) = settled_err_pct { abs_errs.push(e.abs()); }
        } else {
            pending_count += 1;
        }
        let mut obj = serde_json::to_value(c).unwrap_or_else(|_| json!({}));
        if let Some(m) = obj.as_object_mut() {
            m.insert("remaining_hours".to_string(), json!(round1(rem_s / 3600.0)));
            m.insert("is_due".to_string(), json!(is_due));
            m.insert("progress_pct".to_string(), json!(round1((elapsed_s / total_s * 100.0).min(100.0))));
            m.insert("sell_price_error_pct".to_string(), json!(settled_err_pct));
            m.insert("preview_steam_price".to_string(), json!(preview.actual_steam_sell_price));
            m.insert("preview_steam_net".to_string(), json!(preview.actual_steam_net));
            m.insert("preview_ratio".to_string(), json!(preview.actual_ratio));
            m.insert("preview_drift".to_string(), json!(preview.ratio_drift));
            m.insert("preview_sell_error_pct".to_string(), json!(preview.sell_price_error_pct));
            m.insert("preview_would_succeed".to_string(), json!(preview.is_success));
        }
        enriched.push(obj);
    }

    let mean_opt = |xs: &[f64]| -> Option<f64> {
        if xs.is_empty() { None } else { Some(xs.iter().sum::<f64>() / xs.len() as f64) }
    };
    let avg_act_r = mean_opt(&act_ratios).map(round4);

    json!({
        "cases": enriched,
        "summary": {
            "total_cases": raw.len(),
            "pending_count": pending_count,
            "due_count": due_count,
            "settled_count": settled_count,
            "success_count": success_count,
            "fail_count": settled_count.saturating_sub(success_count),
            "success_rate_pct": if settled_count > 0 { Some(round1(success_count as f64 / settled_count as f64 * 100.0)) } else { None },
            "avg_predicted_ratio": mean_opt(&pred_ratios).map(round4),
            "avg_actual_ratio": avg_act_r,
            "avg_actual_zhe": avg_act_r.map(|r| round2(r * 10.0)),
            "avg_ratio_drift": mean_opt(&drifts).map(round4),
            "mae_sell_price_pct": mean_opt(&abs_errs).map(round2),
        }
    })
}

#[derive(Debug, Clone, Serialize)]
struct TradeSample {
    market_hash_name: String,
    name_cn: String,
    entry_date: String,
    exit_date: String,
    buy_platform: String,
    buy_price: f64,
    entry_steam_price: f64,
    predicted_steam_price: f64,
    exit_steam_price: f64,
    exit_steam_ask_price: f64,
    sell_price_error_pct: Option<f64>,
    abs_sell_price_error_pct: Option<f64>,
    predicted_ratio: f64,
    actual_ratio: f64,
    actual_ask_ratio: Option<f64>,
    instant_buy_ratio: Option<f64>,
    actual_zhe: f64,
    ratio_drift: Option<f64>,
    is_low_slippage: bool,
    liquidity_tier: String,
    total_score: f64,
    risk_level: String,
    is_recommended: bool,
    is_success: bool,
    ask_is_success: bool,
    failure_reason: String,
}

fn summarize_cohort(trades: &[&TradeSample]) -> Value {
    let n = trades.len();
    if n == 0 {
        return json!({
            "count": 0,
            "success_count": 0,
            "success_rate_pct": null,
            "ask_success_rate_pct": null,
            "low_slippage_rate_pct": null,
            "avg_predicted_ratio": null,
            "avg_actual_ratio": null,
            "avg_actual_zhe": null,
            "median_actual_zhe": null,
            "avg_instant_buy_ratio": null,
            "avg_drift": null,
            "mae_ratio_drift": null,
            "mae_sell_price_pct": null,
            "max_adverse_drift": null,
            "worst_ratio": null,
            "loss_over_080_rate_pct": null,
            "heavy_loss_over_085_rate_pct": null,
            "principal_loss_rate_pct": null,
            "instant_buy_principal_loss_rate_pct": null,
        });
    }
    let nf = n as f64;
    let wins = trades.iter().filter(|t| t.is_success).count();
    let ask_wins = trades.iter().filter(|t| t.ask_is_success).count();
    let low_slip = trades.iter().filter(|t| t.is_low_slippage).count();
    let over_080 = trades.iter().filter(|t| t.actual_ratio > 0.80).count();
    let over_085 = trades.iter().filter(|t| t.actual_ratio > 0.85).count();
    let prin_loss = trades.iter().filter(|t| t.actual_ratio >= 1.00).count();
    let avg_pred = trades.iter().map(|t| t.predicted_ratio).sum::<f64>() / nf;
    let mut acts: Vec<f64> = trades.iter().map(|t| t.actual_ratio).collect();
    acts.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let avg_r = acts.iter().sum::<f64>() / nf;
    let med_r = round4(if n % 2 == 1 {
        acts[n / 2]
    } else {
        (acts[n / 2 - 1] + acts[n / 2]) / 2.0
    });
    let worst_r = acts.last().copied().map(round4);
    let inst: Vec<f64> = trades.iter().filter_map(|t| t.instant_buy_ratio).collect();
    let drifts: Vec<f64> = trades.iter().filter_map(|t| t.ratio_drift).collect();
    let abs_errs: Vec<f64> = trades.iter().filter_map(|t| t.abs_sell_price_error_pct).collect();
    let avg_inst = if inst.is_empty() { None } else { Some(round4(inst.iter().sum::<f64>() / inst.len() as f64)) };
    let inst_prin_loss = if inst.is_empty() {
        None
    } else {
        Some(round1(inst.iter().filter(|&&r| r >= 1.00).count() as f64 / inst.len() as f64 * 100.0))
    };
    let avg_d = if drifts.is_empty() { None } else { Some(round4(drifts.iter().sum::<f64>() / drifts.len() as f64)) };
    let mae_d = if drifts.is_empty() { None } else { Some(round4(drifts.iter().map(|d| d.abs()).sum::<f64>() / drifts.len() as f64)) };
    let max_d = drifts.iter().copied().reduce(f64::max).map(round4);
    let mae = if abs_errs.is_empty() { None } else { Some(round2(abs_errs.iter().sum::<f64>() / abs_errs.len() as f64)) };
    json!({
        "count": n,
        "success_count": wins,
        "success_rate_pct": round1(wins as f64 / nf * 100.0),
        "ask_success_rate_pct": round1(ask_wins as f64 / nf * 100.0),
        "low_slippage_rate_pct": round1(low_slip as f64 / nf * 100.0),
        "avg_predicted_ratio": round4(avg_pred),
        "avg_actual_ratio": round4(avg_r),
        "avg_actual_zhe": round2(avg_r * 10.0),
        "median_actual_zhe": round2(med_r * 10.0),
        "avg_instant_buy_ratio": avg_inst,
        "avg_drift": avg_d,
        "mae_ratio_drift": mae_d,
        "mae_sell_price_pct": mae,
        "max_adverse_drift": max_d,
        "worst_ratio": worst_r,
        "loss_over_080_rate_pct": round1(over_080 as f64 / nf * 100.0),
        "heavy_loss_over_085_rate_pct": round1(over_085 as f64 / nf * 100.0),
        "principal_loss_rate_pct": round1(prin_loss as f64 / nf * 100.0),
        "instant_buy_principal_loss_rate_pct": inst_prin_loss,
    })
}

fn is_polluted_vol(vol: Option<i64>, row: &ItemSnapshotRow) -> bool {
    match (vol, row.steam_buy_num) {
        (Some(v), Some(bn)) => v == bn && bn > row.steam_sell_num.unwrap_or(0) * 3,
        _ => false,
    }
}

pub fn run_historical_backtest(
    hold_days: i64,
    goal: &str,
    max_success_ratio: f64,
    max_drift: f64,
    max_price_drop_pct: f64,
    cohort_filter: &str,
    sample_limit: usize,
    is_history_enriching: bool,
) -> Value {
    let strategy = goal_to_strategy(goal);
    let rows = db::fetch_all_items_with_snapshots().unwrap_or_default();
    let candles_map = db::fetch_candles_grouped(120).unwrap_or_default();
    let (mkt_s_chg5, mkt_u_chg7) = compute_market_regime_series(&candles_map);
    let mut all_trades: Vec<TradeSample> = Vec::new();
    let mut items_tested = 0usize;

    for row in &rows {
        let Some(candles_raw) = candles_map.get(&row.market_hash_name) else { continue };
        let mut candles_sorted = candles_raw.clone();
        candles_sorted.sort_by(|a, b| a.candle_date.cmp(&b.candle_date));
        let steam_candles: Vec<&CandleRow> = candles_sorted
            .iter()
            .filter(|c| c.steam_price.map(|v| v > 0.0).unwrap_or(false))
            .collect();
        if steam_candles.len() < (hold_days as usize + 6) {
            continue;
        }
        let mut by_date: HashMap<NaiveDate, &CandleRow> = HashMap::new();
        for &c in &steam_candles {
            if let Ok(d) = NaiveDate::parse_from_str(&c.candle_date, "%Y-%m-%d") {
                by_date.insert(d, c);
            }
        }
        let obs_buy_ratio = match (row.steam_sell_price, row.steam_buy_price) {
            (Some(s), Some(b)) if b > 0.0 && b <= s => Some((b / s).clamp(0.45, 0.99)),
            _ => None,
        };
        let tp_depth = row.uuyp_sell_num.unwrap_or(0)
            + row.buff_sell_num.unwrap_or(0)
            + row.c5_sell_num.unwrap_or(0);
        let mut c_ptr = 0usize;
        let mut item_had_trade = false;

        for idx in 6..steam_candles.len() {
            let entry = steam_candles[idx];
            while c_ptr < candles_sorted.len() && candles_sorted[c_ptr].candle_date <= entry.candle_date {
                c_ptr += 1;
            }
            let Ok(d_entry) = NaiveDate::parse_from_str(&entry.candle_date, "%Y-%m-%d") else { continue };
            let mut exit_c = None;
            for delta in 0..=2 {
                if let Some(&cand) = by_date.get(&(d_entry + Duration::days(hold_days + delta))) {
                    exit_c = Some(cand);
                    break;
                }
            }
            let Some(exit_c) = exit_c else { continue };
            let Some(entry_steam) = entry.steam_price.filter(|&v| v > 0.0) else { continue };
            let Some(exit_steam) = exit_c.steam_price.filter(|&v| v > 0.0) else { continue };

            let plats = [
                ("uuyp", entry.uuyp_price),
                ("eco", entry.eco_price),
                ("buff", entry.buff_price),
                ("c5", entry.c5_price),
            ];
            let Some((best_plat, buy_price)) = plats
                .into_iter()
                .filter_map(|(k, v)| v.filter(|&p| p > 0.0).map(|p| (k, p)))
                .min_by(|a, b| a.1.total_cmp(&b.1))
            else {
                continue;
            };

            let pit_slice = &candles_sorted[..c_ptr];
            let r7_start = pit_slice.len().saturating_sub(7);
            let r7_ohlc: Vec<f64> = pit_slice[r7_start..]
                .iter()
                .filter_map(|c| {
                    if c.steam_low.map(|l| l > 0.0).unwrap_or(false) {
                        c.steam_price.filter(|&p| p > 0.0)
                    } else {
                        None
                    }
                })
                .collect();
            let pit_steam_avg_7d = if r7_ohlc.len() >= 5 {
                Some(round2(r7_ohlc.iter().sum::<f64>() / r7_ohlc.len() as f64))
            } else {
                None
            };

            let pit_ssn = if entry.source.as_deref() != Some("snapshot")
                && entry.volume.map(|v| v > 0).unwrap_or(false)
                && !is_polluted_vol(entry.volume, row)
            {
                entry.volume
            } else {
                row.steam_sell_num
            };
            let mut pit_snap = row.clone();
            pit_snap.steam_sell_price = Some(entry_steam);
            pit_snap.steam_buy_price = obs_buy_ratio.map(|r| round2(entry_steam * r));
            pit_snap.steam_sell_num = pit_ssn;
            pit_snap.steam_volume_24h = entry.volume.or(row.steam_volume_24h).or(Some(120));
            pit_snap.steam_avg_7d = pit_steam_avg_7d;
            pit_snap.buff_avg_7d = None;
            pit_snap.uuyp_avg_7d = None;
            pit_snap.c5_avg_7d = None;
            pit_snap.avg_7d_updated_at = None;
            pit_snap.steam_turnover_24h = None;
            pit_snap.steam_live_volume_24h = None;
            pit_snap.steam_median_price = None;
            pit_snap.steam_buy_updated_at = None;
            pit_snap.steam_price_updated_at = None;
            pit_snap.uuyp_updated_at = None;
            pit_snap.buff_updated_at = None;
            pit_snap.c5_updated_at = None;
            pit_snap.steam_verified_at = None;
            pit_snap.steam_price_source = None;
            pit_snap.uuyp_sell_price = entry.uuyp_price;
            pit_snap.eco_sell_price = entry.eco_price;
            pit_snap.buff_sell_price = entry.buff_price;
            pit_snap.c5_sell_price = entry.c5_price;
            pit_snap.change_1d_hint = None;
            pit_snap.change_7d_hint = None;
            pit_snap.change_30d_hint = None;
            let reg = (
                mkt_s_chg5.get(&entry.candle_date).copied().unwrap_or(0.0),
                mkt_u_chg7.get(&entry.candle_date).copied().unwrap_or(0.0),
            );
            let scored = score_item_with_regime(&pit_snap, pit_slice, strategy, "best", false, reg);
            let pred_steam = scored
                .predicted_clearing_7d
                .or(scored.predicted_steam_sell_7d)
                .or(scored.clearing_sell_price)
                .or(scored.steam_sell_price);
            let Some(pred_ratio) = scored
                .predicted_ratio_7d
                .or(scored.ratio_clearing)
                .or(scored.ratio_sell)
            else {
                continue;
            };

            let exit_bid = obs_buy_ratio.map(|r| round2(exit_steam * r));
            let exit_ssn = if exit_c.source.as_deref() != Some("snapshot")
                && exit_c.volume.map(|v| v > 0).unwrap_or(false)
                && !is_polluted_vol(exit_c.volume, row)
            {
                exit_c.volume
            } else {
                row.steam_sell_num
            };
            let exit_clearing = match (exit_bid, exit_c.steam_low.filter(|&v| v > 0.0)) {
                (None, Some(low)) => round2(exit_steam.min(low)),
                _ => compute_clearing_sell_price(
                    Some(exit_steam),
                    exit_bid,
                    if tp_depth > 0 { Some(tp_depth) } else { None },
                    exit_ssn,
                    None,
                )
                .unwrap_or(exit_steam),
            };

            let outcome = evaluate_case_outcome(
                buy_price,
                Some(pred_ratio),
                Some(exit_clearing),
                pred_steam,
                max_success_ratio,
                max_drift,
                max_price_drop_pct,
            );
            let Some(act_r) = outcome.actual_ratio else { continue };
            let ask_outcome = evaluate_case_outcome(
                buy_price,
                Some(pred_ratio),
                Some(exit_steam),
                pred_steam,
                max_success_ratio,
                max_drift,
                max_price_drop_pct,
            );
            let inst_buy_r = exit_bid.and_then(|b| calc_knife_ratio(Some(buy_price), Some(b)));

            let failure_reason = if outcome.is_success {
                String::new()
            } else if outcome.sell_price_error_pct.map(|e| e < -max_price_drop_pct).unwrap_or(false) {
                "7日可成交价跌幅超5%".to_string()
            } else if act_r > max_success_ratio && outcome.ratio_drift.map(|d| d <= max_drift).unwrap_or(true) {
                format!("贴边买入微跌破{max_success_ratio:.2}")
            } else if outcome.ratio_drift.map(|d| d > max_drift).unwrap_or(false) {
                "实际滑点超+0.03".to_string()
            } else {
                "折扣超标".to_string()
            };

            item_had_trade = true;
            let is_rec = passes_v3_gates(&scored, goal, max_success_ratio, 5.0);
            all_trades.push(TradeSample {
                market_hash_name: row.market_hash_name.clone(),
                name_cn: if row.name_cn.is_empty() { row.market_hash_name.clone() } else { row.name_cn.clone() },
                entry_date: entry.candle_date.clone(),
                exit_date: exit_c.candle_date.clone(),
                buy_platform: best_plat.to_string(),
                buy_price: round2(buy_price),
                entry_steam_price: round2(entry_steam),
                predicted_steam_price: round2(pred_steam.unwrap_or(entry_steam)),
                exit_steam_price: outcome.actual_steam_sell_price.unwrap_or(round2(exit_clearing)),
                exit_steam_ask_price: round2(exit_steam),
                sell_price_error_pct: outcome.sell_price_error_pct,
                abs_sell_price_error_pct: outcome.abs_sell_price_error_pct,
                predicted_ratio: pred_ratio,
                actual_ratio: act_r,
                actual_ask_ratio: ask_outcome.actual_ratio,
                instant_buy_ratio: inst_buy_r,
                actual_zhe: round2(act_r * 10.0),
                ratio_drift: outcome.ratio_drift,
                is_low_slippage: outcome.is_low_slippage,
                liquidity_tier: scored.liquidity_tier,
                total_score: scored.total_score,
                risk_level: scored.risk_level,
                is_recommended: is_rec,
                is_success: outcome.is_success,
                ask_is_success: ask_outcome.is_success,
                failure_reason,
            });
        }
        if item_had_trade {
            items_tested += 1;
        }
    }

    let rec_refs: Vec<&TradeSample> = all_trades.iter().filter(|t| t.is_recommended).collect();
    let hs_refs: Vec<&TradeSample> = rec_refs.iter().copied().filter(|t| t.total_score >= 75.0).collect();
    let fail_refs: Vec<&TradeSample> = rec_refs.iter().copied().filter(|t| !t.is_success).collect();
    let non_refs: Vec<&TradeSample> = all_trades.iter().filter(|t| !t.is_recommended).collect();
    let risk_refs: Vec<&TradeSample> = all_trades.iter().filter(|t| t.risk_level == "high").collect();
    let all_refs: Vec<&TradeSample> = all_trades.iter().collect();

    let rec_summary = summarize_cohort(&rec_refs);
    let hs_summary = summarize_cohort(&hs_refs);
    let non_summary = summarize_cohort(&non_refs);
    let base_summary = summarize_cohort(&all_refs);
    let risk_summary = summarize_cohort(&risk_refs);

    let mut score_bands = Vec::new();
    for (label, lo, hi) in [
        ("0-50分", 0.0, 50.0),
        ("50-65分", 50.0, 65.0),
        ("65-75分", 65.0, 75.0),
        ("75-82分", 75.0, 82.0),
        ("82-100分", 82.0, 101.0),
    ] {
        let b_refs: Vec<&TradeSample> = all_trades
            .iter()
            .filter(|t| t.total_score >= lo && t.total_score < hi)
            .collect();
        let mut obj = summarize_cohort(&b_refs);
        if let Some(m) = obj.as_object_mut() {
            m.insert("label".to_string(), json!(label));
            m.insert("min_score".to_string(), json!(lo));
            m.insert("max_score".to_string(), json!(hi.min(100.0)));
        }
        score_bands.push(obj);
    }

    let mut fail_counts: HashMap<String, usize> = HashMap::new();
    for t in &fail_refs {
        if !t.failure_reason.is_empty() {
            *fail_counts.entry(t.failure_reason.clone()).or_insert(0) += 1;
        }
    }
    let mut fc_vec: Vec<(String, usize)> = fail_counts.into_iter().collect();
    fc_vec.sort_by(|a, b| b.1.cmp(&a.1));
    let mut failure_breakdown = serde_json::Map::new();
    for (k, v) in fc_vec {
        failure_breakdown.insert(k, json!(v));
    }

    let unique_dates: Vec<String> = all_trades
        .iter()
        .map(|t| t.entry_date.clone())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    let split_date = if unique_dates.len() >= 2 {
        Some(unique_dates[unique_dates.len() / 2].clone())
    } else {
        None
    };
    let (in_sample, out_of_sample, base_in, base_out) = if let Some(ref sd) = split_date {
        let is_r: Vec<&TradeSample> = rec_refs.iter().copied().filter(|t| &t.entry_date < sd).collect();
        let oos_r: Vec<&TradeSample> = rec_refs.iter().copied().filter(|t| &t.entry_date >= sd).collect();
        let bi: Vec<&TradeSample> = all_refs.iter().copied().filter(|t| &t.entry_date < sd).collect();
        let bo: Vec<&TradeSample> = all_refs.iter().copied().filter(|t| &t.entry_date >= sd).collect();
        (summarize_cohort(&is_r), summarize_cohort(&oos_r), summarize_cohort(&bi), summarize_cohort(&bo))
    } else {
        (summarize_cohort(&[]), summarize_cohort(&[]), summarize_cohort(&[]), summarize_cohort(&[]))
    };

    let f_opt = |v: &Value, k: &str| v.get(k).and_then(|x| x.as_f64());
    let u_opt = |v: &Value, k: &str| v.get(k).and_then(|x| x.as_u64()).unwrap_or(0);
    let is_alpha = match (f_opt(&in_sample, "success_rate_pct"), f_opt(&base_in, "success_rate_pct")) {
        (Some(a), Some(b)) => Some(round1(a - b)),
        _ => None,
    };
    let oos_alpha = match (f_opt(&out_of_sample, "success_rate_pct"), f_opt(&base_out, "success_rate_pct")) {
        (Some(a), Some(b)) => Some(round1(a - b)),
        _ => None,
    };
    let temporal_diff = match (f_opt(&in_sample, "success_rate_pct"), f_opt(&out_of_sample, "success_rate_pct")) {
        (Some(a), Some(b)) => Some(round1(b - a)),
        _ => None,
    };

    let is_group_a = |name: &str| -> bool {
        let mut h = Md5::new();
        h.update(name.as_bytes());
        h.finalize()[0] % 2 == 0
    };
    let ga_refs: Vec<&TradeSample> = rec_refs.iter().copied().filter(|t| is_group_a(&t.market_hash_name)).collect();
    let gb_refs: Vec<&TradeSample> = rec_refs.iter().copied().filter(|t| !is_group_a(&t.market_hash_name)).collect();
    let group_a = summarize_cohort(&ga_refs);
    let group_b = summarize_cohort(&gb_refs);
    let ab_gap = match (f_opt(&group_a, "success_rate_pct"), f_opt(&group_b, "success_rate_pct")) {
        (Some(a), Some(b)) => Some(round1((a - b).abs())),
        _ => None,
    };

    let mut warnings = Vec::new();
    if items_tested < 40 || rec_refs.len() < 40 || u_opt(&in_sample, "count") < 10 || u_opt(&out_of_sample, "count") < 10 || ga_refs.len() < 10 || gb_refs.len() < 10 {
        warnings.push("部分验证切片样本量偏小 (<10笔或总数<40)，建议分层扩充历史案例库".to_string());
    }
    if u_opt(&in_sample, "count") >= 10 && u_opt(&out_of_sample, "count") >= 10 {
        if let Some(d) = temporal_diff {
            if d < -10.0 {
                if oos_alpha.map(|a| a >= 15.0).unwrap_or(false) {
                    warnings.push("近期受大盘走弱影响绝对胜率小幅回落（样本外仍保持显著正超额）".to_string());
                } else {
                    warnings.push("近期样本外胜率较前期下降明显".to_string());
                }
            }
        }
    }
    if ga_refs.len() >= 10 && gb_refs.len() >= 10 && ab_gap.map(|g| g > 10.0).unwrap_or(false) {
        warnings.push("A/B 跨饰品分组胜率差距较大".to_string());
    }
    let temp_ov = u_opt(&in_sample, "count") >= 10
        && u_opt(&out_of_sample, "count") >= 10
        && temporal_diff.map(|d| d < -15.0).unwrap_or(false)
        && (oos_alpha.map(|a| a < 12.0).unwrap_or(true)
            || is_alpha.zip(oos_alpha).map(|(ia, oa)| oa < ia * 0.45).unwrap_or(false));
    let ab_ov = ga_refs.len() >= 10 && gb_refs.len() >= 10 && ab_gap.map(|g| g > 15.0).unwrap_or(false);
    let overfit_status = if temp_ov || ab_ov { "high" } else if !warnings.is_empty() { "medium" } else { "low" };
    let overfit_summary = if warnings.is_empty() {
        "时间前后段超额收益与跨饰品 A/B 盲测胜率表现一致，未见明显过拟合".to_string()
    } else {
        warnings.join("；")
    };

    let alpha_lift = match (f_opt(&rec_summary, "success_rate_pct"), f_opt(&base_summary, "success_rate_pct")) {
        (Some(r), Some(b)) => Some(round1(r - b)),
        _ => None,
    };
    let verdict = if all_trades.is_empty() {
        "当前本地历史 K 线样本不足（需先点「扩充真实历史样本」或「30天走势」），暂无法回测。".to_string()
    } else if rec_refs.is_empty() {
        format!(
            "共检验 {items_tested} 件饰品、{} 笔历史 {hold_days} 天模拟交易，在严格门槛 (≤ {max_success_ratio:.2} 折) 下暂未出现高分推荐样本，全市场对照组胜率 {}%。",
            all_trades.len(),
            f_opt(&base_summary, "success_rate_pct").unwrap_or(0.0)
        )
    } else {
        let lift_s = alpha_lift.map(|l| format!("（胜率比盲买对照组高 {l:+.1}%）。")).unwrap_or_else(|| "。".to_string());
        format!(
            "在 {items_tested} 件饰品、共 {} 笔 {hold_days} 天滚仓模拟中（达标线 ≤ {max_success_ratio:.2} 折且滑点 ≤ +{max_drift:.2}）：「算法推荐组」胜率 {}%、防亏滑点达标率 {}%、平均 {} 折、7天卖出价平均误差仅 {}%{lift_s}",
            all_trades.len(),
            f_opt(&rec_summary, "success_rate_pct").unwrap_or(0.0),
            f_opt(&rec_summary, "low_slippage_rate_pct").unwrap_or(0.0),
            f_opt(&rec_summary, "avg_actual_zhe").unwrap_or(0.0),
            f_opt(&rec_summary, "mae_sell_price_pct").unwrap_or(0.0),
        )
    };

    let top_k = |mut refs: Vec<&TradeSample>, lim: usize| -> Vec<TradeSample> {
        refs.sort_by(|a, b| b.entry_date.cmp(&a.entry_date).then(b.total_score.total_cmp(&a.total_score)));
        refs.into_iter().take(lim).cloned().collect()
    };
    let safe_lim = sample_limit.clamp(10, 300);
    let counts_by_cohort = json!({
        "recommended": rec_refs.len(),
        "high_score": hs_refs.len(),
        "recommended_fail": fail_refs.len(),
        "non_recommended": non_refs.len(),
        "all": all_refs.len(),
    });
    let samples_by_cohort = json!({
        "recommended": top_k(rec_refs, safe_lim),
        "high_score": top_k(hs_refs, safe_lim),
        "recommended_fail": top_k(fail_refs, safe_lim),
        "non_recommended": top_k(non_refs, safe_lim),
        "all": top_k(all_refs, safe_lim),
    });
    let clean_filter = if matches!(cohort_filter, "recommended" | "high_score" | "recommended_fail" | "non_recommended" | "all") {
        cohort_filter
    } else {
        "recommended"
    };
    let samples = samples_by_cohort.get(clean_filter).cloned().unwrap_or_else(|| json!([]));

    let st = db::get_all_settings();
    let h_target = st.get("history_target_items").and_then(|s| s.parse::<i64>().ok()).unwrap_or(300).clamp(50, 1000);
    let history_progress = json!({
        "deep_items_count": db::count_deep_history_items(30),
        "items_15d_count": db::count_deep_history_items(15),
        "target_items": h_target,
        "auto_enrich_enabled": st.get("history_auto_enrich").map(|s| s == "true").unwrap_or(true),
        "is_history_enriching": is_history_enriching,
        "last_history_enrich_at": st.get("last_history_enrich_at").cloned().unwrap_or_default(),
        "last_history_enrich_msg": st.get("last_history_enrich_msg").cloned().unwrap_or_default(),
    });

    json!({
        "hold_days": hold_days,
        "goal": goal,
        "cohort_filter": clean_filter,
        "sample_total_in_filter": counts_by_cohort.get(clean_filter).and_then(|v| v.as_u64()).unwrap_or(0),
        "counts_by_cohort": counts_by_cohort,
        "samples_by_cohort": samples_by_cohort,
        "items_tested": items_tested,
        "max_success_ratio": max_success_ratio,
        "max_drift": max_drift,
        "max_price_drop_pct": max_price_drop_pct,
        "recommended_cohort": rec_summary,
        "high_score_cohort": hs_summary,
        "non_recommended_cohort": non_summary,
        "baseline_cohort": base_summary,
        "high_risk_cohort": risk_summary,
        "score_bands": score_bands,
        "alpha_success_lift": alpha_lift,
        "failure_breakdown": failure_breakdown,
        "validation": {
            "split_date": split_date,
            "in_sample": in_sample,
            "out_of_sample": out_of_sample,
            "in_sample_alpha_pct": is_alpha,
            "out_of_sample_alpha_pct": oos_alpha,
            "temporal_oos_diff_pct": temporal_diff,
            "group_a": group_a,
            "group_b": group_b,
            "ab_win_gap_pct": ab_gap,
            "overfit_status": overfit_status,
            "overfit_warnings": warnings,
            "overfit_summary": overfit_summary,
        },
        "history_progress": history_progress,
        "feasibility_verdict": verdict,
        "samples": samples,
    })
}

fn round_robin_pick(mut buckets: BTreeMap<(String, String), Vec<(i64, String, String)>>, max_count: usize) -> (Vec<String>, BTreeSet<(String, String)>) {
    let mut ordered: BTreeMap<(String, String), Vec<String>> = BTreeMap::new();
    for (bk, cands) in buckets.iter_mut() {
        let mut by_cat: BTreeMap<String, Vec<(i64, String)>> = BTreeMap::new();
        cands.sort_by(|a, b| b.0.cmp(&a.0));
        for (vol, cat, name) in cands.drain(..) {
            by_cat.entry(cat).or_default().push((vol, name));
        }
        let mut spread = Vec::new();
        let mut keys: Vec<String> = by_cat.keys().cloned().collect();
        while !keys.is_empty() {
            let mut next = Vec::new();
            for ck in keys {
                if let Some(v) = by_cat.get_mut(&ck) {
                    if !v.is_empty() {
                        spread.push(v.remove(0).1);
                    }
                    if !v.is_empty() {
                        next.push(ck);
                    }
                }
            }
            keys = next;
        }
        ordered.insert(bk.clone(), spread);
    }
    let mut selected = Vec::new();
    let mut covered = BTreeSet::new();
    let mut bkeys: Vec<(String, String)> = ordered.keys().cloned().collect();
    while selected.len() < max_count && !bkeys.is_empty() {
        let mut next = Vec::new();
        for bk in bkeys {
            if selected.len() >= max_count { break; }
            if let Some(v) = ordered.get_mut(&bk) {
                if !v.is_empty() {
                    selected.push(v.remove(0));
                    covered.insert(bk.clone());
                }
                if !v.is_empty() {
                    next.push(bk);
                }
            }
        }
        bkeys = next;
    }
    (selected, covered)
}

pub async fn enrich_history_for_backtest(limit: usize) -> Value {
    let token = db::get_setting("csqaq_token", "").trim().to_string();
    let sdt_key = db::get_setting("steamdt_api_key", "").trim().to_string();
    if token.is_empty() && sdt_key.is_empty() {
        return json!({"ok": false, "enriched_count": 0, "message": "未配置 SteamDT API_KEY 或 CSQAQ ApiToken"});
    }
    let rows = db::fetch_all_items_with_snapshots().unwrap_or_default();
    let candles_map = db::fetch_candles_grouped(120).unwrap_or_default();
    let cutoff = (Utc::now() - Duration::days(7)).format("%Y-%m-%dT%H:%M:%S+00:00").to_string();
    let mut t1: BTreeMap<(String, String), Vec<(i64, String, String)>> = BTreeMap::new();
    let mut t2: BTreeMap<(String, String), Vec<(i64, String, String)>> = BTreeMap::new();

    for r in &rows {
        if r.history_90d_fetched_at.as_deref().map(|f| !f.is_empty() && f >= cutoff.as_str()).unwrap_or(false) {
            continue;
        }
        let item_cs = candles_map.get(&r.market_hash_name);
        let cs_len = item_cs.map(|v| v.len()).unwrap_or(0);
        let has_avg7 = r.steam_avg_7d.map(|v| v > 0.0).unwrap_or(false);
        let has_ohlc = item_cs
            .map(|v| v.iter().rev().take(14).any(|c| c.steam_low.map(|l| l > 0.0).unwrap_or(false)))
            .unwrap_or(false);
        if cs_len >= 60 && (sdt_key.is_empty() || (has_avg7 && has_ohlc)) {
            continue;
        }
        let Some(ss) = r.steam_sell_price.filter(|&v| v >= 5.0) else { continue };
        if sdt_key.is_empty() && r.csqaq_good_id.is_none() { continue; }
        let supply = r
            .uuyp_sell_num
            .unwrap_or(0)
            .max(r.buff_sell_num.unwrap_or(0))
            .max(r.c5_sell_num.unwrap_or(0));
        if supply < 5 { continue; }
        let Some(best_buy) = [r.uuyp_sell_price, r.buff_sell_price, r.c5_sell_price]
            .into_iter()
            .flatten()
            .filter(|&p| p > 0.0)
            .reduce(f64::min)
        else { continue };
        if !(5.0..=1500.0).contains(&best_buy) { continue; }
        let Some(ratio) = calc_knife_ratio(Some(best_buy), Some(ss)).filter(|&v| (0.45..=0.95).contains(&v)) else { continue };
        let sb = r.steam_buy_price.unwrap_or(0.0);
        let spread = if sb > 0.0 && sb <= ss { (ss - sb) / ss * 100.0 } else { 99.0 };
        let tp = r.uuyp_sell_num.unwrap_or(0) + r.buff_sell_num.unwrap_or(0) + r.c5_sell_num.unwrap_or(0);
        let ptier = if best_buy < 30.0 { "5-30" } else if best_buy < 100.0 { "30-100" } else if best_buy < 300.0 { "100-300" } else { "300+" };
        let cat = if r.category.is_empty() { "其他饰品".to_string() } else { r.category.clone() };
        let is_souvenir = r.market_hash_name.contains("Souvenir") || r.name_cn.contains("纪念品");
        let is_bad_wear = r.market_hash_name.contains("(Battle-Scarred)") || r.market_hash_name.contains("(Well-Worn)");
        let min_ssn_req = if r.market_hash_name.contains("(Factory New)") { 150 } else { 60 };
        let ssn_val = r.steam_sell_num.unwrap_or(0);
        if !is_souvenir && !is_bad_wear && ssn_val >= min_ssn_req && tp >= 60 && spread <= 15.0 && ratio <= 0.85 {
            let rtier = if ratio <= 0.78 { "actionable<=0.78" } else { "control<=0.85" };
            t1.entry((ptier.to_string(), rtier.to_string())).or_default().push((tp, cat, r.market_hash_name.clone()));
        } else {
            t2.entry((ptier.to_string(), "fallback".to_string())).or_default().push((tp, cat, r.market_hash_name.clone()));
        }
    }

    let (mut selected, mut covered) = round_robin_pick(t1, limit);
    if selected.len() < limit {
        let (extra, ecov) = round_robin_pick(t2, limit - selected.len());
        selected.extend(extra);
        covered.extend(ecov);
    }
    let mut enriched = 0usize;
    let mut enriched_names = Vec::new();
    for name in &selected {
        if enrich_item_history_only(name, 90).await {
            enriched += 1;
            enriched_names.push(name.clone());
        }
    }
    let total_15 = db::count_deep_history_items(15);
    let deep_30 = db::count_deep_history_items(30);
    json!({
        "ok": true,
        "enriched_count": enriched,
        "attempted_count": selected.len(),
        "enriched_items": enriched_names,
        "total_history_items": total_15,
        "deep_history_items": deep_30,
        "buckets_covered": covered.len(),
        "message": format!("已按分层新拉取 {enriched} 件真实 90 日曲线（深度 ≥30天 {deep_30} 件 · ≥15天 {total_15} 件）"),
    })
}
