"""Background APScheduler management for periodic sync and alert evaluation."""

from __future__ import annotations

from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app import db
from app.providers.manager import sync_market_data
from app.services.backtest import settle_due_test_cases
from app.services.notifier import evaluate_alerts

_scheduler: AsyncIOScheduler | None = None
_JOB_ID = "market_sync_job"


async def run_sync_now(jitter: bool = False) -> dict[str, Any]:
    """Run market sync immediately, evaluate alert rules, and settle due 7-day test cases."""
    sync_result = await sync_market_data(jitter=jitter)
    events = await evaluate_alerts(bypass_cooldown=False)
    settled = await settle_due_test_cases(verify_live_steam=False)
    sync_result["triggered_alerts"] = len(events)
    sync_result["settled_test_cases"] = len(settled)
    return sync_result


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
    """Stop the background scheduler cleanly."""
    global _scheduler
    if _scheduler is not None:
        if _scheduler.running:
            _scheduler.shutdown(wait=False)
        _scheduler = None
