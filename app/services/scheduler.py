"""Background APScheduler management for periodic sync and alert evaluation."""

from __future__ import annotations

import asyncio
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app import db
from app.providers.manager import sync_market_data
from app.services.backtest import settle_due_test_cases
from app.services.notifier import evaluate_alerts

_scheduler: AsyncIOScheduler | None = None
_JOB_ID = "market_sync_job"

AUTOFILL_INTERVAL_SEC: float = 12.0
AUTOFILL_MAX_BATCHES_PER_RUN: int = 15

_sync_lock: asyncio.Lock | None = None
_sync_lock_loop: asyncio.AbstractEventLoop | None = None
_autofill_task: asyncio.Task[Any] | None = None
_autofill_running: bool = False
_sync_in_progress: bool = False


def _get_sync_lock() -> asyncio.Lock:
    """Return an asyncio.Lock bound to the current running event loop."""
    global _sync_lock, _sync_lock_loop
    loop = asyncio.get_running_loop()
    if _sync_lock is None or _sync_lock_loop is not loop:
        _sync_lock = asyncio.Lock()
        _sync_lock_loop = loop
    return _sync_lock


def get_sync_runtime_status() -> dict[str, bool]:
    """Expose live background auto-fill and active sync flags."""
    return {
        "is_autofilling": _autofill_running,
        "is_syncing": _sync_in_progress,
    }


def needs_autofill() -> bool:
    """Return True when active live provider should keep filling local cache up to target cap."""
    settings = db.get_all_settings()
    mode = settings.get("provider_mode", "demo")
    if mode == "demo":
        return False

    csqaq_token = settings.get("csqaq_token", "").strip()
    steamdt_key = settings.get("steamdt_api_key", "").strip()
    if mode == "csqaq" and not csqaq_token:
        return False
    if mode == "steamdt" and not steamdt_key:
        return False
    if mode == "hybrid" and not csqaq_token and not steamdt_key:
        return False

    try:
        target = max(100, min(5000, int(settings.get("catalog_target_items", "2000") or 2000)))
    except ValueError:
        target = 2000
    return db.count_items() < target


async def run_sync_now(
    jitter: bool = False,
    enrich_limit: int = 6,
    allow_extend_pages: bool = False,
) -> dict[str, Any]:
    """Run market sync immediately under an async lock, evaluate alerts, and settle due cases."""
    global _sync_in_progress
    async with _get_sync_lock():
        _sync_in_progress = True
        try:
            sync_result = await sync_market_data(
                jitter=jitter,
                enrich_limit=enrich_limit,
                allow_extend_pages=allow_extend_pages,
            )
            events = await evaluate_alerts(bypass_cooldown=False)
            settled = await settle_due_test_cases(verify_live_steam=False)
            sync_result["triggered_alerts"] = len(events)
            sync_result["settled_test_cases"] = len(settled)
            return sync_result
        finally:
            _sync_in_progress = False


async def _autofill_loop() -> None:
    """Gently fetch distinct CS2 batches until local cache reaches target cap or stops growing."""
    global _autofill_running
    _autofill_running = True
    batches_done = 0
    consecutive_failures = 0
    try:
        while needs_autofill() and batches_done < AUTOFILL_MAX_BATCHES_PER_RUN:
            before_cnt = db.count_items()
            res = await run_sync_now(jitter=False, enrich_limit=2, allow_extend_pages=True)
            batches_done += 1

            after_cnt = db.count_items()
            stalled_batch = not res.get("ok") or (res.get("synced_count", 0) == 0 and after_cnt <= before_cnt)
            steamdt_only_capped = res.get("mode") == "steamdt" and after_cnt <= before_cnt
            if stalled_batch or steamdt_only_capped:
                consecutive_failures += 1
                if consecutive_failures >= 2 or steamdt_only_capped:
                    break
            else:
                consecutive_failures = 0

            if not needs_autofill():
                break
            await asyncio.sleep(AUTOFILL_INTERVAL_SEC)
    except asyncio.CancelledError:
        pass
    finally:
        _autofill_running = False


def trigger_autofill_if_needed() -> bool:
    """Schedule background auto-fill task on the running loop if cache is below target."""
    global _autofill_task
    if not needs_autofill():
        return False
    if _autofill_task is not None and not _autofill_task.done():
        return True
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    _autofill_task = loop.create_task(_autofill_loop())
    return True


async def _scheduled_tick() -> None:
    mode = db.get_setting("provider_mode", "demo")
    await run_sync_now(jitter=(mode == "demo"))


def start_scheduler() -> None:
    """Initialize and start the global AsyncIOScheduler."""
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        return

    minutes_raw = db.get_setting("poll_interval_minutes", "15")
    try:
        minutes = max(1, int(minutes_raw))
    except ValueError:
        minutes = 15

    _scheduler = AsyncIOScheduler()
    _scheduler.add_job(
        _scheduled_tick,
        trigger="interval",
        minutes=minutes,
        id=_JOB_ID,
        replace_existing=True,
    )
    _scheduler.start()
    trigger_autofill_if_needed()


def reschedule(minutes: int) -> None:
    """Update polling interval on the active scheduler."""
    if _scheduler is None or not _scheduler.running:
        return
    interval = max(1, int(minutes))
    _scheduler.add_job(
        _scheduled_tick,
        trigger="interval",
        minutes=interval,
        id=_JOB_ID,
        replace_existing=True,
    )


def shutdown_scheduler() -> None:
    """Stop the background scheduler and cancel any pending auto-fill task cleanly."""
    global _scheduler, _autofill_task, _autofill_running, _sync_in_progress
    if _autofill_task is not None and not _autofill_task.done():
        _autofill_task.cancel()
    _autofill_task = None
    _autofill_running = False
    _sync_in_progress = False
    if _scheduler is not None:
        if _scheduler.running:
            _scheduler.shutdown(wait=False)
        _scheduler = None
