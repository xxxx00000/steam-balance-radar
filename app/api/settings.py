"""Provider settings, credential masking, connectivity test, and manual sync API."""

from __future__ import annotations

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


class ProviderTestRequest(BaseModel):
    provider: Literal["demo", "csqaq", "steamdt"]
    token: str | None = None


def _public_settings_view() -> dict[str, Any]:
    raw = db.get_all_settings()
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
    }


@router.get("")
def get_settings() -> dict[str, Any]:
    return {"settings": _public_settings_view()}


@router.put("")
def put_settings(payload: SettingsUpdate) -> dict[str, Any]:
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

    if updates:
        db.update_settings(updates)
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


@router.post("/sync")
async def trigger_sync() -> dict[str, Any]:
    mode = db.get_setting("provider_mode", "demo")
    result = await scheduler.run_sync_now(jitter=(mode == "demo"))
    return {
        **result,
        "settings": _public_settings_view(),
    }
