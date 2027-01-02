"""Shared cross-language DAHC-V1 golden contract tests (Python seam)."""

from __future__ import annotations

import json
from pathlib import Path

from app.domain.recommendation import score_item
from app.domain.steam_fee import calc_knife_ratio, calc_steam_net_proceeds

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "dahc_contract_cases.json"


def _build_candles(spec: dict) -> list[dict]:
    kind = spec["kind"]
    days = int(spec["days"])
    cash = float(spec["cash"])
    source = spec["source"]
    is_sdt = "steamdt" in source
    null_set = set(spec.get("null_indices", []))
    out: list[dict] = []
    for i in range(days):
        if kind == "steady":
            price = float(spec["base"]) + (0.4 if i % 2 == 1 else 0.0)
            if i == days - 2:
                price = float(spec["base"]) + 0.2
            elif i == days - 1:
                price = float(spec["base"]) + 0.1
        elif kind == "linear":
            price = round(float(spec["start"]) + i * float(spec["step"]), 2)
        elif kind == "sparse" and i in null_set:
            price = None
        else:
            price = float(spec["base"])
        out.append(
            {
                "candle_date": f"2026-11-{i + 1:02d}",
                "steam_price": price,
                "steam_high": round(price * 1.015, 2) if (is_sdt and price is not None) else None,
                "steam_low": round(price * 0.985, 2) if (is_sdt and price is not None) else None,
                "uuyp_price": cash,
                "buff_price": round(cash + 0.5, 2),
                "volume": 200,
                "source": source,
            }
        )
    return out


def test_dahc_contract_steam_fee_and_ratio():
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    for case in data["steam_fee_cases"]:
        res = calc_steam_net_proceeds(case["buyer_price"])
        assert res["net_proceeds"] == case["expected_net"], case
        total_fee = round(res["steam_fee"] + res["game_fee"], 2)
        assert total_fee == case["expected_total_fee"], case

    for case in data["knife_ratio_cases"]:
        got = calc_knife_ratio(case["buy_price"], case["steam_price"])
        assert got == case["expected_ratio"], case


def test_dahc_contract_scoring_cases():
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    for case in data["scoring_cases"]:
        snap = case["snapshot"]
        candles = _build_candles(case["candles_spec"])
        scored = score_item(snap, snap, candles)
        exp = case["expect"]
        cid = case["id"]

        if "risk_level" in exp:
            assert scored["risk_level"] == exp["risk_level"], f"{cid}: {scored['risk_level']}"
        if "dahc_eligible" in exp:
            assert scored["dahc_eligible"] is exp["dahc_eligible"], f"{cid}: {scored['dahc_eligible']} tags={scored['risk_tags']}"
        if "liquidity_tier" in exp:
            assert scored["liquidity_tier"] == exp["liquidity_tier"], f"{cid}: {scored['liquidity_tier']}"
        if "liquidity_tier_not" in exp:
            assert scored["liquidity_tier"] != exp["liquidity_tier_not"], f"{cid}: {scored['liquidity_tier']}"
        if "turnover_days_doi" in exp:
            assert scored["turnover_days_doi"] == exp["turnover_days_doi"], f"{cid}: {scored['turnover_days_doi']}"
        if "c5_stale" in exp:
            assert scored["c5_stale"] is exp["c5_stale"], f"{cid}"
        if "best_platform" in exp:
            assert scored["best_platform"] == exp["best_platform"], f"{cid}"
        if "tp_depth" in exp:
            assert scored["tp_depth"] == exp["tp_depth"], f"{cid}"
        if "ratio_safe_7d_max" in exp:
            assert scored["ratio_safe_7d"] is not None and scored["ratio_safe_7d"] <= exp["ratio_safe_7d_max"], f"{cid}: {scored['ratio_safe_7d']}"
        if "ratio_exec_max" in exp:
            assert scored["ratio_exec"] is not None and scored["ratio_exec"] <= exp["ratio_exec_max"], f"{cid}: {scored['ratio_exec']}"
        if "ratio_buy_min" in exp:
            assert scored["ratio_buy"] is not None and scored["ratio_buy"] >= exp["ratio_buy_min"], f"{cid}: {scored['ratio_buy']}"
        for tag in exp.get("must_have_tags", []):
            assert tag in scored["risk_tags"], f"{cid}: missing {tag} in {scored['risk_tags']}"
        for tag in exp.get("must_not_have_tags", []):
            assert tag not in scored["risk_tags"], f"{cid}: unexpected {tag} in {scored['risk_tags']}"
