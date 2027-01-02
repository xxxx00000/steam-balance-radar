use crate::config::{round2, round4};
use crate::db::{CandleRow, ItemSnapshotRow};
use crate::domain::recommendation::{passes_dahc_gates, ScoredItem};
use crate::domain::risk::{clamp, is_valid_fresh_bid, median_in_place, quantile};
use crate::domain::steam_fee::calc_steam_net_proceeds;
use serde::Serialize;
use serde_json::Value;
use std::collections::{BTreeMap, HashMap};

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

pub fn calc_ratio_score(ratio_val: Option<f64>, ratio_buy: Option<f64>) -> f64 {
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

