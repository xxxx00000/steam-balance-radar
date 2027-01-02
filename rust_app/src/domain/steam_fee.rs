use crate::config::{round2, round4};
use serde::Serialize;
use std::collections::HashMap;

#[derive(Debug, Clone, Serialize)]
pub struct SteamFeeBreakdown {
    pub buyer_price: f64,
    pub net_proceeds: f64,
    pub steam_fee: f64,
    pub game_fee: f64,
    pub effective_fee_rate: f64,
}

/// Exact integer-cent buyer price from seller net cents:
/// 5% Steam fee + 10% CS2 game fee, each floored to cents with min 1 cent.
pub fn calc_buyer_price_cents(seller_net_cents: i64) -> (i64, i64, i64) {
    if seller_net_cents <= 0 {
        return (0, 0, 0);
    }
    let steam_fee = (seller_net_cents / 20).max(1);
    let game_fee = (seller_net_cents / 10).max(1);
    (seller_net_cents + steam_fee + game_fee, steam_fee, game_fee)
}

pub fn invert_buyer_cents(buyer_cents: i64) -> (i64, i64, i64, i64) {
    if buyer_cents <= 2 {
        return (0, 0, 0, 0);
    }
    let approx = ((buyer_cents * 100) / 115).max(1);
    let mut lo = (approx - 4).max(1);
    let mut hi = (approx + 4).min(buyer_cents - 2);
    if calc_buyer_price_cents(lo).0 > buyer_cents {
        lo = 1;
    }
    if calc_buyer_price_cents(hi).0 <= buyer_cents {
        hi = buyer_cents - 2;
    }
    let mut best_net = 0;
    while lo <= hi {
        let mid = (lo + hi) / 2;
        if calc_buyer_price_cents(mid).0 <= buyer_cents {
            best_net = mid;
            lo = mid + 1;
        } else {
            hi = mid - 1;
        }
    }
    if best_net <= 0 {
        return (0, 0, 0, 0);
    }
    let (total, steam_fee, game_fee) = calc_buyer_price_cents(best_net);
    (best_net, total, steam_fee, game_fee)
}

pub fn calc_steam_net_proceeds(buyer_price: f64) -> SteamFeeBreakdown {
    if !buyer_price.is_finite() || buyer_price <= 0.0 {
        return SteamFeeBreakdown {
            buyer_price: 0.0,
            net_proceeds: 0.0,
            steam_fee: 0.0,
            game_fee: 0.0,
            effective_fee_rate: 0.0,
        };
    }
    let buyer_cents = (buyer_price * 100.0).round() as i64;
    let (best_net, total_cents, steam_fee_cents, game_fee_cents) = invert_buyer_cents(buyer_cents);
    if best_net <= 0 {
        return SteamFeeBreakdown {
            buyer_price: round2(buyer_cents as f64 / 100.0),
            net_proceeds: 0.0,
            steam_fee: 0.0,
            game_fee: 0.0,
            effective_fee_rate: 1.0,
        };
    }
    let remainder = (buyer_cents - total_cents).max(0);
    let total_fee = steam_fee_cents + game_fee_cents + remainder;
    SteamFeeBreakdown {
        buyer_price: round2(buyer_cents as f64 / 100.0),
        net_proceeds: round2(best_net as f64 / 100.0),
        steam_fee: round2(steam_fee_cents as f64 / 100.0),
        game_fee: round2((game_fee_cents + remainder) as f64 / 100.0),
        effective_fee_rate: if buyer_cents > 0 {
            round4(total_fee as f64 / buyer_cents as f64)
        } else {
            0.0
        },
    }
}

pub fn calc_knife_ratio(buy_price: Option<f64>, steam_price: Option<f64>) -> Option<f64> {
    let bp = buy_price?;
    let sp = steam_price?;
    if !bp.is_finite() || !sp.is_finite() || bp <= 0.0 || sp <= 0.0 {
        return None;
    }
    let net = calc_steam_net_proceeds(sp).net_proceeds;
    if net <= 0.0 {
        return None;
    }
    Some(round4(bp / net))
}

pub fn build_platform_links(
    market_hash_name: &str,
    name_cn: &str,
    uuyp_id: Option<&str>,
    buff_id: Option<&str>,
    c5_id: Option<&str>,
) -> HashMap<String, String> {
    let hash_enc = urlencoding::encode(market_hash_name);
    let cn_src = if name_cn.is_empty() {
        market_hash_name
    } else {
        name_cn
    };
    let cn_enc = urlencoding::encode(cn_src);

    let uuyp_url = match uuyp_id.filter(|s| !s.is_empty()) {
        Some(id) => format!(
            "https://www.youpin898.com/goodInfo?id={}",
            urlencoding::encode(id)
        ),
        None => format!("https://www.youpin898.com/market/csgo?listType=10&keyword={cn_enc}"),
    };
    let buff_url = match buff_id.filter(|s| !s.is_empty()) {
        Some(id) => format!("https://buff.163.com/goods/{}", urlencoding::encode(id)),
        None => format!(
            "https://buff.163.com/market/csgo#tab=selling&page_num=1&search={cn_enc}"
        ),
    };
    let c5_url = match c5_id.filter(|s| !s.is_empty()) {
        Some(id) => format!(
            "https://www.c5game.com/csgo/{}/1.html",
            urlencoding::encode(id)
        ),
        None => format!("https://www.c5game.com/csgo/default/result.html?keyword={cn_enc}"),
    };

    let mut map = HashMap::new();
    map.insert(
        "steam".to_string(),
        format!("https://steamcommunity.com/market/listings/730/{hash_enc}"),
    );
    map.insert("uuyp".to_string(), uuyp_url);
    map.insert(
        "eco".to_string(),
        format!("https://www.ecosteam.cn/goods/730-1-1-0-0-0-0.html?keyword={cn_enc}"),
    );
    map.insert("buff".to_string(), buff_url);
    map.insert("c5".to_string(), c5_url);
    map
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn steam_fee_matches_python_oracle() {
        assert_eq!(calc_steam_net_proceeds(0.0).net_proceeds, 0.0);
        let b = calc_steam_net_proceeds(115.0);
        assert_eq!(b.net_proceeds, 100.0);
        assert_eq!(b.steam_fee, 5.0);
        assert_eq!(b.game_fee, 10.0);
        assert_eq!(calc_knife_ratio(Some(72.0), Some(115.0)), Some(0.72));

        let mut prev = 0.0;
        for cents in 3..500 {
            let net = calc_steam_net_proceeds(cents as f64 / 100.0).net_proceeds;
            assert!(net >= prev);
            prev = net;
        }
    }
}
