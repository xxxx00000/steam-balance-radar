use crate::config::{round1, round2, round4, utc_now_iso};
use crate::db::{self, ItemSnapshotRow, TestCaseRow};
use crate::providers::{enrich_item_history_only, fetch_price_overview};
use crate::scoring::{
    build_smart_picks, goal_to_strategy, latest_market_regime, plain_advice_text, score_item,
    score_item_with_regime, snapshot_clearing_price,
};
use crate::steam_fee::calc_knife_ratio;
use chrono::{DateTime, Duration, NaiveDateTime, Utc};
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

pub use crate::domain::backtest_engine::{evaluate_case_outcome, run_historical_backtest_pure};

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

#[allow(clippy::too_many_arguments)]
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
    let rows = db::fetch_all_items_with_snapshots().unwrap_or_default();
    let candles_map = db::fetch_candles_grouped(120).unwrap_or_default();
    let st = db::get_all_settings();
    let hp = json!({
        "deep_items_count": db::count_deep_history_items(30),
        "items_15d_count": db::count_deep_history_items(15),
        "target_items": st.get("history_target_items").and_then(|s| s.parse::<i64>().ok()).unwrap_or(300).clamp(50, 1000),
        "auto_enrich_enabled": st.get("history_auto_enrich").map(|s| s == "true").unwrap_or(true),
        "is_history_enriching": is_history_enriching,
        "last_history_enrich_at": st.get("last_history_enrich_at").cloned().unwrap_or_default(),
        "last_history_enrich_msg": st.get("last_history_enrich_msg").cloned().unwrap_or_default(),
    });
    run_historical_backtest_pure(
        &rows, &candles_map, hold_days, goal, max_success_ratio, max_drift,
        max_price_drop_pct, cohort_filter, sample_limit, hp,
    )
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
