"""Provider settings, credential masking, connectivity test, and manual sync API."""

from __future__ import annotations

import math
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app import db
from app.providers.csqaq import CSQAQProvider
from app.providers.demo import DemoProvider
from app.providers.steamdt import SteamDTProvider
from app.services import autostart, scheduler

router = APIRouter(prefix="/api/settings", tags=["settings"])

MASKED_PLACEHOLDER = "********"


def _mask_secret(secret: str) -> str:
    clean = (secret or "").strip()
    if not clean:
        return ""
    if len(clean) <= 6:
        return MASKED_PLACEHOLDER
    return f"{clean[:3]}***{clean[-3:]}"


class SettingsUpdate(BaseModel):
    provider_mode: Literal["demo", "csqaq", "steamdt", "hybrid"] | None = None
    csqaq_token: str | None = None
    steamdt_api_key: str | None = None
    poll_interval_minutes: int | None = Field(default=None, ge=1, le=1440)
    webhook_url: str | None = None
    steam_verify_enabled: bool | None = None
    auto_start: bool | None = None
    minimize_to_tray: bool | None = None
    catalog_target_items: int | None = Field(default=None, ge=100, le=5000)
    sync_batch_size: int | None = Field(default=None, ge=100, le=500)
    reset_sync_cursor: bool | None = None
    history_auto_enrich: bool | None = None
    history_target_items: int | None = Field(default=None, ge=50, le=1000)


class ProviderTestRequest(BaseModel):
    provider: Literal["demo", "csqaq", "steamdt"]
    token: str | None = None


def _public_settings_view() -> dict[str, Any]:
    raw = db.get_all_settings()
    target = max(100, min(5000, int(raw.get("catalog_target_items", "2000") or 2000)))
    batch_size = max(100, min(500, int(raw.get("sync_batch_size", "500") or 500)))
    base_pages = max(1, math.ceil(target / batch_size))
    stored_pages = int(raw.get("total_sync_pages", str(base_pages)) or base_pages)
    total_pages = max(base_pages, min(base_pages + 3, stored_pages))
    cursor = int(raw.get("csqaq_page_cursor", "1") or 1)
    if cursor < 1 or cursor > total_pages:
        cursor = 1
    last_page = int(raw.get("last_synced_page", "0") or 0)
    return {
        "provider_mode": raw.get("provider_mode", "demo"),
        "csqaq_token_masked": _mask_secret(raw.get("csqaq_token", "")),
        "has_csqaq_token": bool(raw.get("csqaq_token", "").strip()),
        "steamdt_api_key_masked": _mask_secret(raw.get("steamdt_api_key", "")),
        "has_steamdt_api_key": bool(raw.get("steamdt_api_key", "").strip()),
        "poll_interval_minutes": int(raw.get("poll_interval_minutes", "15") or 15),
        "webhook_url": raw.get("webhook_url", ""),
        "steam_verify_enabled": raw.get("steam_verify_enabled", "true") == "true",
        "last_sync_at": raw.get("last_sync_at", ""),
        "last_sync_status": raw.get("last_sync_status", "idle"),
        "last_sync_message": raw.get("last_sync_message", ""),
        "auto_start": autostart.is_autostart_enabled(),
        "minimize_to_tray": raw.get("minimize_to_tray", "true") == "true",
        "catalog_target_items": target,
        "sync_batch_size": batch_size,
        "csqaq_page_cursor": cursor,
        "last_synced_page": last_page,
        "total_sync_pages": total_pages,
        "cached_items_count": db.count_items(),
        "history_auto_enrich": raw.get("history_auto_enrich", "true") == "true",
        "history_target_items": max(50, min(1000, int(raw.get("history_target_items", "300") or 300))),
        "history_deep_items": db.count_deep_history_items(min_steam_days=30),
        "history_15d_items": db.count_deep_history_items(min_steam_days=15),
        "last_history_enrich_at": raw.get("last_history_enrich_at", ""),
        "last_history_enrich_msg": raw.get("last_history_enrich_msg", ""),
        "csqaq_ip_status": raw.get("csqaq_ip_status", ""),
        **scheduler.get_sync_runtime_status(),
    }


@router.get("")
def get_settings() -> dict[str, Any]:
    return {"settings": _public_settings_view()}


@router.put("")
async def put_settings(payload: SettingsUpdate) -> dict[str, Any]:
    updates: dict[str, str] = {}
    if payload.provider_mode is not None:
        updates["provider_mode"] = payload.provider_mode
    if payload.csqaq_token is not None and "***" not in payload.csqaq_token and payload.csqaq_token != MASKED_PLACEHOLDER:
        updates["csqaq_token"] = payload.csqaq_token.strip()
    if payload.steamdt_api_key is not None and "***" not in payload.steamdt_api_key and payload.steamdt_api_key != MASKED_PLACEHOLDER:
        updates["steamdt_api_key"] = payload.steamdt_api_key.strip()
    if payload.poll_interval_minutes is not None:
        updates["poll_interval_minutes"] = str(payload.poll_interval_minutes)
        scheduler.reschedule(payload.poll_interval_minutes)
    if payload.webhook_url is not None:
        updates["webhook_url"] = payload.webhook_url.strip()
    if payload.steam_verify_enabled is not None:
        updates["steam_verify_enabled"] = "true" if payload.steam_verify_enabled else "false"
    if payload.minimize_to_tray is not None:
        updates["minimize_to_tray"] = "true" if payload.minimize_to_tray else "false"
    if payload.auto_start is not None:
        res = autostart.set_autostart(payload.auto_start)
        updates["auto_start"] = "true" if res.get("enabled") else "false"

    raw_now = db.get_all_settings()
    new_target = payload.catalog_target_items if payload.catalog_target_items is not None else int(raw_now.get("catalog_target_items", "2000") or 2000)
    new_batch = payload.sync_batch_size if payload.sync_batch_size is not None else int(raw_now.get("sync_batch_size", "500") or 500)
    if payload.catalog_target_items is not None:
        updates["catalog_target_items"] = str(new_target)
    if payload.sync_batch_size is not None:
        updates["sync_batch_size"] = str(new_batch)

    new_total_pages = max(1, math.ceil(max(100, new_target) / max(100, new_batch)))
    if payload.catalog_target_items is not None or payload.sync_batch_size is not None:
        updates["total_sync_pages"] = str(new_total_pages)

    curr_cursor = int(raw_now.get("csqaq_page_cursor", "1") or 1)
    if payload.reset_sync_cursor or curr_cursor > new_total_pages:
        updates["csqaq_page_cursor"] = "1"
    if payload.history_auto_enrich is not None:
        updates["history_auto_enrich"] = "true" if payload.history_auto_enrich else "false"
    if payload.history_target_items is not None:
        updates["history_target_items"] = str(payload.history_target_items)

    if updates:
        db.update_settings(updates)
    should_check_autofill = bool(
        payload.reset_sync_cursor
        or any(
            k in updates
            for k in ("catalog_target_items", "sync_batch_size", "provider_mode", "csqaq_token", "steamdt_api_key")
        )
    )
    if should_check_autofill:
        scheduler.trigger_autofill_if_needed()
    return {"ok": True, "settings": _public_settings_view()}


@router.post("/test-provider")
async def test_provider(payload: ProviderTestRequest) -> dict[str, Any]:
    if payload.provider == "demo":
        return await DemoProvider().test_connection()
    if payload.provider == "csqaq":
        candidate = (payload.token or "").strip()
        if not candidate or "***" in candidate or candidate == MASKED_PLACEHOLDER:
            candidate = db.get_setting("csqaq_token", "")
        return await CSQAQProvider(candidate).test_connection()
    if payload.provider == "steamdt":
        candidate = (payload.token or "").strip()
        if not candidate or "***" in candidate or candidate == MASKED_PLACEHOLDER:
            candidate = db.get_setting("steamdt_api_key", "")
        return await SteamDTProvider(candidate).test_connection()
    return {"ok": False, "provider": payload.provider, "message": "未知数据源"}


@router.post("/bind-csqaq-ip")
async def bind_csqaq_ip() -> dict[str, Any]:
    token = db.get_setting("csqaq_token", "").strip()
    if not token:
        return {"ok": False, "message": "请先保存 CSQAQ ApiToken"}
    res = await CSQAQProvider(token).bind_local_ip()
    return {**res, "settings": _public_settings_view()}


@router.post("/sync")
async def trigger_sync() -> dict[str, Any]:
    mode = db.get_setting("provider_mode", "demo")
    result = await scheduler.run_sync_now(jitter=(mode == "demo"))
    return {
        **result,
        "settings": _public_settings_view(),
    }
