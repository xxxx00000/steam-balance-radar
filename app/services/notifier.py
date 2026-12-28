"""Alert rule evaluation, DB event persistence, and optional Webhook delivery."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from app import db
from app.services.scoring import score_item


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


async def _send_webhook(webhook_url: str, title: str, message: str) -> None:
    url = (webhook_url or "").strip()
    if not url:
        return
    # Payload includes keys compatible with Feishu, Discord, and generic webhooks.
    payload = {
        "msg_type": "text",
        "content": {"text": f"[{title}] {message}"},
        "text": f"[{title}] {message}",
        "title": title,
        "message": message,
    }
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            await client.post(url, json=payload)
    except Exception:
        # Never break sync or alert evaluation due to webhook errors.
        pass


def _evaluate_rule_against_item(rule: dict[str, Any], scored: dict[str, Any]) -> tuple[bool, float | None, str]:
    rule_type = rule["rule_type"]
    threshold = float(rule["threshold"])
    platform = rule.get("platform") or "best"
    name_cn = scored.get("name_cn") or scored["market_hash_name"]

    if rule_type == "ratio_below":
        if platform in ("uuyp", "eco", "buff", "c5"):
            val = (scored.get("ratio_by_platform") or {}).get(platform)
        else:
            val = scored.get("ratio_clearing") or scored.get("ratio_sell")
        if val is not None and val <= threshold:
            return (
                True,
                float(val),
                f"{name_cn} 当前可成交挂刀比例为 {val:.4f} ({val * 10:.2f} 折)，已低于设定阈值 {threshold:.4f}",
            )
    elif rule_type == "drop_1d_above":
        change_1d = float(scored.get("change_1d_pct") or 0.0)
        drop_pct = -change_1d
        if drop_pct >= threshold:
            return (
                True,
                round(drop_pct, 2),
                f"{name_cn} 近1日跌幅达 {drop_pct:.2f}%，超过预警阈值 {threshold:.2f}%",
            )
    elif rule_type == "percentile_below":
        pct = float(scored.get("price_percentile_30d") or 50.0)
        if pct <= threshold:
            return (
                True,
                round(pct, 1),
                f"{name_cn} 当前处于近30日 {pct:.1f}% 低位分位（阈值 <= {threshold:.1f}%）",
            )
    elif rule_type == "price_below":
        if platform in ("uuyp", "eco", "buff", "c5"):
            price = scored.get(f"{platform}_sell_price")
        else:
            price = scored.get("best_buy_price")
        if price is not None and float(price) <= threshold:
            return (
                True,
                float(price),
                f"{name_cn} 当前买入价 ¥{float(price):.2f}，已低于设定阈值 ¥{threshold:.2f}",
            )
    return False, None, ""


async def evaluate_alerts(bypass_cooldown: bool = False) -> list[dict[str, Any]]:
    """Evaluate all enabled alert rules against current market snapshots."""
    rules = [r for r in db.list_alert_rules() if r.get("enabled")]
    if not rules:
        return []

    rows = db.fetch_all_items_with_snapshots()
    candles_map = db.fetch_candles_grouped(days=60)
    by_name = {r["market_hash_name"]: r for r in rows}

    webhook_url = db.get_setting("webhook_url", "")
    now_dt = datetime.now(timezone.utc)
    now_iso = db.utc_now_iso()
    triggered_events: list[dict[str, Any]] = []

    for rule in rules:
        m_name = rule["market_hash_name"]
        row = by_name.get(m_name)
        if not row:
            continue

        if not bypass_cooldown and rule.get("last_triggered_at"):
            last_dt = _parse_iso(rule["last_triggered_at"])
            if last_dt and (now_dt - last_dt) < timedelta(minutes=60):
                continue

        scored = score_item(
            item=row,
            snapshot=row,
            candles=candles_map.get(m_name, []),
            strategy="balanced",
            platform_filter=rule.get("platform") or "best",
        )
        matched, metric_val, message = _evaluate_rule_against_item(rule, scored)
        if not matched:
            continue

        title = f"价格/比例预警 · {scored['name_cn']}"
        event = db.create_alert_event(
            rule_id=rule["id"],
            market_hash_name=m_name,
            title=title,
            message=message,
            metric_value=metric_val,
        )
        db.update_alert_rule(rule["id"], {"last_triggered_at": now_iso})
        triggered_events.append(event)
        if webhook_url:
            await _send_webhook(webhook_url, title, message)

    return triggered_events
