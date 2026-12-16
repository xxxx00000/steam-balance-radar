"""FastAPI application entrypoint for Steam Balance Radar."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import db
from app.api import alerts, backtest, holdings, market, settings
from app.config import STATIC_DIR
from app.providers.manager import ensure_seeded_demo
from app.services import scheduler


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    await ensure_seeded_demo()
    scheduler.start_scheduler()
    try:
        yield
    finally:
        scheduler.shutdown_scheduler()


app = FastAPI(
    title="Steam Balance Radar",
    description="CS2 倒余额/挂刀行情监控、趋势选品评分与冷却记账本地雷达",
    version="1.0.0",
    lifespan=lifespan,
)

app.include_router(market.router)
app.include_router(alerts.router)
app.include_router(backtest.router)
app.include_router(holdings.router)
app.include_router(settings.router)

STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_dashboard() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/health")
def health_check() -> dict[str, object]:
    return {
        "status": "ok",
        "items_count": db.count_items(),
        "provider_mode": db.get_setting("provider_mode", "demo"),
    }
