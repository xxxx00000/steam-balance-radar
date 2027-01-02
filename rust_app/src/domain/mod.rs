pub mod backtest_engine;
pub mod pricing;
pub mod recommendation;
pub mod risk;
pub mod steam_fee;

#[cfg(test)]
mod contract_tests {
    use super::recommendation::score_item;
    use super::steam_fee::{calc_knife_ratio, calc_steam_net_proceeds};
    use crate::db::{CandleRow, ItemSnapshotRow};
    use serde_json::Value;

    fn build_candles(spec: &Value) -> Vec<CandleRow> {
        let kind = spec["kind"].as_str().unwrap_or("flat");
        let days = spec["days"].as_u64().unwrap_or(0) as usize;
        let cash = spec["cash"].as_f64().unwrap_or(0.0);
        let source = spec["source"].as_str().unwrap_or("steamdt_kline").to_string();
        let is_sdt = source.contains("steamdt");
        let nulls: Vec<usize> = spec
            .get("null_indices")
            .and_then(|v| v.as_array())
            .map(|arr| arr.iter().filter_map(|x| x.as_u64().map(|n| n as usize)).collect())
            .unwrap_or_default();

        (0..days)
            .map(|i| {
                let price = match kind {
                    "steady" => {
                        let base = spec["base"].as_f64().unwrap_or(0.0);
                        if i == days.saturating_sub(2) {
                            Some(base + 0.2)
                        } else if i == days.saturating_sub(1) {
                            Some(base + 0.1)
                        } else {
                            Some(base + if i % 2 == 1 { 0.4 } else { 0.0 })
                        }
                    }
                    "linear" => {
                        let st = spec["start"].as_f64().unwrap_or(0.0);
                        let step = spec["step"].as_f64().unwrap_or(0.0);
                        Some(((st + i as f64 * step) * 100.0).round() / 100.0)
                    }
                    "sparse" if nulls.contains(&i) => None,
                    _ => Some(spec["base"].as_f64().unwrap_or(0.0)),
                };
                CandleRow {
                    market_hash_name: String::new(),
                    candle_date: format!("2026-11-{:02}", i + 1),
                    steam_price: price,
                    steam_high: if is_sdt { price.map(|p| (p * 1.015 * 100.0).round() / 100.0) } else { None },
                    steam_low: if is_sdt { price.map(|p| (p * 0.985 * 100.0).round() / 100.0) } else { None },
                    uuyp_price: Some(cash),
                    eco_price: None,
                    buff_price: Some(((cash + 0.5) * 100.0).round() / 100.0),
                    c5_price: None,
                    volume: Some(200),
                    source: Some(source.clone()),
                }
            })
            .collect()
    }

    fn snap_from_json(v: &Value) -> ItemSnapshotRow {
        let s = |k: &str| v.get(k).and_then(|x| x.as_str()).map(|x| x.to_string());
        let f = |k: &str| v.get(k).and_then(|x| x.as_f64());
        let i = |k: &str| v.get(k).and_then(|x| x.as_i64());
        ItemSnapshotRow {
            market_hash_name: s("market_hash_name").unwrap_or_default(),
            name_cn: s("name_cn").unwrap_or_default(),
            category: s("category").unwrap_or_default(),
            rarity: s("rarity").unwrap_or_default(),
            csqaq_good_id: i("csqaq_good_id"),
            uuyp_id: s("uuyp_id"),
            buff_id: s("buff_id"),
            c5_id: s("c5_id"),
            image_url: s("image_url"),
            history_90d_fetched_at: s("history_90d_fetched_at"),
            steam_sell_price: f("steam_sell_price"),
            steam_buy_price: f("steam_buy_price"),
            steam_volume_24h: i("steam_volume_24h"),
            steam_buy_num: i("steam_buy_num"),
            steam_sell_num: i("steam_sell_num"),
            steam_median_price: f("steam_median_price"),
            steam_live_volume_24h: i("steam_live_volume_24h"),
            steam_turnover_24h: i("steam_turnover_24h"),
            steam_avg_7d: f("steam_avg_7d"),
            buff_avg_7d: f("buff_avg_7d"),
            uuyp_avg_7d: f("uuyp_avg_7d"),
            c5_avg_7d: f("c5_avg_7d"),
            avg_7d_updated_at: s("avg_7d_updated_at"),
            steam_buy_updated_at: s("steam_buy_updated_at"),
            uuyp_updated_at: s("uuyp_updated_at"),
            buff_updated_at: s("buff_updated_at"),
            steam_verified_at: s("steam_verified_at"),
            steam_price_source: s("steam_price_source"),
            steam_price_updated_at: s("steam_price_updated_at"),
            uuyp_sell_price: f("uuyp_sell_price"),
            uuyp_buy_price: f("uuyp_buy_price"),
            uuyp_sell_num: i("uuyp_sell_num"),
            eco_sell_price: f("eco_sell_price"),
            eco_sell_num: i("eco_sell_num"),
            buff_sell_price: f("buff_sell_price"),
            buff_sell_num: i("buff_sell_num"),
            c5_sell_price: f("c5_sell_price"),
            c5_sell_num: i("c5_sell_num"),
            c5_updated_at: s("c5_updated_at"),
            change_1d_hint: f("change_1d_hint"),
            change_7d_hint: f("change_7d_hint"),
            change_30d_hint: f("change_30d_hint"),
            source: s("source"),
            snapshot_updated_at: s("snapshot_updated_at"),
        }
    }

    #[test]
    fn shared_dahc_contract_cases_pass() {
        let raw = include_str!("../../../tests/fixtures/dahc_contract_cases.json");
        let data: Value = serde_json::from_str(raw).expect("valid contract JSON");

        for case in data["steam_fee_cases"].as_array().unwrap() {
            let bp = case["buyer_price"].as_f64().unwrap();
            let exp_net = case["expected_net"].as_f64().unwrap();
            let exp_fee = case["expected_total_fee"].as_f64().unwrap();
            let got = calc_steam_net_proceeds(bp);
            assert_eq!(got.net_proceeds, exp_net, "fee net mismatch for {bp}");
            let total_fee = ((got.steam_fee + got.game_fee) * 100.0).round() / 100.0;
            assert_eq!(total_fee, exp_fee, "fee total mismatch for {bp}");
        }

        for case in data["knife_ratio_cases"].as_array().unwrap() {
            let buy = case["buy_price"].as_f64();
            let steam = case["steam_price"].as_f64();
            let exp = case["expected_ratio"].as_f64();
            assert_eq!(calc_knife_ratio(buy, steam), exp, "ratio mismatch for {case}");
        }

        for case in data["scoring_cases"].as_array().unwrap() {
            let cid = case["id"].as_str().unwrap();
            let snap = snap_from_json(&case["snapshot"]);
            let candles = build_candles(&case["candles_spec"]);
            let scored = score_item(&snap, &candles, "balanced", "best", false);
            let exp = &case["expect"];

            if let Some(rl) = exp.get("risk_level").and_then(|v| v.as_str()) {
                assert_eq!(scored.risk_level, rl, "{cid}: risk_level={}", scored.risk_level);
            }
            if let Some(el) = exp.get("dahc_eligible").and_then(|v| v.as_bool()) {
                assert_eq!(scored.dahc_eligible, el, "{cid}: tags={:?}", scored.risk_tags);
            }
            if let Some(lt) = exp.get("liquidity_tier").and_then(|v| v.as_str()) {
                assert_eq!(scored.liquidity_tier, lt, "{cid}: tier={}", scored.liquidity_tier);
            }
            if let Some(ltn) = exp.get("liquidity_tier_not").and_then(|v| v.as_str()) {
                assert_ne!(scored.liquidity_tier, ltn, "{cid}: unexpected tier {ltn}");
            }
            if let Some(doi) = exp.get("turnover_days_doi").and_then(|v| v.as_f64()) {
                assert_eq!(scored.turnover_days_doi, Some(doi), "{cid}: doi");
            }
            if let Some(cs) = exp.get("c5_stale").and_then(|v| v.as_bool()) {
                assert_eq!(scored.c5_stale, cs, "{cid}: c5_stale");
            }
            if let Some(bp) = exp.get("best_platform").and_then(|v| v.as_str()) {
                assert_eq!(scored.best_platform.as_deref(), Some(bp), "{cid}: best_platform");
            }
            if let Some(tp) = exp.get("tp_depth").and_then(|v| v.as_i64()) {
                assert_eq!(scored.tp_depth, tp, "{cid}: tp_depth");
            }
            if let Some(m) = exp.get("ratio_safe_7d_max").and_then(|v| v.as_f64()) {
                assert!(scored.ratio_safe_7d.unwrap() <= m, "{cid}: safe7={:?}", scored.ratio_safe_7d);
            }
            if let Some(m) = exp.get("ratio_exec_max").and_then(|v| v.as_f64()) {
                assert!(scored.ratio_exec.unwrap() <= m, "{cid}: exec={:?}", scored.ratio_exec);
            }
            if let Some(m) = exp.get("ratio_buy_min").and_then(|v| v.as_f64()) {
                assert!(scored.ratio_buy.unwrap() >= m, "{cid}: buy={:?}", scored.ratio_buy);
            }
            if let Some(arr) = exp.get("must_have_tags").and_then(|v| v.as_array()) {
                for t in arr {
                    let ts = t.as_str().unwrap();
                    assert!(scored.risk_tags.iter().any(|x| x == ts), "{cid}: missing {ts} in {:?}", scored.risk_tags);
                }
            }
            if let Some(arr) = exp.get("must_not_have_tags").and_then(|v| v.as_array()) {
                for t in arr {
                    let ts = t.as_str().unwrap();
                    assert!(!scored.risk_tags.iter().any(|x| x == ts), "{cid}: unexpected {ts} in {:?}", scored.risk_tags);
                }
            }
        }
    }
}
