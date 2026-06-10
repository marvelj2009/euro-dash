"""
Main Bot Orchestrator
The central monitoring loop that ties all components together.
Runs continuously, feeding candles to the signal engine.
"""
import asyncio
import logging
import time
from datetime import datetime, timezone

from backend.core.config import settings
from backend.mt5.bridge import bridge
from backend.signals.level_detector import LevelDetector
from backend.signals.signal_engine import SignalEngine
from backend.risk.risk_engine import RiskEngine
from backend.trade.trade_manager import TradeManager

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 30   # check every 30 seconds; only act on new closed candle


class BotOrchestrator:

    def __init__(self):
        self.bridge        = bridge
        self.level_detector = LevelDetector(self.bridge)
        self.risk_engine   = RiskEngine(self.bridge)
        self.trade_manager = TradeManager(self.bridge, self.risk_engine)
        self.signal_engine: SignalEngine | None = None
        self._last_candle_time: datetime | None = None
        self._last_preparation_date: datetime | None = None
        self._running = False

    # ── Startup ─────────────────────────────────────────────────────────────

    def start(self, account: str | None = None):
        logger.info("=== EURUSD Bot starting ===")
        if not self.bridge.connect(account):
            raise RuntimeError("Failed to connect to MT5. Check credentials.")
        self._run_daily_preparation()
        self._running = True
        self._loop()

    def stop(self):
        self._running = False
        self.bridge.disconnect()
        logger.info("=== EURUSD Bot stopped ===")

    # ── Daily Preparation ────────────────────────────────────────────────────

    def _run_daily_preparation(self):
        """Detect all levels and initialise the signal engine for today."""
        daily = self.level_detector.run_daily_preparation()
        if self.signal_engine is None:
            self.signal_engine = SignalEngine(daily)
        else:
            self.signal_engine.reset_daily(daily)
        self._last_preparation_date = datetime.now(timezone.utc).date()
        logger.info(
            "Day prepared — PDH=%.5f PDL=%.5f",
            daily.pdh, daily.pdl,
        )

    def _check_new_day(self):
        """Re-run preparation if a new UTC trading day has started."""
        today = datetime.now(timezone.utc).date()
        if self._last_preparation_date != today:
            logger.info("New trading day detected. Running daily preparation.")
            self._run_daily_preparation()

    # ── Main Loop ────────────────────────────────────────────────────────────

    def _loop(self):
        logger.info("Monitoring loop started. Poll interval = %ds", POLL_INTERVAL_SECONDS)
        while self._running:
            try:
                self._tick()
            except KeyboardInterrupt:
                logger.info("Interrupt received. Stopping.")
                break
            except Exception as e:
                logger.exception("Unhandled error in monitoring loop: %s", e)

            time.sleep(POLL_INTERVAL_SECONDS)

    def _tick(self):
        """One monitoring iteration."""
        self._check_new_day()

        # Fetch latest M5 candles
        df = self.bridge.get_ohlcv(settings.SYMBOL, "M5", 3)
        # Use the second-to-last bar (latest fully closed M5 candle)
        closed_candle = df.iloc[-2]
        candle_time   = df.index[-2]

        # Only process each candle once
        if self._last_candle_time == candle_time:
            return
        self._last_candle_time = candle_time

        logger.debug(
            "New M5 candle: %s O=%.5f H=%.5f L=%.5f C=%.5f",
            candle_time,
            closed_candle["open"],
            closed_candle["high"],
            closed_candle["low"],
            closed_candle["close"],
        )

        # ── Signal processing ───────────────────────────────────────────────
        if not self.trade_manager.has_open_trade():
            signal = self.signal_engine.process_candle(closed_candle)
            if signal is not None:
                self._handle_signal(signal, closed_candle)

        # ── Trade management ────────────────────────────────────────────────
        self.trade_manager.monitor_trades()

    # ── Signal Handling ──────────────────────────────────────────────────────

    def _handle_signal(self, signal, closed_candle):
        """Build trade parameters and execute."""
        current_price = closed_candle["close"]

        # Get H4 target
        h4_target = self.level_detector.get_next_h4_target(
            signal.signal_type.value, current_price
        )
        if h4_target is None:
            logger.warning("No H4 target found for %s — trade skipped.", signal.signal_type)
            return

        # Check H1 partial level
        h1_partial = self.level_detector.get_nearest_h1_reaction(
            signal.signal_type.value, current_price, h4_target
        )

        # Calculate parameters
        params = self.risk_engine.calculate_trade(
            direction=signal.signal_type.value,
            entry_price=current_price,
            h4_target=h4_target,
            h1_partial_level=h1_partial,
        )

        # Minimum RR filter: require at least 1:1.5
        if params.rr_ratio < 1.5:
            logger.info(
                "RR too low (%.2f) — trade skipped. Minimum required: 1.5",
                params.rr_ratio,
            )
            return

        trade = self.trade_manager.execute_signal(signal, params)
        if trade:
            logger.info("Trade executed: ticket=%d", trade.ticket)

    # ── Public Status ────────────────────────────────────────────────────────

    def status(self) -> dict:
        account = self.bridge.get_account_info()
        daily   = self.level_detector.daily
        return {
            "account":       account,
            "pdh":           daily.pdh if daily else None,
            "pdl":           daily.pdl if daily else None,
            "h4_resistance": daily.h4_resistance if daily else [],
            "h4_support":    daily.h4_support if daily else [],
            "signal_state":  self.signal_engine.state if self.signal_engine else "NOT_READY",
            "active_trades": len(self.trade_manager.active_trades),
            "open_positions": self.bridge.get_open_positions(settings.SYMBOL),
        }
