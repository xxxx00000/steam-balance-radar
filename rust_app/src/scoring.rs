//! DAHC-V1 Dual-Anchor Hard-Currency Steam Balance Arbitrage Engine (Rust parity with scoring.py).

use crate::config::{round1, round2, round4};
use crate::db::{CandleRow, ItemSnapshotRow};
use crate::steam_fee::{build_platform_links, calc_knife_ratio, calc_steam_net_proceeds};
use chrono::{DateTime, NaiveDateTime, Utc};
use serde::Serialize;
use serde_json::Value;
use std::collections::{BTreeMap, HashMap};

pub const DISCOUNT_TIER_PRESETS: &[(f64, &str)] = &[
    (0.70, "≤7.0折"),
    (0.75, "≤7.5折"),
    (0.78, "≤7.8折"),
    (0.80, "≤8.0折"),
    (0.82, "≤8.2折"),
    (0.85, "≤8.5折"),
    (0.88, "≤8.8折"),
];

pub fn goal_to_strategy(goal: &str) -> &'static str {
    match goal {
        "cheap" => "max_discount",
        "fast" => "fast_liquid",
        "instant" => "instant_bid",
        _ => "balanced",
    }
}

pub fn tier_rank(tier: &str) -> i32 {
    match tier {
        "S" => 4,
        "A" => 3,
        "B" => 2,
        "C" => 1,
        _ => 0,
    }
}

fn platform_label(plat: &str) -> &'static str {
    match plat {
        "uuyp" => "悠悠有品",
        "eco" => "ECO",
        "buff" => "BUFF",
        "c5" => "C5",
        _ => "--",
    }
}

fn is_high_risk_tag(tag: &str) -> bool {
    matches!(
        tag,
        "纪念品冷门风险"
            | "高磨损低流通"
            | "冷门杂项慢周转"
            | "崭新卡磨损溢价陷阱"
            | "高价饰品Steam成交慢"
            | "Steam实测低成交"
            | "低流动性"
            | "买卖价差大"
            | "Steam倒挂异常价"
            | "缺少Steam求购价"
            | "跨平台异常低价"
            | "持续阴跌"
            | "第三方急跌滞后风险"
            | "单日异动风险"
            | "Steam短期虚高"
            | "高位偏贵"
            | "短线暴涨防回落"
            | "高波动风险"
            | "低价分币税损耗"
    )
}

#[inline]
pub fn clamp(val: f64, lo: f64, hi: f64) -> f64 {
    val.max(lo).min(hi)
}

fn quantile(sorted_vals: &[f64], q: f64) -> f64 {
    if sorted_vals.is_empty() {
        return 0.0;
    }
    let pos = q.clamp(0.0, 1.0) * (sorted_vals.len() - 1) as f64;
    let lo = pos.floor() as usize;
    let hi = pos.ceil() as usize;
    if lo == hi {
        sorted_vals[lo]
    } else {
        sorted_vals[lo] * (hi as f64 - pos) + sorted_vals[hi] * (pos - lo as f64)
    }
}

fn max_drawdown_pct(vals: &[f64]) -> f64 {
    if vals.is_empty() {
        return 0.0;
    }
    let mut peak = vals[0];
    let mut max_dd = 0.0_f64;
    for &p in vals {
        if p > peak {
            peak = p;
        }
        if peak > 0.0 {
            let dd = (peak - p) / peak;
            if dd > max_dd {
                max_dd = dd;
            }
        }
    }
    max_dd
}

fn median_in_place(vals: &mut [f64]) -> f64 {
    if vals.is_empty() {
        return 0.0;
    }
    vals.sort_by(|a, b| a.total_cmp(b));
    let n = vals.len();
    if n % 2 == 1 {
        vals[n / 2]
    } else {
        (vals[n / 2 - 1] + vals[n / 2]) / 2.0
    }
}

pub fn calc_cv(values: &[f64]) -> f64 {
    let clean: Vec<f64> = values.iter().copied().filter(|&v| v > 0.0).collect();
    if clean.len() < 2 {
        return 0.0;
    }
    let n = clean.len() as f64;
    let mean = clean.iter().sum::<f64>() / n;
    if mean <= 0.0 {
        return 0.0;
    }
    let var = clean.iter().map(|x| (x - mean) * (x - mean)).sum::<f64>() / n;
    round4(var.max(0.0).sqrt() / mean)
}

pub fn linear_regression_stats(values: &[f64]) -> (f64, f64) {
    let clean: Vec<f64> = values.iter().copied().filter(|&v| v > 0.0).collect();
    let n = clean.len();
    if n < 2 {
        return (0.0, 0.0);
    }
    let nf = n as f64;
    let mean_y = clean.iter().sum::<f64>() / nf;
    if mean_y <= 0.0 {
        return (0.0, 0.0);
    }
    let mean_x = (nf - 1.0) / 2.0;
    let mut ss_xx = 0.0;
    let mut ss_yy = 0.0;
    let mut ss_xy = 0.0;
    for (i, &y) in clean.iter().enumerate() {
        let dx = i as f64 - mean_x;
        let dy = y - mean_y;
        ss_xx += dx * dx;
        ss_yy += dy * dy;
        ss_xy += dx * dy;
    }
    if ss_xx <= 0.0 || ss_yy <= 1e-12 {
        return (0.0, 0.0);
    }
    let slope = ss_xy / ss_xx;
    let r = ss_xy / (ss_xx * ss_yy).sqrt();
    let r_sq = (r * r).clamp(0.0, 1.0);
    (round4((slope / mean_y) * 100.0), round4(r_sq))
}

fn parse_iso_ts(raw: Option<&str>) -> Option<DateTime<Utc>> {
    let text = raw?.trim();
    if text.is_empty() {
        return None;
    }
    if let Ok(dt) = DateTime::parse_from_rfc3339(text) {
        return Some(dt.with_timezone(&Utc));
    }
    let normalized = text.replace('Z', "");
    NaiveDateTime::parse_from_str(&normalized, "%Y-%m-%dT%H:%M:%S")
        .ok()
        .map(|ndt| DateTime::<Utc>::from_naive_utc_and_offset(ndt, Utc))
}

fn is_platform_stale(plat_ts: Option<&str>, snap_ts: Option<&str>, max_age_sec: i64) -> bool {
    if let (Some(p_dt), Some(s_dt)) = (parse_iso_ts(plat_ts), parse_iso_ts(snap_ts)) {
        return (s_dt - p_dt).num_seconds() > max_age_sec;
    }
    false
}

fn is_c5_stale(snap: &ItemSnapshotRow) -> bool {
    let Some(c5p) = snap.c5_sell_price else {
        return false;
    };
    if c5p <= 0.0 {
        return false;
    }
    if snap.source.as_deref() == Some("csqaq")
        && snap.c5_updated_at.as_deref().unwrap_or("").is_empty()
    {
        return true;
    }
    is_platform_stale(
        snap.c5_updated_at.as_deref(),
        snap.snapshot_updated_at.as_deref(),
        129_600,
    )
}

fn is_valid_fresh_bid(snap: &ItemSnapshotRow, steam_sell: Option<f64>, steam_buy: Option<f64>) -> bool {
    let (Some(ss), Some(sb)) = (steam_sell, steam_buy) else {
        return false;
    };
    if ss <= 0.0 || sb <= 0.0 || sb > ss {
        return false;
    }
    if snap.source.as_deref() == Some("csqaq") {
        if let (Some(bt), Some(st)) = (snap.steam_buy_updated_at.as_deref(), snap.snapshot_updated_at.as_deref()) {
            if !bt.is_empty() && bt == st {
                return true;
            }
        }
    }
    let buy_dt = parse_iso_ts(snap.steam_buy_updated_at.as_deref());
    let sell_dt = parse_iso_ts(
        snap.steam_price_updated_at
            .as_deref()
            .or(snap.snapshot_updated_at.as_deref()),
    );
    if let (Some(b), Some(s)) = (buy_dt, sell_dt) {
        if (s - b).num_seconds().abs() > 21_600 {
            return false;
        }
    }
    if buy_dt.is_none() && snap.steam_price_source.as_deref() == Some("steamdt") && (ss - sb) / ss > 0.14 {
        return false;
    }
    true
}

fn is_toxic_structure(mhn: &str, name_cn: &str) -> (bool, bool, bool, bool) {
    let is_souvenir = mhn.contains("Souvenir") || name_cn.contains("纪念品");
    let is_bad_wear = mhn.contains("(Battle-Scarred)")
        || mhn.contains("(Well-Worn)")
        || name_cn.contains("战痕累累")
        || name_cn.contains("破损不堪");
    let is_container = mhn.contains("Case")
        || name_cn.contains("武器箱")
        || mhn.contains("Capsule")
        || name_cn.contains("胶囊");
    let is_misc_junk = mhn.starts_with("Sticker |")
        || name_cn.contains("印花 |")
        || mhn.contains("Sticker Capsule")
        || mhn.contains("Autograph")
        || name_cn.contains("印花胶囊")
        || name_cn.contains("签名胶囊")
        || name_cn.contains("涂鸦箱")
        || mhn.contains("Graffiti")
        || name_cn.contains("涂鸦")
        || mhn.contains("Patch |")
        || name_cn.contains("布章")
        || (mhn.starts_with("Pin") || (name_cn.contains("胸章") && !is_container))
        || (mhn.contains("StatTrak") && (mhn.contains("Music Kit") || name_cn.contains("音乐盒")));
    (is_souvenir, is_bad_wear, is_misc_junk, is_container)
}

pub fn compute_clearing_sell_price(
    steam_sell: Option<f64>,
    steam_buy: Option<f64>,
    tp_depth: Option<i64>,
    steam_sell_num: Option<i64>,
    steam_median_price: Option<f64>,
) -> Option<f64> {
    let ss = steam_sell?;
    if ss <= 0.0 {
        return None;
    }
    let Some(sb) = steam_buy else {
        return Some(round2(ss * 0.94));
    };
    if sb <= 0.0 || sb > ss {
        return Some(round2(ss * 0.94));
    }
    let spread_pct = ((ss - sb) / ss) * 100.0;
    let mut w_ask = if spread_pct <= 5.0 {
        0.55
    } else if spread_pct <= 10.0 {
        0.55 - ((spread_pct - 5.0) / 5.0) * 0.30
    } else if spread_pct <= 18.0 {
        0.25 - ((spread_pct - 10.0) / 8.0) * 0.20
    } else {
        0.0
    };
    if let Some(d) = tp_depth {
        if d < 100 {
            w_ask *= (d as f64 / 100.0).max(0.0);
        }
    }
    if let Some(ssn) = steam_sell_num {
        if ssn < 25 {
            w_ask *= (ssn as f64 / 25.0).max(0.0);
        }
    }
    let undercut = if spread_pct <= 6.0 { 0.99 } else { 0.98 };
    let mut est = sb + w_ask * (ss - sb);
    est = est.min(ss * undercut).max(sb);
    if let Some(med) = steam_median_price {
        if med > 0.0 {
            est = est.min(med * 0.995).max(sb);
        }
    }
    Some(round2(est))
}

pub fn snapshot_clearing_price(snap: &ItemSnapshotRow) -> Option<f64> {
    let ss = snap.steam_sell_price.filter(|&v| v > 0.0)?;
    let valid_b = is_valid_fresh_bid(snap, Some(ss), snap.steam_buy_price);
    let sb = if valid_b { snap.steam_buy_price } else { None };
    let mut anchors = vec![ss];
    if let Some(avg7) = snap.steam_avg_7d.filter(|&v| v > 0.0) {
        anchors.push(avg7);
    }
    if valid_b {
        let tp = snap.uuyp_sell_num.unwrap_or(0)
            + snap.buff_sell_num.unwrap_or(0)
            + snap.c5_sell_num.unwrap_or(0);
        if let Some(clr) = compute_clearing_sell_price(
            Some(ss),
            sb,
            if tp > 0 { Some(tp) } else { None },
            snap.steam_sell_num,
            snap.steam_median_price,
        ) {
            anchors.push(clr);
        }
    }
    let mut val = anchors.into_iter().reduce(f64::min).unwrap_or(ss);
    if let Some(b) = sb {
        val = val.max(b);
    }
    Some(round2(val))
}

pub fn compute_listing_guidance(
    steam_sell: Option<f64>,
    steam_buy: Option<f64>,
    valid_bid: bool,
    exec_sell: Option<f64>,
    steam_avg_7d: Option<f64>,
    steam_highs: &[f64],
) -> (Option<f64>, Option<f64>, Option<f64>, Option<f64>) {
    let Some(ss) = steam_sell.filter(|&v| v > 0.0) else {
        return (None, None, None, None);
    };
    let inst_p = if valid_bid {
        steam_buy.map(round2).unwrap_or_else(|| round2(ss * 0.96))
    } else {
        round2(ss * 0.96)
    };
    let inst_net = calc_steam_net_proceeds(inst_p).net_proceeds;

    let base_exec = exec_sell.unwrap_or(ss);
    let start = steam_highs.len().saturating_sub(7);
    let mut rec_highs: Vec<f64> = steam_highs[start..].iter().copied().filter(|&v| v > 0.0).collect();
    rec_highs.sort_by(|a, b| a.total_cmp(b));
    let q45 = if rec_highs.len() >= 3 {
        quantile(&rec_highs, 0.45)
    } else {
        ss
    };
    let avg_cap = steam_avg_7d.filter(|&v| v > 0.0).map(|v| v * 1.025).unwrap_or(ss * 1.03);
    let list_p = round2(base_exec.max(q45.min(avg_cap).min(ss * 1.03)));
    let list_net = calc_steam_net_proceeds(list_p).net_proceeds;
    (Some(inst_p), Some(inst_net), Some(list_p), Some(list_net))
}

pub fn compute_market_regime_series(
    candles_map: &HashMap<String, Vec<CandleRow>>,
) -> (HashMap<String, f64>, HashMap<String, f64>) {
    let mut daily_s: BTreeMap<String, HashMap<&str, f64>> = BTreeMap::new();
    let mut daily_u: BTreeMap<String, HashMap<&str, f64>> = BTreeMap::new();
    for (mhn, rows) in candles_map {
        for c in rows {
            if c.candle_date.is_empty() {
                continue;
            }
            if let Some(sp) = c.steam_price.filter(|&v| v > 0.0) {
                daily_s.entry(c.candle_date.clone()).or_default().insert(mhn.as_str(), sp);
            }
            let min_tp = [c.uuyp_price, c.buff_price, c.c5_price]
                .into_iter()
                .flatten()
                .filter(|&p| p > 0.0)
                .reduce(f64::min);
            if let Some(tp) = min_tp {
                daily_u.entry(c.candle_date.clone()).or_default().insert(mhn.as_str(), tp);
            }
        }
    }

    let active_s: Vec<String> = daily_s.iter().filter(|(_, m)| m.len() >= 80).map(|(d, _)| d.clone()).collect();
    let mut mkt_s_chg5 = HashMap::new();
    for (i, dt) in active_s.iter().enumerate() {
        if i < 5 {
            mkt_s_chg5.insert(dt.clone(), 0.0);
            continue;
        }
        let now_m = &daily_s[dt];
        let old_m = &daily_s[&active_s[i - 5]];
        let mut rets: Vec<f64> = now_m
            .iter()
            .filter_map(|(k, &v)| old_m.get(k).filter(|&&ov| ov > 0.0).map(|&ov| (v - ov) / ov))
            .collect();
        let val = if rets.len() >= 40 { median_in_place(&mut rets) } else { 0.0 };
        mkt_s_chg5.insert(dt.clone(), val);
    }

    let active_u: Vec<String> = daily_u.iter().filter(|(_, m)| m.len() >= 80).map(|(d, _)| d.clone()).collect();
    let mut mkt_u_chg7 = HashMap::new();
    for (i, dt) in active_u.iter().enumerate() {
        if i < 7 {
            mkt_u_chg7.insert(dt.clone(), 0.0);
            continue;
        }
        let now_m = &daily_u[dt];
        let old_m = &daily_u[&active_u[i - 7]];
        let mut rets: Vec<f64> = now_m
            .iter()
            .filter_map(|(k, &v)| old_m.get(k).filter(|&&ov| ov > 0.0).map(|&ov| (v - ov) / ov))
            .collect();
        let val = if rets.len() >= 40 { median_in_place(&mut rets) } else { 0.0 };
        mkt_u_chg7.insert(dt.clone(), val);
    }
    (mkt_s_chg5, mkt_u_chg7)
}

pub fn latest_market_regime(candles_map: &HashMap<String, Vec<CandleRow>>) -> (f64, f64) {
    let (ms_map, mu_map) = compute_market_regime_series(candles_map);
    let ms = ms_map.iter().max_by(|a, b| a.0.cmp(b.0)).map(|(_, &v)| v).unwrap_or(0.0);
    let mu = mu_map.iter().max_by(|a, b| a.0.cmp(b.0)).map(|(_, &v)| v).unwrap_or(0.0);
    (ms, mu)
}

fn calc_ratio_score(ratio_val: Option<f64>, ratio_buy: Option<f64>) -> f64 {
    let Some(r) = ratio_val else {
        return 0.0;
    };
    let sc = if r <= 0.68 {
        100.0
    } else if r <= 0.78 {
        100.0 - ((r - 0.68) / 0.10) * 28.0
    } else if r <= 0.85 {
        72.0 - ((r - 0.78) / 0.07) * 32.0
    } else if r <= 0.92 {
        40.0 - ((r - 0.85) / 0.07) * 30.0
    } else {
        10.0 - ((r - 0.92) / 0.08) * 10.0
    };
    let mut s = clamp(sc, 0.0, 100.0);
    if ratio_buy.map(|b| b <= 0.82).unwrap_or(false) {
        s = clamp(s + 6.0, 0.0, 100.0);
    }
    s
}

#[derive(Debug, Clone, Serialize)]
pub struct SubScores {
    pub ratio: f64,
    pub stability: f64,
    pub trend: f64,
    pub liquidity: f64,
}

#[derive(Debug, Clone, Serialize)]
pub struct ScoredItem {
    pub market_hash_name: String,
    pub name_cn: String,
    pub category: String,
    pub rarity: String,
    pub csqaq_good_id: Option<i64>,
    pub uuyp_id: Option<String>,
    pub buff_id: Option<String>,
    pub c5_id: Option<String>,
    pub image_url: Option<String>,
    pub source: String,
    pub updated_at: Option<String>,
    pub best_platform: Option<String>,
    pub best_platform_label: String,
    pub best_buy_price: Option<f64>,
    pub best_plat_sell_num: Option<i64>,
    pub uuyp_sell_price: Option<f64>,
    pub uuyp_buy_price: Option<f64>,
    pub uuyp_sell_num: Option<i64>,
    pub eco_sell_price: Option<f64>,
    pub eco_sell_num: Option<i64>,
    pub buff_sell_price: Option<f64>,
    pub buff_sell_num: Option<i64>,
    pub c5_sell_price: Option<f64>,
    pub c5_sell_num: Option<i64>,
    pub c5_stale: bool,
    pub steam_sell_price: Option<f64>,
    pub steam_buy_price: Option<f64>,
    pub steam_sell_num: Option<i64>,
    pub steam_avg_7d: Option<f64>,
    pub steam_median_price: Option<f64>,
    pub steam_live_volume_24h: Option<i64>,
    pub steam_turnover_24h: Option<i64>,
    pub steam_verified_at: Option<String>,
    pub steam_price_source: Option<String>,
    pub clearing_sell_price: Option<f64>,
    pub clearing_net_sell: Option<f64>,
    pub steam_net_sell: Option<f64>,
    pub steam_net_buy: Option<f64>,
    pub predicted_clearing_7d: Option<f64>,
    pub predicted_steam_sell_7d: Option<f64>,
    pub predicted_steam_net_7d: Option<f64>,
    pub predicted_ratio_7d: Option<f64>,
    pub upper_ratio_7d: Option<f64>,
    pub ratio_safe_7d: Option<f64>,
    pub ratio_exec: Option<f64>,
    pub ratio_sell: Option<f64>,
    pub ratio_clearing: Option<f64>,
    pub ratio_buy: Option<f64>,
    pub ratio_by_platform: HashMap<String, Option<f64>>,
    pub instant_sell_price: Option<f64>,
    pub instant_net_proceeds: Option<f64>,
    pub recommended_list_price: Option<f64>,
    pub recommended_list_net: Option<f64>,
    pub turnover_days_doi: Option<f64>,
    pub daily_sales_effective: i64,
    pub is_daily_sales_estimated: bool,
    pub is_container: bool,
    pub dahc_history_ready: bool,
    pub dahc_eligible: bool,
    pub ebq_history_ready: bool,
    pub ebq_passed_zero_loss: bool,
    pub steam_volume_24h: i64,
    pub tp_depth: i64,
    pub liquidity_score: f64,
    pub liquidity_tier: String,
    pub max_safe_qty: i64,
    pub cross_plat_gap_pct: f64,
    pub spread_pct: Option<f64>,
    pub cv_14d: f64,
    pub cv_30d: f64,
    pub max_dd10: f64,
    pub slope_pct_per_day: f64,
    pub r_squared: f64,
    pub ma_30d: Option<f64>,
    pub price_percentile_30d: f64,
    pub z_score_30d: f64,
    pub change_1d_pct: f64,
    pub change_7d_pct: f64,
    pub uuyp_change_7d_pct: Option<f64>,
    pub cross_market_div_7d: f64,
    pub has_history: bool,
    pub sub_scores: SubScores,
    pub quality_score: f64,
    pub total_score: f64,
    pub risk_tags: Vec<String>,
    pub positive_tags: Vec<String>,
    pub risk_level: String,
    pub summary: String,
    pub links: HashMap<String, String>,
}

fn push_unique(vec: &mut Vec<String>, tag: &str) {
    if !vec.iter().any(|x| x == tag) {
        vec.push(tag.to_string());
    }
}

pub fn score_item(
    snap: &ItemSnapshotRow,
    candles: &[CandleRow],
    strategy: &str,
    platform_filter: &str,
    include_links: bool,
) -> ScoredItem {
    score_item_with_regime(snap, candles, strategy, platform_filter, include_links, (0.0, 0.0))
}

pub fn score_item_with_regime(
    snap: &ItemSnapshotRow,
    candles: &[CandleRow],
    _strategy: &str,
    platform_filter: &str,
    include_links: bool,
    market_regime: (f64, f64),
) -> ScoredItem {
    let mhn = &snap.market_hash_name;
    let name_cn = if snap.name_cn.is_empty() { mhn.as_str() } else { snap.name_cn.as_str() };
    let source_str = snap.source.clone().unwrap_or_else(|| "demo".to_string());
    let is_demo = source_str == "demo";

    let c5_stale = (!is_demo) && is_c5_stale(snap);
    let uuyp_stale = (!is_demo) && is_platform_stale(snap.uuyp_updated_at.as_deref(), snap.snapshot_updated_at.as_deref(), 21_600);
    let buff_stale = (!is_demo) && is_platform_stale(snap.buff_updated_at.as_deref(), snap.snapshot_updated_at.as_deref(), 21_600);

    let mut plat_prices: [(&str, Option<f64>, Option<i64>, bool); 4] = [
        ("uuyp", snap.uuyp_sell_price.filter(|&v| v > 0.0), snap.uuyp_sell_num, uuyp_stale),
        ("eco", snap.eco_sell_price.filter(|&v| v > 0.0), snap.eco_sell_num, false),
        ("buff", snap.buff_sell_price.filter(|&v| v > 0.0), snap.buff_sell_num, buff_stale),
        ("c5", snap.c5_sell_price.filter(|&v| v > 0.0), snap.c5_sell_num, c5_stale),
    ];
    let has_fresh = plat_prices.iter().any(|(_, p, _, st)| p.is_some() && !*st);
    if platform_filter == "best" && has_fresh {
        for slot in &mut plat_prices {
            if slot.3 {
                slot.1 = None;
            }
        }
    }

    let valid_plats: Vec<(&str, f64, Option<i64>)> = plat_prices
        .iter()
        .filter_map(|(k, p, n, _)| p.map(|v| (*k, v, *n)))
        .collect();

    let (best_platform, best_buy_price, best_plat_sell_num): (Option<String>, Option<f64>, Option<i64>) =
        if matches!(platform_filter, "uuyp" | "eco" | "buff" | "c5") {
            match valid_plats.iter().find(|(k, _, _)| *k == platform_filter) {
                Some((k, v, n)) => (Some((*k).to_string()), Some(*v), *n),
                None => (None, None, None),
            }
        } else if !valid_plats.is_empty() {
            let deep10: Vec<_> = valid_plats.iter().filter(|(_, _, n)| n.map(|c| c >= 10).unwrap_or(true)).collect();
            let deep3: Vec<_> = valid_plats.iter().filter(|(_, _, n)| n.map(|c| c >= 3).unwrap_or(true)).collect();
            let pool: Vec<_> = if !deep10.is_empty() {
                deep10
            } else if !deep3.is_empty() {
                deep3
            } else {
                valid_plats.iter().collect()
            };
            let best = pool.into_iter().min_by(|a, b| a.1.total_cmp(&b.1)).unwrap();
            (Some(best.0.to_string()), Some(best.1), best.2)
        } else {
            (None, None, None)
        };

    let mut sorted_valid: Vec<f64> = valid_plats.iter().map(|(_, v, _)| *v).collect();
    sorted_valid.sort_by(|a, b| a.total_cmp(b));
    let mut cross_gap = 0.0;
    let mut cross_spread = 0.0;
    if sorted_valid.len() >= 2 && sorted_valid[1] > 0.0 {
        if let Some(bp) = best_buy_price {
            if (bp - sorted_valid[0]).abs() < 1e-6 {
                cross_gap = round2(((sorted_valid[1] - sorted_valid[0]) / sorted_valid[1]) * 100.0);
            }
        }
    }
    if sorted_valid.len() >= 3 && *sorted_valid.last().unwrap() > 0.0 {
        cross_spread = round2(((sorted_valid.last().unwrap() - sorted_valid[0]) / sorted_valid.last().unwrap()) * 100.0);
    }

    let steam_sell = snap.steam_sell_price.filter(|&v| v > 0.0);
    let raw_steam_buy = snap.steam_buy_price.filter(|&v| v > 0.0);
    let inverted_bid = matches!((raw_steam_buy, steam_sell), (Some(sb), Some(ss)) if sb > ss);
    let valid_bid = is_valid_fresh_bid(snap, steam_sell, raw_steam_buy);
    let steam_buy = if valid_bid { raw_steam_buy } else { None };

    let steam_avg_7d = snap.steam_avg_7d.filter(|&v| v > 0.0);
    let best_plat_avg_7d = match best_platform.as_deref() {
        Some("uuyp") => snap.uuyp_avg_7d.filter(|&v| v > 0.0),
        Some("buff") => snap.buff_avg_7d.filter(|&v| v > 0.0),
        Some("c5") => snap.c5_avg_7d.filter(|&v| v > 0.0),
        _ => None,
    };

    let steam_sell_num = snap.steam_sell_num;
    let steam_live_vol = snap.steam_live_volume_24h.filter(|&v| v > 0);
    let steam_turnover_24h = snap.steam_turnover_24h.filter(|&v| v > 0);
    let raw_steam_vol = snap.steam_volume_24h.unwrap_or(0);

    let uuyp_num = snap.uuyp_sell_num.unwrap_or(0);
    let buff_num = snap.buff_sell_num.unwrap_or(0);
    let c5_num_eff = if source_str == "csqaq"
        && snap.c5_updated_at.as_deref().unwrap_or("").is_empty()
        && platform_filter == "best"
    {
        0
    } else {
        snap.c5_sell_num.unwrap_or(0)
    };
    let tp_depth = uuyp_num + buff_num + c5_num_eff;
    let all_nums_missing = snap.uuyp_sell_num.is_none()
        && snap.buff_sell_num.is_none()
        && snap.c5_sell_num.is_none()
        && snap.steam_sell_num.is_none()
        && snap.steam_buy_num.is_none();

    let (is_souvenir, is_bad_wear, is_misc_junk, is_container) = is_toxic_structure(mhn, name_cn);
    let is_factory_new = mhn.contains("(Factory New)");

    // Chronological series
    let mut ordered: Vec<&CandleRow> = candles.iter().collect();
    ordered.sort_by(|a, b| a.candle_date.cmp(&b.candle_date));
    let mut steam_series = Vec::new();
    let mut steam_lows = Vec::new();
    let mut steam_highs = Vec::new();
    let mut cash_series = Vec::new();
    for c in &ordered {
        if let Some(sp) = c.steam_price.filter(|&v| v > 0.0) {
            steam_series.push(sp);
            steam_lows.push(c.steam_low.filter(|&v| v > 0.0).unwrap_or(sp));
            steam_highs.push(c.steam_high.filter(|&v| v > 0.0).unwrap_or(sp));
        }
        let min_tp = [c.uuyp_price, c.buff_price, c.c5_price]
            .into_iter()
            .flatten()
            .filter(|&p| p > 0.0)
            .reduce(f64::min);
        if let Some(tp) = min_tp {
            cash_series.push(tp);
        }
    }
    let has_ind_low = ordered.iter().rev().take(14).any(|c| c.steam_low.map(|v| v > 0.0).unwrap_or(false));
    let active_k_14 = ordered.iter().rev().take(14).filter(|c| c.steam_price.map(|v| v > 0.0).unwrap_or(false)).count();
    let recent_3_has_gap = ordered.len() >= 14
        && ordered.iter().rev().take(3).any(|c| c.steam_price.map(|v| v <= 0.0).unwrap_or(true));
    let has_steamdt_recent14 = ordered
        .iter()
        .rev()
        .take(14)
        .any(|c| c.source.as_deref().unwrap_or("").contains("steamdt"));
    if steam_series.is_empty() {
        if let Some(ss) = steam_sell {
            steam_series.push(ss);
            steam_lows.push(ss);
            steam_highs.push(ss);
        }
    }

    let has_history = steam_series.len() >= 5;
    let has_short_history = steam_series.len() >= 3;
    let dahc_history_ready = if is_demo {
        steam_series.len() >= 10
    } else {
        steam_series.len() >= 15 && (cash_series.len() >= 14 || all_nums_missing)
    };

    let spread_pct = match (valid_bid, steam_sell, steam_buy) {
        (true, Some(ss), Some(sb)) => Some(round2(((ss - sb) / ss) * 100.0)),
        _ => None,
    };

    // Layer 2: Real velocity & DOI
    let real_daily_sales = steam_live_vol.or(steam_turnover_24h);
    let is_daily_sales_estimated = real_daily_sales.is_none();
    let (effective_daily_sales, turnover_days_doi) = if all_nums_missing {
        (raw_steam_vol, None)
    } else if let Some(rs) = real_daily_sales {
        let doi = steam_sell_num
            .filter(|&sn| sn > 0)
            .map(|sn| round2(sn as f64 / rs.max(1) as f64));
        (rs, doi)
    } else {
        let sn = steam_sell_num.unwrap_or(0);
        let mut base = (sn as f64 * 0.30).min(tp_depth as f64 * 0.08).min(120.0);
        if tp_depth > 0 && sn > tp_depth * 4 {
            base *= 0.40;
        }
        if ordered.len() >= 10 && active_k_14 < 7 {
            base *= 0.50;
        }
        let eff = base.max(0.0).round() as i64;
        let doi = if sn > 0 {
            Some(if eff > 0 { round2(sn as f64 / eff as f64) } else { 999.0 })
        } else {
            None
        };
        (eff, doi)
    };

    // Volatility & trends
    let s30_start = steam_series.len().saturating_sub(30);
    let s14_start = steam_series.len().saturating_sub(14);
    let last_30 = &steam_series[s30_start..];
    let cv_30d = calc_cv(last_30);
    let cv_14d = calc_cv(&steam_series[s14_start..]);
    let (slope_pct, r_sq) = linear_regression_stats(last_30);

    let mean_30 = if !last_30.is_empty() {
        last_30.iter().sum::<f64>() / last_30.len() as f64
    } else {
        steam_sell.unwrap_or(0.0)
    };
    let ma_30d = if !last_30.is_empty() { Some(round2(mean_30)) } else { steam_sell };
    let mut l30_sorted = last_30.to_vec();
    l30_sorted.sort_by(|a, b| a.total_cmp(b));
    let med_30d = if !l30_sorted.is_empty() { Some(round2(quantile(&l30_sorted, 0.50))) } else { steam_sell };
    let latest_p = steam_sell.or_else(|| steam_series.last().copied()).unwrap_or(0.0);

    let mut price_pct_30 = 50.0;
    let mut z_score_30 = 0.0;
    if steam_series.len() >= 3 && latest_p > 0.0 {
        let pmin = *l30_sorted.first().unwrap_or(&latest_p);
        let pmax = *l30_sorted.last().unwrap_or(&latest_p);
        if pmax > pmin {
            price_pct_30 = round1(clamp(((latest_p - pmin) / (pmax - pmin)) * 100.0, 0.0, 100.0));
        }
        let var30 = last_30.iter().map(|x| (x - mean_30) * (x - mean_30)).sum::<f64>() / last_30.len() as f64;
        let sd30 = var30.max(0.0).sqrt();
        if sd30 > 1e-9 {
            z_score_30 = round2((latest_p - ma_30d.unwrap_or(latest_p)) / sd30);
        }
    }

    let change_1d = if steam_series.len() >= 2 && steam_series[steam_series.len() - 2] > 0.0 && latest_p > 0.0 {
        let prev = steam_series[steam_series.len() - 2];
        round2(((latest_p - prev) / prev) * 100.0)
    } else {
        snap.change_1d_hint.unwrap_or(0.0)
    };
    let change_7d = if steam_series.len() >= 5 && latest_p > 0.0 {
        let idx = if steam_series.len() >= 8 { steam_series.len() - 8 } else { 0 };
        if steam_series[idx] > 0.0 {
            round2(((latest_p - steam_series[idx]) / steam_series[idx]) * 100.0)
        } else { 0.0 }
    } else {
        snap.change_7d_hint.unwrap_or(0.0)
    };
    let change_14d = if steam_series.len() >= 10 && latest_p > 0.0 {
        let idx = if steam_series.len() >= 15 { steam_series.len() - 15 } else { 0 };
        if steam_series[idx] > 0.0 {
            round2(((latest_p - steam_series[idx]) / steam_series[idx]) * 100.0)
        } else { 0.0 }
    } else { 0.0 };
    let change_30d = if steam_series.len() >= 18 && latest_p > 0.0 {
        let idx = steam_series.len().saturating_sub(30);
        if steam_series[idx] > 0.0 {
            round2(((latest_p - steam_series[idx]) / steam_series[idx]) * 100.0)
        } else { 0.0 }
    } else {
        snap.change_30d_hint.unwrap_or(0.0)
    };

    let c14_start = cash_series.len().saturating_sub(14);
    let (cash_slope_14, _) = if cash_series.len() >= 6 { linear_regression_stats(&cash_series[c14_start..]) } else { (0.0, 0.0) };
    let cash_ma7 = if cash_series.len() >= 7 {
        Some(cash_series[cash_series.len() - 7..].iter().sum::<f64>() / 7.0)
    } else { None };
    let cash_ma14 = if cash_series.len() >= 14 {
        Some(cash_series[cash_series.len() - 14..].iter().sum::<f64>() / 14.0)
    } else { None };
    let cash_chg_7d = if cash_series.len() >= 5 {
        let idx = if cash_series.len() >= 8 { cash_series.len() - 8 } else { 0 };
        let r = cash_series[idx];
        if r > 0.0 { Some(round2(((cash_series.last().unwrap() - r) / r) * 100.0)) } else { None }
    } else { None };
    let cash_chg_14d = if cash_series.len() >= 8 {
        let idx = if cash_series.len() >= 15 { cash_series.len() - 15 } else { 0 };
        let r = cash_series[idx];
        if r > 0.0 { Some(round2(((cash_series.last().unwrap() - r) / r) * 100.0)) } else { None }
    } else { None };
    let cash_chg_30d = if cash_series.len() >= 18 {
        let idx = cash_series.len().saturating_sub(30);
        let r = cash_series[idx];
        if r > 0.0 { Some(round2(((cash_series.last().unwrap() - r) / r) * 100.0)) } else { None }
    } else { None };

    // Layer 4: Dual-Anchor pricing
    let raw_clearing = if steam_sell.map(|s| s > 0.0).unwrap_or(false) {
        compute_clearing_sell_price(
            steam_sell,
            if valid_bid { steam_buy } else { None },
            if all_nums_missing { None } else { Some(tp_depth) },
            steam_sell_num,
            snap.steam_median_price,
        )
    } else { None };

    let exec_sell_price = steam_sell.map(|ss| {
        let mut anchors = vec![ss];
        if let Some(a7) = steam_avg_7d { anchors.push(a7); }
        if steam_lows.len() >= 5 {
            let ls = steam_lows.len().saturating_sub(14);
            let mut l14 = steam_lows[ls..].to_vec();
            l14.sort_by(|a, b| a.total_cmp(b));
            let lm = quantile(&l14, 0.50);
            anchors.push(if has_ind_low { lm } else { lm * 0.99 });
        }
        let has_real_exec_proof = steam_avg_7d.map(|a| a > 0.0).unwrap_or(false) && has_ind_low;
        if let Some(rc) = raw_clearing {
            if !has_real_exec_proof && (valid_bid || !is_demo) {
                anchors.push(rc);
            }
        }
        let mut val = anchors.into_iter().reduce(f64::min).unwrap_or(ss);
        if let Some(sb) = steam_buy { val = val.max(sb); }
        round2(val)
    });

    let macro_drop = market_regime.0.min(market_regime.1);
    let macro_buf = if macro_drop < -0.015 { (-macro_drop * 0.65).clamp(0.0, 0.05) } else { 0.0 };
    let safe_buf = if is_demo { 0.008 + 0.35 * cv_14d } else { 0.018 + 0.55 * cv_14d + macro_buf };

    let safe_steam_sell_7d = exec_sell_price.map(|ep| {
        let mut cand = ep * (1.0 - safe_buf);
        if steam_lows.len() >= 8 && !is_demo {
            let ls = steam_lows.len().saturating_sub(14);
            let mut l14 = steam_lows[ls..].to_vec();
            l14.sort_by(|a, b| a.total_cmp(b));
            let q20 = quantile(&l14, 0.20);
            if q20 > 0.0 {
                cand = cand.min(q20);
            }
        }
        round2(cand.max(0.05))
    });

    let steam_net_sell = steam_sell.map(|p| calc_steam_net_proceeds(p).net_proceeds);
    let steam_net_buy = steam_buy.map(|p| calc_steam_net_proceeds(p).net_proceeds);
    let clearing_net_sell = exec_sell_price.map(|p| calc_steam_net_proceeds(p).net_proceeds);
    let predicted_steam_net_7d = safe_steam_sell_7d.map(|p| calc_steam_net_proceeds(p).net_proceeds);

    let ratio_sell = calc_knife_ratio(best_buy_price, steam_sell);
    let ratio_exec = calc_knife_ratio(best_buy_price, exec_sell_price);
    let ratio_safe_7d = calc_knife_ratio(best_buy_price, safe_steam_sell_7d);
    let ratio_buy = if valid_bid { calc_knife_ratio(best_buy_price, steam_buy) } else { None };

    let mut ratio_by_platform = HashMap::new();
    if include_links {
        let denom = safe_steam_sell_7d.or(exec_sell_price).or(steam_sell);
        for (k, p, _, _) in &plat_prices {
            ratio_by_platform.insert((*k).to_string(), calc_knife_ratio(*p, denom));
        }
    }

    let (inst_p, inst_net, list_p, list_net) = compute_listing_guidance(
        steam_sell,
        steam_buy,
        valid_bid,
        exec_sell_price,
        steam_avg_7d,
        &steam_highs,
    );

    // Risk & Positive tags
    let mut risk_tags = Vec::new();
    let mut positive_tags = Vec::new();
    if is_souvenir { push_unique(&mut risk_tags, "纪念品冷门风险"); }
    if is_bad_wear { push_unique(&mut risk_tags, "高磨损低流通"); }
    if is_misc_junk
        || (is_container
            && !is_demo
            && !all_nums_missing
            && (best_buy_price.map(|p| p > 80.0).unwrap_or(false)
                || steam_sell.map(|s| s > 120.0).unwrap_or(false)))
    {
        push_unique(&mut risk_tags, "冷门杂项慢周转");
    }
    if best_buy_price.map(|p| p < 8.0).unwrap_or(false) && !is_container && !is_demo && !all_nums_missing {
        push_unique(&mut risk_tags, "低价分币税损耗");
    }
    if is_factory_new && !is_demo && !all_nums_missing {
        let over_avg = matches!((steam_avg_7d, steam_sell), (Some(a), Some(s)) if s > a * 1.05);
        let wide_sp = spread_pct.map(|sp| sp > 10.0).unwrap_or(false);
        if over_avg || wide_sp || tp_depth < 180 {
            push_unique(&mut risk_tags, "崭新卡磨损溢价陷阱");
        }
    }
    if steam_sell.map(|s| s >= 1500.0).unwrap_or(false) {
        push_unique(&mut risk_tags, "高价饰品Steam成交慢");
    }
    if inverted_bid {
        push_unique(&mut risk_tags, "Steam倒挂异常价");
    }
    if spread_pct.map(|sp| sp > 22.0).unwrap_or(false) {
        push_unique(&mut risk_tags, "买卖价差大");
    }
    if !all_nums_missing && (cross_gap >= 12.0 || cross_spread >= 25.0) {
        push_unique(&mut risk_tags, "跨平台异常低价");
    }

    let continuity_gap = if !is_demo && ordered.len() >= 14 {
        if has_steamdt_recent14 {
            active_k_14 < 13 || recent_3_has_gap
        } else {
            active_k_14 < 8
                || ((tp_depth < 180 || steam_sell_num.unwrap_or(0) < 40) && active_k_14 < 12)
        }
    } else {
        false
    };
    let liquidity_tier = if real_daily_sales.map(|v| v < 10).unwrap_or(false) && !all_nums_missing {
        push_unique(&mut risk_tags, "Steam实测低成交");
        "D"
    } else if all_nums_missing {
        if raw_steam_vol >= 150 && spread_pct.map(|s| s <= 12.0).unwrap_or(true) {
            "A"
        } else if raw_steam_vol >= 40 && spread_pct.map(|s| s <= 16.0).unwrap_or(true) {
            "B"
        } else if raw_steam_vol >= 25 {
            "C"
        } else {
            push_unique(&mut risk_tags, "低流动性");
            "D"
        }
    } else if is_souvenir
        || is_bad_wear
        || is_misc_junk
        || tp_depth < 60
        || steam_sell_num.map(|n| n < 15).unwrap_or(false)
        || best_plat_sell_num.map(|n| n < 4).unwrap_or(false)
        || (real_daily_sales.is_some() && turnover_days_doi.map(|d| d > 18.0).unwrap_or(false))
        || spread_pct.map(|s| s > 22.0).unwrap_or(false)
        || continuity_gap
    {
        push_unique(&mut risk_tags, "低流动性");
        "D"
    } else if tp_depth >= 350
        && best_plat_sell_num.map(|n| n >= 15).unwrap_or(true)
        && steam_sell_num.map(|n| n >= 40).unwrap_or(true)
        && turnover_days_doi.map(|d| d <= 6.0).unwrap_or(true)
        && spread_pct.map(|s| s <= 8.5).unwrap_or(true)
        && steam_sell.unwrap_or(0.0) < 800.0
    {
        "S"
    } else if tp_depth >= 140
        && best_plat_sell_num.map(|n| n >= 10).unwrap_or(true)
        && steam_sell_num.map(|n| n >= 25).unwrap_or(true)
        && turnover_days_doi.map(|d| d <= 12.0).unwrap_or(true)
        && spread_pct.map(|s| s <= 12.0).unwrap_or(true)
        && steam_sell.unwrap_or(0.0) < 1000.0
    {
        "A"
    } else if tp_depth >= 80
        && best_plat_sell_num.map(|n| n >= 6).unwrap_or(true)
        && steam_sell_num.map(|n| n >= 15).unwrap_or(true)
        && turnover_days_doi.map(|d| d <= 16.0).unwrap_or(true)
        && spread_pct.map(|s| s <= 16.0).unwrap_or(true)
    {
        "B"
    } else {
        "C"
    };

    let cash_dn = cash_chg_7d.map(|v| v <= -3.2).unwrap_or(false)
        || cash_chg_14d.map(|v| v <= -4.8).unwrap_or(false)
        || cash_chg_30d.map(|v| v <= -8.0).unwrap_or(false)
        || (cash_series.len() >= 8 && cash_slope_14 <= -0.32)
        || matches!((cash_ma7, cash_ma14, best_buy_price), (Some(m7), Some(m14), Some(bp)) if bp < m7 * 0.99 && m7 < m14 * 0.99);
    let broke_14d_low = if steam_series.len() >= 10 {
        let prev_start = steam_series.len().saturating_sub(14);
        let prev_min = steam_series[prev_start..steam_series.len() - 1]
            .iter()
            .copied()
            .reduce(f64::min)
            .unwrap_or(0.0);
        steam_sell.map(|s| s < prev_min * 0.985).unwrap_or(false)
    } else { false };
    let steam_dn = (has_history && (change_7d <= -3.5 || change_14d <= -5.0 || change_30d <= -8.5))
        || (has_history && ((slope_pct <= -0.30 && r_sq >= 0.20) || slope_pct <= -0.45))
        || broke_14d_low;
    let hint_dn = snap.change_7d_hint.map(|v| v <= -4.5).unwrap_or(false)
        || snap.change_30d_hint.map(|v| v <= -7.5).unwrap_or(false)
        || snap.change_1d_hint.map(|v| v <= -6.0).unwrap_or(false);
    if cash_dn || steam_dn || (!has_history && hint_dn) {
        push_unique(&mut risk_tags, "持续阴跌");
    }

    if matches!((best_plat_avg_7d, best_buy_price), (Some(a7), Some(bp)) if bp < a7 * 0.95)
        || cash_chg_7d.map(|v| v <= -8.0).unwrap_or(false)
    {
        push_unique(&mut risk_tags, "第三方急跌滞后风险");
    }

    if (steam_series.len() >= 2 && change_1d.abs() >= 8.0)
        || (has_short_history && change_1d >= 6.0 && price_pct_30 >= 85.0)
    {
        push_unique(&mut risk_tags, "单日异动风险");
    }

    let cv_lim = if is_container && !is_demo { 0.048 } else { 0.068 };
    let saw_tooth_14d = if !is_demo && steam_series.len() >= 10 {
        let s14 = &steam_series[s14_start..];
        let min14 = s14.iter().copied().reduce(f64::min).unwrap_or(0.0);
        let max14 = s14.iter().copied().reduce(f64::max).unwrap_or(0.0);
        let max_1d_jump = s14
            .windows(2)
            .filter(|w| w[0] > 0.0)
            .map(|w| ((w[1] - w[0]).abs()) / w[0])
            .reduce(f64::max)
            .unwrap_or(0.0);
        min14 > 0.0 && (max14 - min14) / min14 > 0.15 && (max_1d_jump >= 0.11 || cv_14d > 0.055)
    } else {
        false
    };
    if (has_short_history && (cv_14d > cv_lim || (cv_30d > 0.085 && cv_14d > 0.05))) || saw_tooth_14d {
        push_unique(&mut risk_tags, "高波动风险");
    } else if has_history && cv_14d <= 0.03 && cv_30d <= 0.035 {
        push_unique(&mut positive_tags, "低波稳健");
    }

    if has_history && ((price_pct_30 >= 92.0 && z_score_30 >= 1.65 && change_7d >= 6.0) || z_score_30 >= 2.2) {
        push_unique(&mut risk_tags, "高位偏贵");
    } else if has_history && price_pct_30 <= 38.0 && !risk_tags.iter().any(|t| t == "持续阴跌") {
        push_unique(&mut positive_tags, "低位企稳");
    }

    let is_short_overpriced = if let Some(a7) = steam_avg_7d {
        steam_sell.map(|ss| ss > a7 * 1.06).unwrap_or(false)
    } else {
        steam_series.len() >= 14
            && matches!((med_30d, steam_sell), (Some(m30), Some(ss)) if ss > m30 * 1.07)
            && price_pct_30 >= 85.0
            && change_7d >= 5.0
    };
    if is_short_overpriced {
        push_unique(&mut risk_tags, "Steam短期虚高");
    }
    if cash_chg_7d.map(|v| v >= 15.0).unwrap_or(false) || (has_history && change_7d >= 12.0) {
        push_unique(&mut risk_tags, "短线暴涨防回落");
    }
    if c5_stale && platform_filter == "c5" {
        push_unique(&mut risk_tags, "C5报价偏旧");
    }

    if matches!(liquidity_tier, "S" | "A") {
        push_unique(&mut positive_tags, "高流通硬通货");
    }
    if ratio_buy.map(|b| b <= 0.82).unwrap_or(false) && !risk_tags.iter().any(|t| t == "持续阴跌") {
        push_unique(&mut positive_tags, "求购秒出友好");
    }
    if !is_daily_sales_estimated {
        if let Some(rs) = real_daily_sales.filter(|&v| v >= 30) {
            push_unique(&mut positive_tags, &format!("实测日销{rs}件"));
        }
    }

    let risk_level = if risk_tags.iter().any(|t| is_high_risk_tag(t)) || liquidity_tier == "D" {
        "high"
    } else if risk_tags.len() == 1 {
        "medium"
    } else {
        "low"
    };

    let ratio_score = calc_ratio_score(ratio_safe_7d.or(ratio_exec).or(ratio_sell), ratio_buy);
    let liq_score = if all_nums_missing {
        clamp(((raw_steam_vol.max(1) as f64 + 1.0).log10() / 500.0_f64.log10()) * 100.0, 0.0, 100.0)
    } else {
        let depth_sc = clamp(((tp_depth.max(1) as f64 + 1.0).log10() / 600.0_f64.log10()) * 100.0, 0.0, 100.0);
        let doi_sc = if turnover_days_doi.is_none() && matches!(liquidity_tier, "S" | "A") {
            100.0
        } else if let Some(d) = turnover_days_doi {
            clamp((20.0 - d) / 18.0 * 100.0, 0.0, 100.0)
        } else {
            55.0
        };
        let sp_sc = match spread_pct {
            None => 68.0,
            Some(sp) if sp <= 22.0 => clamp(100.0 - (sp - 4.0).max(0.0) * 5.0, 0.0, 100.0),
            Some(_) => 0.0,
        };
        clamp(0.42 * depth_sc + 0.34 * doi_sc + 0.24 * sp_sc, 0.0, 100.0)
    };
    let stab_score = if has_history {
        clamp((0.095 - cv_14d.max(cv_30d * 0.85)) / 0.08 * 100.0, 0.0, 100.0)
    } else { 60.0 };
    let mut trend_score = 72.0;
    let has_down_tag = risk_tags.iter().any(|t| t == "持续阴跌");
    if has_history {
        if (-0.20..=0.25).contains(&slope_pct) && !has_down_tag {
            trend_score += 18.0;
        } else if has_down_tag {
            trend_score -= 42.0;
        } else if slope_pct > 0.35 {
            trend_score -= ((slope_pct - 0.35) * 28.0).min(28.0);
        }
        if price_pct_30 <= 45.0 && !has_down_tag {
            trend_score += 8.0;
        }
    }
    trend_score = clamp(trend_score, 0.0, 100.0);

    let dahc_eligible = risk_level != "high"
        && !is_souvenir
        && !is_bad_wear
        && !is_misc_junk
        && dahc_history_ready
        && matches!(liquidity_tier, "S" | "A" | "B")
        && ratio_safe_7d.is_some();

    let mut total_score = round1(0.45 * ratio_score + 0.25 * liq_score + 0.18 * stab_score + 0.12 * trend_score);
    if !dahc_eligible && !is_demo && !all_nums_missing {
        total_score = total_score.min(64.9);
    }

    let max_safe_qty = best_plat_sell_num.map(|n| (n / 5).clamp(1, 30)).unwrap_or(30);
    let div_7d = cash_chg_7d.map(|c7| round2(change_7d - c7)).unwrap_or(0.0);
    let dd10 = if steam_series.len() >= 2 {
        round4(max_drawdown_pct(&steam_series[steam_series.len().saturating_sub(10)..]))
    } else { 0.0 };

    let mut reasons = Vec::new();
    if let (Some(bp_name), Some(dr)) = (best_platform.as_deref(), ratio_safe_7d.or(ratio_exec).or(ratio_sell)) {
        reasons.push(format!("{}买入 7 日稳健约 {:.2} 折（{}级硬通货）", platform_label(bp_name), dr * 10.0, liquidity_tier));
    }
    if let Some(d) = turnover_days_doi.filter(|&x| x < 999.0) {
        let lbl = if is_daily_sales_estimated { "估算" } else { "实测" };
        reasons.push(format!("库存周转约 {d:.1} 天（{lbl}日销 {effective_daily_sales} 件）"));
    }
    if let Some(a7) = steam_avg_7d {
        reasons.push(format!("Steam 7日成交均价 ¥{a7:.2}"));
    }
    if !risk_tags.is_empty() {
        reasons.push(format!("已标记风险: {}", risk_tags.join("、")));
    }
    let summary = if reasons.is_empty() { "数据待补全".to_string() } else { reasons.join("；") };

    let links = if include_links {
        build_platform_links(mhn, name_cn, snap.uuyp_id.as_deref(), snap.buff_id.as_deref(), snap.c5_id.as_deref())
    } else {
        HashMap::new()
    };

    ScoredItem {
        market_hash_name: mhn.clone(),
        name_cn: name_cn.to_string(),
        category: snap.category.clone(),
        rarity: snap.rarity.clone(),
        csqaq_good_id: snap.csqaq_good_id,
        uuyp_id: snap.uuyp_id.clone(),
        buff_id: snap.buff_id.clone(),
        c5_id: snap.c5_id.clone(),
        image_url: snap.image_url.clone(),
        source: source_str,
        updated_at: snap.snapshot_updated_at.clone(),
        best_platform_label: best_platform.as_deref().map(platform_label).unwrap_or("--").to_string(),
        best_platform,
        best_buy_price: best_buy_price.map(round2),
        best_plat_sell_num,
        uuyp_sell_price: plat_prices[0].1,
        uuyp_buy_price: snap.uuyp_buy_price,
        uuyp_sell_num: snap.uuyp_sell_num,
        eco_sell_price: plat_prices[1].1,
        eco_sell_num: snap.eco_sell_num,
        buff_sell_price: plat_prices[2].1,
        buff_sell_num: snap.buff_sell_num,
        c5_sell_price: plat_prices[3].1,
        c5_sell_num: snap.c5_sell_num,
        c5_stale,
        steam_sell_price: steam_sell,
        steam_buy_price: steam_buy,
        steam_sell_num,
        steam_avg_7d,
        steam_median_price: snap.steam_median_price,
        steam_live_volume_24h: steam_live_vol,
        steam_turnover_24h,
        steam_verified_at: snap.steam_verified_at.clone(),
        steam_price_source: snap.steam_price_source.clone(),
        clearing_sell_price: exec_sell_price,
        clearing_net_sell,
        steam_net_sell,
        steam_net_buy,
        predicted_clearing_7d: safe_steam_sell_7d,
        predicted_steam_sell_7d: safe_steam_sell_7d,
        predicted_steam_net_7d,
        predicted_ratio_7d: ratio_safe_7d,
        upper_ratio_7d: ratio_safe_7d,
        ratio_safe_7d,
        ratio_exec,
        ratio_sell,
        ratio_clearing: ratio_exec,
        ratio_buy,
        ratio_by_platform,
        instant_sell_price: inst_p,
        instant_net_proceeds: inst_net,
        recommended_list_price: list_p,
        recommended_list_net: list_net,
        turnover_days_doi,
        daily_sales_effective: effective_daily_sales,
        is_daily_sales_estimated,
        is_container,
        dahc_history_ready,
        dahc_eligible,
        ebq_history_ready: dahc_history_ready,
        ebq_passed_zero_loss: dahc_eligible,
        steam_volume_24h: effective_daily_sales,
        tp_depth,
        liquidity_score: round1(liq_score),
        liquidity_tier: liquidity_tier.to_string(),
        max_safe_qty,
        cross_plat_gap_pct: cross_gap,
        spread_pct,
        cv_14d,
        cv_30d,
        max_dd10: dd10,
        slope_pct_per_day: slope_pct,
        r_squared: r_sq,
        ma_30d,
        price_percentile_30d: price_pct_30,
        z_score_30d: z_score_30,
        change_1d_pct: change_1d,
        change_7d_pct: change_7d,
        uuyp_change_7d_pct: cash_chg_7d,
        cross_market_div_7d: div_7d,
        has_history,
        sub_scores: SubScores {
            ratio: round1(ratio_score),
            stability: round1(stab_score),
            trend: round1(trend_score),
            liquidity: round1(liq_score),
        },
        quality_score: round1(0.45 * liq_score + 0.32 * stab_score + 0.23 * trend_score),
        total_score,
        risk_tags,
        positive_tags,
        risk_level: risk_level.to_string(),
        summary,
        links,
    }
}

pub fn plain_advice_text(it: &ScoredItem) -> (String, String, String) {
    let r_safe = it.ratio_safe_7d.or(it.ratio_clearing).or(it.ratio_sell);
    let r_exec = it.ratio_exec.or(r_safe);
    let zhe_safe = r_safe.map(|r| round2(r * 10.0)).unwrap_or(0.0);
    if it.risk_level == "high" {
        let reasons = if it.risk_tags.is_empty() {
            "不满足硬通货风控".to_string()
        } else {
            it.risk_tags.join("、")
        };
        return (
            "高风险拦截".to_string(),
            "risk".to_string(),
            format!("已拦截：存在「{reasons}」，容易出现卖不出去或解禁后跌折，建议避开。"),
        );
    }

    let (verdict, level) = if it.ratio_buy.map(|b| b <= 0.82).unwrap_or(false) && matches!(it.liquidity_tier.as_str(), "S" | "A") {
        ("求购秒出优选", "best")
    } else if r_safe.map(|r| r <= 0.78).unwrap_or(false) && matches!(it.liquidity_tier.as_str(), "S" | "A") {
        ("硬通货极品", "best")
    } else if r_safe.map(|r| r <= 0.82).unwrap_or(false) && matches!(it.liquidity_tier.as_str(), "S" | "A") {
        ("硬通货稳选", "best")
    } else if r_safe.map(|r| r <= 0.88).unwrap_or(false) {
        ("稳健备选", "good")
    } else {
        ("折数偏高", "warn")
    };

    let mut parts = vec![format!(
        "去「{}」¥{:.2} 买（{}级硬通货），7日稳健折 {:.2}折（预计税后 ¥{:.2}）",
        it.best_platform_label,
        it.best_buy_price.unwrap_or(0.0),
        it.liquidity_tier,
        zhe_safe,
        it.predicted_steam_net_7d.or(it.clearing_net_sell).or(it.steam_net_sell).unwrap_or(0.0),
    )];
    if let Some(re) = r_exec {
        parts.push(format!("均价折 {:.2}折", re * 10.0));
    }
    if let Some(a7) = it.steam_avg_7d {
        parts.push(format!("Steam 7日均价 ¥{a7:.2}"));
    }
    if let Some(d) = it.turnover_days_doi.filter(|&x| x < 999.0) {
        let lbl = if it.is_daily_sales_estimated { "估算" } else { "实测" };
        parts.push(format!("周转约 {d:.1}天({lbl})"));
    }
    if let Some(rb) = it.ratio_buy {
        parts.push(format!("解禁秒出 {:.2}折", rb * 10.0));
    }
    if let Some(lp) = it.recommended_list_price {
        parts.push(format!("24h建议挂 ¥{lp:.2}"));
    }
    (verdict.to_string(), level.to_string(), format!("{}。", parts.join("，")))
}

pub fn passes_dahc_gates(it: &ScoredItem, goal: &str, max_ratio: f64, eff_min_price: f64, eff_max_price: f64) -> bool {
    let Some(p) = it.best_buy_price else { return false };
    if p < eff_min_price.max(0.01) { return false; }
    let is_demo = it.source == "demo";
    if !is_demo && p > eff_max_price { return false; }
    if it.risk_level == "high" { return false; }
    if it.predicted_steam_net_7d.or(it.clearing_net_sell).or(it.steam_net_sell).is_none() { return false; }
    let (souv, bad_w, junk, _) = is_toxic_structure(&it.market_hash_name, &it.name_cn);
    if souv || bad_w || junk { return false; }

    if goal == "instant" {
        let Some(rb) = it.ratio_buy else { return false };
        if !(0.40..=max_ratio).contains(&rb) { return false; }
        if !is_demo && it.tp_depth < 100 { return false; }
        return true;
    }

    let Some(rs) = it.ratio_safe_7d.or(it.ratio_clearing).or(it.ratio_sell) else { return false };
    if !(0.40..=max_ratio).contains(&rs) { return false; }
    if is_demo {
        return matches!(it.liquidity_tier.as_str(), "S" | "A" | "B");
    }
    if !it.dahc_history_ready {
        return false;
    }
    match goal {
        "fast" => it.liquidity_tier == "S" || (it.liquidity_tier == "A" && it.turnover_days_doi.map(|d| d <= 6.0).unwrap_or(true)),
        "cheap" => matches!(it.liquidity_tier.as_str(), "S" | "A" | "B"),
        _ => matches!(it.liquidity_tier.as_str(), "S" | "A"),
    }
}

pub fn passes_v3_gates(it: &ScoredItem, goal: &str, max_ratio: f64, eff_min_price: f64) -> bool {
    passes_dahc_gates(it, goal, max_ratio, eff_min_price, 600.0)
}

#[derive(Debug, Clone, Serialize)]
pub struct DecoratedPick {
    #[serde(flatten)]
    pub item: ScoredItem,
    pub verdict: String,
    pub verdict_level: String,
    pub plain_advice: String,
    pub discount_zhe: f64,
    pub can_afford: bool,
    pub recommended_qty: i64,
    pub plan_cost: f64,
    pub plan_steam_net: f64,
    pub plan_steam_quick_net: f64,
    pub plan_savings: f64,
}

fn decorate_pick(it: &ScoredItem, budget: f64) -> DecoratedPick {
    let buy_p = it.best_buy_price.unwrap_or(0.0);
    let net_p = it.predicted_steam_net_7d.or(it.clearing_net_sell).or(it.steam_net_sell).unwrap_or(0.0);
    let quick_net = it.instant_net_proceeds.or(it.steam_net_buy).unwrap_or(net_p * 0.94);
    let raw_qty = if buy_p > 0.0 && buy_p <= budget { (budget / buy_p).floor().max(1.0) as i64 } else { 1 };
    let qty = raw_qty.min(it.max_safe_qty.max(1));
    let plan_cost = round2(buy_p * qty as f64);
    let plan_net = round2(net_p * qty as f64);
    let plan_quick = round2(quick_net * qty as f64);
    let savings = round2((plan_net - plan_cost).max(0.0));
    let (verdict, vlevel, advice) = plain_advice_text(it);
    let disp_r = it.ratio_safe_7d.or(it.ratio_clearing).or(it.ratio_sell).unwrap_or(0.0);
    DecoratedPick {
        item: it.clone(),
        verdict,
        verdict_level: vlevel,
        plain_advice: advice,
        discount_zhe: round2(disp_r * 10.0),
        can_afford: buy_p <= budget,
        recommended_qty: qty,
        plan_cost,
        plan_steam_net: plan_net,
        plan_steam_quick_net: plan_quick,
        plan_savings: savings,
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct DiscountTierCount {
    pub max_ratio: f64,
    pub label: String,
    pub count: usize,
}

#[derive(Debug, Clone, Serialize)]
pub struct MarketThermometer {
    pub regime: String,
    pub label: String,
    pub broad_index: Option<f64>,
    pub chg_1d_pct: Option<f64>,
    pub chg_7d_pct: Option<f64>,
    pub csqaq_index: Option<f64>,
    pub breadth_7d_pct: Option<f64>,
    pub greedy_score: Option<f64>,
    pub greedy_label: String,
    pub best_safe_ratio: Option<f64>,
    pub best_safe_zhe: Option<f64>,
    pub best_instant_ratio: Option<f64>,
    pub best_instant_zhe: Option<f64>,
    pub safe_total_count: usize,
}

#[derive(Debug, Clone, Serialize)]
pub struct AllocationItem {
    pub market_hash_name: String,
    pub name_cn: String,
    pub platform: String,
    pub platform_label: String,
    pub liquidity_tier: String,
    pub turnover_days_doi: Option<f64>,
    pub unit_price: f64,
    pub qty: i64,
    pub cost: f64,
    pub est_steam_net: f64,
    pub ratio_sell: Option<f64>,
    pub ratio_safe_7d: Option<f64>,
    pub ratio_clearing: Option<f64>,
    pub link: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct BudgetPlan {
    pub allocations: Vec<AllocationItem>,
    pub total_cost: f64,
    pub remaining_budget: f64,
    pub est_steam_net: f64,
    pub est_savings: f64,
    pub effective_ratio: Option<f64>,
    pub effective_zhe: Option<f64>,
}

#[derive(Debug, Clone, Serialize)]
pub struct SmartPicksResult {
    pub budget: f64,
    pub goal: String,
    pub max_ratio: f64,
    pub include_cheap_cases: bool,
    pub algorithm_version: String,
    pub market_thermometer: MarketThermometer,
    pub discount_tier_counts: Vec<DiscountTierCount>,
    pub picks: Vec<DecoratedPick>,
    pub near_miss_picks: Vec<DecoratedPick>,
    pub budget_plan: BudgetPlan,
}

pub fn build_market_thermometer(
    scored_items: &[ScoredItem],
    macro_json: &str,
    eff_min_price: f64,
    eff_max_price: f64,
) -> MarketThermometer {
    let macro_v: Value = serde_json::from_str(macro_json).unwrap_or(Value::Null);
    let chg_1d = macro_v.get("chg_1d_pct").and_then(|x| x.as_f64());
    let chg_7d = macro_v.get("chg_7d_pct").and_then(|x| x.as_f64());
    let (regime, label) = if chg_7d.map(|v| v <= -5.0).unwrap_or(false) {
        ("bear", "系统性普跌预警（建议观望或仅选求购秒出）")
    } else if chg_7d.map(|v| v >= 5.0).unwrap_or(false) {
        ("choppy", "现金盘走强/特卖期（Steam滞后，安全折数上移）")
    } else if chg_1d.map(|v| v <= -2.5).unwrap_or(false) {
        ("choppy", "短线波动偏大（收紧防跌安全垫）")
    } else {
        ("normal", "大盘平稳期（硬通货常规操作）")
    };

    let best_safe = scored_items
        .iter()
        .filter(|it| passes_dahc_gates(it, "safe", 0.95, eff_min_price, eff_max_price))
        .filter_map(|it| it.ratio_safe_7d)
        .reduce(f64::min)
        .map(round4);
    let best_instant = scored_items
        .iter()
        .filter(|it| passes_dahc_gates(it, "instant", 0.95, eff_min_price, eff_max_price))
        .filter_map(|it| it.ratio_buy)
        .reduce(f64::min)
        .map(round4);
    let safe_total_88 = scored_items
        .iter()
        .filter(|it| passes_dahc_gates(it, "safe", 0.88, eff_min_price, eff_max_price))
        .count();

    MarketThermometer {
        regime: regime.to_string(),
        label: label.to_string(),
        broad_index: macro_v.get("broad_index").and_then(|x| x.as_f64()),
        chg_1d_pct: chg_1d,
        chg_7d_pct: chg_7d,
        csqaq_index: macro_v.get("csqaq_index").and_then(|x| x.as_f64()),
        breadth_7d_pct: macro_v.get("breadth_7d_pct").and_then(|x| x.as_f64()),
        greedy_score: macro_v.get("greedy_score").and_then(|x| x.as_f64()),
        greedy_label: macro_v.get("greedy_label").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        best_safe_ratio: best_safe,
        best_safe_zhe: best_safe.map(|v| round2(v * 10.0)),
        best_instant_ratio: best_instant,
        best_instant_zhe: best_instant.map(|v| round2(v * 10.0)),
        safe_total_count: safe_total_88,
    }
}

pub fn build_smart_picks(
    scored_items: &[ScoredItem],
    budget: f64,
    goal: &str,
    limit: usize,
    max_ratio: f64,
    min_unit_price: f64,
    include_cheap_cases: bool,
) -> SmartPicksResult {
    let macro_json = crate::db::get_setting("macro_market_json", "");
    build_smart_picks_with_macro(
        scored_items,
        budget,
        goal,
        limit,
        max_ratio,
        min_unit_price,
        include_cheap_cases,
        &macro_json,
    )
}

#[allow(clippy::too_many_arguments)]
pub fn build_smart_picks_with_macro(
    scored_items: &[ScoredItem],
    budget: f64,
    goal: &str,
    limit: usize,
    max_ratio: f64,
    min_unit_price: f64,
    include_cheap_cases: bool,
    macro_json: &str,
) -> SmartPicksResult {
    let budget = budget.max(1.0);
    let eff_min = if include_cheap_cases { min_unit_price.min(5.0) } else { min_unit_price };
    let eff_max = if budget >= 2000.0 { 900.0 } else { 600.0 };

    let mut viable: Vec<&ScoredItem> = scored_items
        .iter()
        .filter(|it| passes_dahc_gates(it, goal, max_ratio, eff_min, eff_max))
        .collect();

    let discount_tier_counts = DISCOUNT_TIER_PRESETS
        .iter()
        .map(|&(pr, lbl)| DiscountTierCount {
            max_ratio: pr,
            label: lbl.to_string(),
            count: scored_items
                .iter()
                .filter(|it| passes_dahc_gates(it, goal, pr, eff_min, eff_max))
                .count(),
        })
        .collect();

    viable.sort_by(|a, b| {
        let aff_a = if a.best_buy_price.unwrap_or(1e9) <= budget { 0 } else { 1 };
        let aff_b = if b.best_buy_price.unwrap_or(1e9) <= budget { 0 } else { 1 };
        let rk_a = if a.risk_level == "low" { 0 } else { 1 };
        let rk_b = if b.risk_level == "low" { 0 } else { 1 };
        let key_a = match goal {
            "instant" => a.ratio_buy.unwrap_or(9.0),
            "cheap" => a.ratio_safe_7d.or(a.ratio_clearing).or(a.ratio_sell).unwrap_or(9.0),
            "fast" => {
                let d = a.turnover_days_doi.unwrap_or(8.0);
                let tb = tier_rank(&a.liquidity_tier) as f64 * 3.0;
                d * 0.015 + a.ratio_safe_7d.or(a.ratio_sell).unwrap_or(9.0) - tb * 0.005
            }
            _ => {
                let tb = tier_rank(&a.liquidity_tier) as f64 * 3.0;
                let rs = a.ratio_safe_7d.or(a.ratio_sell).unwrap_or(9.0);
                -(a.total_score + tb * 0.6) + (rs - 0.75) * 90.0
            }
        };
        let key_b = match goal {
            "instant" => b.ratio_buy.unwrap_or(9.0),
            "cheap" => b.ratio_safe_7d.or(b.ratio_clearing).or(b.ratio_sell).unwrap_or(9.0),
            "fast" => {
                let d = b.turnover_days_doi.unwrap_or(8.0);
                let tb = tier_rank(&b.liquidity_tier) as f64 * 3.0;
                d * 0.015 + b.ratio_safe_7d.or(b.ratio_sell).unwrap_or(9.0) - tb * 0.005
            }
            _ => {
                let tb = tier_rank(&b.liquidity_tier) as f64 * 3.0;
                let rs = b.ratio_safe_7d.or(b.ratio_sell).unwrap_or(9.0);
                -(b.total_score + tb * 0.6) + (rs - 0.75) * 90.0
            }
        };
        aff_a.cmp(&aff_b).then(rk_a.cmp(&rk_b)).then(key_a.total_cmp(&key_b))
    });

    let picks: Vec<DecoratedPick> = viable.iter().take(limit).map(|it| decorate_pick(it, budget)).collect();

    let upper_nm = (max_ratio + 0.08).min(0.92);
    let nm_goal = if matches!(goal, "instant" | "fast" | "cheap") { goal } else { "safe" };
    let mut near_miss_raw: Vec<&ScoredItem> = scored_items
        .iter()
        .filter(|it| passes_dahc_gates(it, nm_goal, upper_nm, eff_min, eff_max) && !passes_dahc_gates(it, nm_goal, max_ratio, eff_min, eff_max))
        .collect();
    near_miss_raw.sort_by(|a, b| {
        let ra = if goal == "instant" { a.ratio_buy } else { a.ratio_safe_7d }.unwrap_or(9.0);
        let rb = if goal == "instant" { b.ratio_buy } else { b.ratio_safe_7d }.unwrap_or(9.0);
        ra.total_cmp(&rb)
    });
    let near_miss_picks: Vec<DecoratedPick> = near_miss_raw.iter().take(3).map(|it| decorate_pick(it, budget)).collect();

    let safe_pool: Vec<&ScoredItem> = viable.iter().copied().filter(|it| it.best_buy_price.unwrap_or(1e9) <= budget).collect();
    let mut allocations = Vec::new();
    let mut remaining = round2(budget);
    let max_per_item = if budget >= 150.0 && safe_pool.len() >= 2 { budget * 0.55 } else { budget };
    let min_rem = eff_min.max(5.0);

    for cand in safe_pool {
        if allocations.len() >= 4 || remaining < min_rem {
            break;
        }
        let Some(unit_p) = cand.best_buy_price else { continue };
        let Some(unit_net) = cand.predicted_steam_net_7d.or(cand.clearing_net_sell).or(cand.steam_net_sell) else { continue };
        if unit_p > remaining {
            continue;
        }
        let cap_b = if allocations.len() < 3 { remaining.min(max_per_item) } else { remaining };
        let mut raw_qty = (cap_b / unit_p).floor() as i64;
        if raw_qty <= 0 && unit_p <= remaining {
            raw_qty = 1;
        }
        let qty = raw_qty.min(cand.max_safe_qty.max(1));
        if qty <= 0 {
            continue;
        }
        let cost = round2(unit_p * qty as f64);
        let net = round2(unit_net * qty as f64);
        remaining = round2(remaining - cost);
        let bp = cand.best_platform.clone().unwrap_or_else(|| "uuyp".to_string());
        allocations.push(AllocationItem {
            market_hash_name: cand.market_hash_name.clone(),
            name_cn: cand.name_cn.clone(),
            link: cand.links.get(&bp).cloned(),
            platform: bp,
            platform_label: cand.best_platform_label.clone(),
            liquidity_tier: cand.liquidity_tier.clone(),
            turnover_days_doi: cand.turnover_days_doi,
            unit_price: unit_p,
            qty,
            cost,
            est_steam_net: net,
            ratio_sell: cand.ratio_sell,
            ratio_safe_7d: cand.ratio_safe_7d.or(cand.ratio_sell),
            ratio_clearing: cand.ratio_clearing.or(cand.ratio_sell),
        });
    }

    let total_cost = round2(allocations.iter().map(|a| a.cost).sum::<f64>());
    let est_steam_net = round2(allocations.iter().map(|a| a.est_steam_net).sum::<f64>());
    let est_savings = round2((est_steam_net - total_cost).max(0.0));
    let eff_ratio = if est_steam_net > 0.0 { Some(round4(total_cost / est_steam_net)) } else { None };
    let thermometer = build_market_thermometer(scored_items, macro_json, eff_min, eff_max);

    SmartPicksResult {
        budget: round2(budget),
        goal: goal.to_string(),
        max_ratio: round4(max_ratio),
        include_cheap_cases,
        algorithm_version: "DAHC-V1".to_string(),
        market_thermometer: thermometer,
        discount_tier_counts,
        picks,
        near_miss_picks,
        budget_plan: BudgetPlan {
            allocations,
            total_cost,
            remaining_budget: remaining,
            est_steam_net,
            est_savings,
            effective_ratio: eff_ratio,
            effective_zhe: eff_ratio.map(|r| round2(r * 10.0)),
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dahc_blocks_toxic_and_short_history_downtrend() {
        let snap = ItemSnapshotRow {
            market_hash_name: "CZ75-Auto | Polymer (Field-Tested)".to_string(),
            name_cn: "CZ75 | 聚合物 (久经沙场)".to_string(),
            category: "手枪".to_string(),
            rarity: "军规级".to_string(),
            csqaq_good_id: Some(12),
            uuyp_id: None,
            buff_id: None,
            c5_id: None,
            image_url: None,
            history_90d_fetched_at: None,
            steam_sell_price: Some(3.08),
            steam_buy_price: None,
            steam_volume_24h: Some(0),
            steam_buy_num: Some(18000),
            steam_sell_num: Some(584),
            steam_median_price: None,
            steam_live_volume_24h: None,
            steam_turnover_24h: None,
            steam_avg_7d: None,
            buff_avg_7d: None,
            uuyp_avg_7d: None,
            c5_avg_7d: None,
            avg_7d_updated_at: None,
            steam_buy_updated_at: None,
            uuyp_updated_at: None,
            buff_updated_at: None,
            steam_verified_at: None,
            steam_price_source: Some("steamdt".to_string()),
            steam_price_updated_at: None,
            uuyp_sell_price: Some(2.26),
            uuyp_buy_price: None,
            uuyp_sell_num: Some(126),
            eco_sell_price: None,
            eco_sell_num: None,
            buff_sell_price: Some(2.01),
            buff_sell_num: Some(79),
            c5_sell_price: Some(2.16),
            c5_sell_num: Some(112),
            c5_updated_at: None,
            change_1d_hint: Some(-8.22),
            change_7d_hint: Some(-8.64),
            change_30d_hint: Some(-9.87),
            source: Some("steamdt".to_string()),
            snapshot_updated_at: None,
        };
        let scored = score_item(&snap, &[], "balanced", "best", false);
        assert_eq!(scored.risk_level, "high");
        assert!(!scored.dahc_eligible);
        assert!(scored.risk_tags.iter().any(|t| t == "持续阴跌"));
        assert!(scored.risk_tags.iter().any(|t| t == "低价分币税损耗"));
        assert!(!scored.risk_tags.iter().any(|t| t == "缺少Steam求购价"));
        assert!(scored.total_score <= 64.9);
    }
}
