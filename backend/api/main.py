"""
FastAPI Application
REST + WebSocket API for the dashboard.
"""
import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware

from backend.core.config import settings
from backend.core.orchestrator import BotOrchestrator

logger = logging.getLogger(__name__)

# ── Bot singleton (shared across requests) ────────────────────────────────────
bot = BotOrchestrator()
connected_ws_clients: list[WebSocket] = []


# ── App factory ───────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: connect MT5 in background thread
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, lambda: bot.bridge.connect())
    await loop.run_in_executor(None, bot._run_daily_preparation)
    logger.info("Bot initialised.")

    # Start background monitoring loop
    asyncio.create_task(monitoring_loop())

    yield

    # Shutdown
    bot.bridge.disconnect()
    logger.info("Bot disconnected.")


app = FastAPI(
    title="EURUSD Trading Bot API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Background monitoring task ────────────────────────────────────────────────

async def monitoring_loop():
    """Runs the bot tick every 30 seconds and broadcasts status to WS clients."""
    loop = asyncio.get_event_loop()
    while True:
        try:
            await loop.run_in_executor(None, bot._tick)
            status = await loop.run_in_executor(None, bot.status)
            await broadcast(status)
        except Exception as e:
            logger.exception("Monitoring loop error: %s", e)
        await asyncio.sleep(30)


async def broadcast(data: Any):
    """Send status update to all connected WebSocket clients."""
    if not connected_ws_clients:
        return
    payload = json.dumps(data, default=str)
    disconnected = []
    for ws in connected_ws_clients:
        try:
            await ws.send_text(payload)
        except Exception:
            disconnected.append(ws)
    for ws in disconnected:
        connected_ws_clients.remove(ws)


# ── REST Endpoints ────────────────────────────────────────────────────────────

@app.get("/api/status")
async def get_status():
    """Current bot status: account, levels, signal state, open trades."""
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, bot.status)


@app.get("/api/account")
async def get_account():
    """Live account information from MT5."""
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, bot.bridge.get_account_info)


@app.get("/api/levels")
async def get_levels():
    """Today's key price levels."""
    daily = bot.level_detector.daily
    if not daily:
        raise HTTPException(404, "Daily levels not yet calculated.")
    return {
        "pdh":           daily.pdh,
        "pdl":           daily.pdl,
        "h4_resistance": daily.h4_resistance,
        "h4_support":    daily.h4_support,
        "h1_internal":   daily.h1_internal,
        "date":          daily.date,
    }


@app.get("/api/positions")
async def get_positions():
    """All open EURUSD positions."""
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(
        None, lambda: bot.bridge.get_open_positions(settings.SYMBOL)
    )


@app.get("/api/ohlcv/{timeframe}")
async def get_ohlcv(timeframe: str, count: int = 200):
    """
    Fetch OHLCV candles for charting.
    timeframe: M5 | H1 | H4
    """
    valid = {"M5", "H1", "H4"}
    if timeframe not in valid:
        raise HTTPException(400, f"timeframe must be one of {valid}")
    loop = asyncio.get_event_loop()
    df = await loop.run_in_executor(
        None, lambda: bot.bridge.get_ohlcv(settings.SYMBOL, timeframe, count)
    )
    df = df.reset_index()
    df["time"] = df["time"].astype(str)
    return df.to_dict(orient="records")


@app.post("/api/preparation/run")
async def run_daily_preparation():
    """Manually trigger daily level preparation."""
    loop = asyncio.get_event_loop()
    daily = await loop.run_in_executor(None, bot.level_detector.run_daily_preparation)
    return {
        "pdh": daily.pdh,
        "pdl": daily.pdl,
        "h4_resistance": daily.h4_resistance,
        "h4_support":    daily.h4_support,
    }


@app.get("/api/config")
async def get_config():
    """Return non-sensitive configuration values."""
    return {
        "symbol":           settings.SYMBOL,
        "risk_percent":     settings.RISK_PERCENT,
        "stop_loss_pips":   settings.STOP_LOSS_PIPS,
        "retest_tolerance": settings.RETEST_TOLERANCE_PIPS,
        "confirmation_body_ratio": settings.CONFIRMATION_BODY_RATIO,
        "partial_tp_ratio": settings.PARTIAL_TP_RATIO,
        "london_open_utc":  settings.LONDON_OPEN_UTC,
        "ny_close_utc":     settings.NY_CLOSE_UTC,
        "active_account":   settings.ACTIVE_ACCOUNT,
    }


# ── WebSocket ─────────────────────────────────────────────────────────────────

@app.websocket("/ws/live")
async def websocket_live(websocket: WebSocket):
    """
    Real-time feed. Client receives status updates every ~30 seconds
    and immediately on trade events.
    """
    await websocket.accept()
    connected_ws_clients.append(websocket)
    logger.info("WS client connected. Total: %d", len(connected_ws_clients))
    try:
        while True:
            # Keep connection alive; actual data is pushed by monitoring_loop
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        if websocket in connected_ws_clients:
            connected_ws_clients.remove(websocket)
        logger.info("WS client disconnected. Total: %d", len(connected_ws_clients))
