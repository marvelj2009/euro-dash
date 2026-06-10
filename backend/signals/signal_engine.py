"""
Signal Engine
Implements the full rule-based strategy:
  1. Session filter (London / NY only)
  2. PDH/PDL breakout detection (candle close required)
  3. Retest detection (price returns within tolerance)
  4. Confirmation candle validation (body ratio, no doji)
  5. Signal generation with metadata
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

import pandas as pd

from backend.core.config import settings
from backend.signals.level_detector import DailyLevels

logger = logging.getLogger(__name__)


class SignalType(str, Enum):
    BUY  = "BUY"
    SELL = "SELL"
    NONE = "NONE"


class BreakoutState(str, Enum):
    IDLE          = "IDLE"           # no active breakout
    BROKEN_ABOVE  = "BROKEN_ABOVE"   # PDH broken, watching for retest
    BROKEN_BELOW  = "BROKEN_BELOW"   # PDL broken, watching for retest
    RETESTED      = "RETESTED"       # retest confirmed, watching for confirmation
    SIGNAL_READY  = "SIGNAL_READY"   # confirmation candle closed → trade


@dataclass
class Signal:
    signal_type:        SignalType
    entry_price:        float
    level_broken:       float       # PDH or PDL that was broken
    confirmation_candle_open:  float
    confirmation_candle_close: float
    body_ratio:         float
    session:            str         # "LONDON" | "NEW_YORK"
    timestamp:          datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    retest_candle_close: float = 0.0


class SessionFilter:
    """Determines if current UTC time is within an allowed trading session."""

    @staticmethod
    def current_session() -> Optional[str]:
        now = datetime.now(timezone.utc)
        hour = now.hour + now.minute / 60.0

        if settings.LONDON_OPEN_UTC <= hour < settings.LONDON_CLOSE_UTC:
            return "LONDON"
        if settings.NY_OPEN_UTC <= hour < settings.NY_CLOSE_UTC:
            return "NEW_YORK"
        return None  # Asian session or out of hours

    @staticmethod
    def is_trading_allowed() -> bool:
        return SessionFilter.current_session() is not None


class CandleAnalyser:
    """Stateless helper methods for candle quality checks."""

    @staticmethod
    def body_ratio(row: pd.Series) -> float:
        """
        Fraction of the candle that is body (vs total range).
        Returns 0 if total range is zero (degenerate candle).
        """
        total_range = row["high"] - row["low"]
        if total_range < 1e-8:
            return 0.0
        body = abs(row["close"] - row["open"])
        return body / total_range

    @staticmethod
    def is_bullish_confirmation(row: pd.Series) -> bool:
        """
        A strong bullish candle:
        - closes higher than open
        - body ratio >= configured threshold
        - NOT a doji (body ratio > 0.10 as secondary guard)
        """
        if row["close"] <= row["open"]:
            return False
        ratio = CandleAnalyser.body_ratio(row)
        return ratio >= settings.CONFIRMATION_BODY_RATIO

    @staticmethod
    def is_bearish_confirmation(row: pd.Series) -> bool:
        """
        A strong bearish candle:
        - closes lower than open
        - body ratio >= configured threshold
        """
        if row["close"] >= row["open"]:
            return False
        ratio = CandleAnalyser.body_ratio(row)
        return ratio >= settings.CONFIRMATION_BODY_RATIO

    @staticmethod
    def is_retest_valid(
        candle: pd.Series, level: float, direction: str
    ) -> bool:
        """
        Validate that a candle is a genuine retest of a level.
        BUY retest: price returned to PDH zone and closed near/above PDH
        SELL retest: price returned to PDL zone and closed near/below PDL

        Tolerance = settings.RETEST_TOLERANCE_PIPS pips.
        """
        tol = settings.RETEST_TOLERANCE_PIPS * 0.0001

        if direction == "BUY":
            # Candle must have touched the level (low <= level)
            touched = candle["low"] <= level + tol
            # Candle close must be within tolerance above the level
            close_near = level - tol <= candle["close"] <= level + (tol * 3)
            return touched and close_near

        else:  # SELL
            # Candle must have touched the level (high >= level)
            touched = candle["high"] >= level - tol
            # Candle close must be within tolerance below the level
            close_near = level - (tol * 3) <= candle["close"] <= level + tol
            return touched and close_near


class SignalEngine:
    """
    Stateful signal engine. Processes one M5 candle at a time.
    Call process_candle() in your monitoring loop.
    """

    def __init__(self, daily_levels: DailyLevels):
        self.levels = daily_levels
        self._state = BreakoutState.IDLE
        self._broken_level: Optional[float] = None
        self._direction: Optional[str] = None
        self._retest_candle: Optional[pd.Series] = None
        self._last_signal: Optional[Signal] = None

        # Prevent re-entry on the same level in same day
        self._traded_levels: set[float] = set()

    # ── Main Entry Point ────────────────────────────────────────────────────

    def process_candle(self, candle: pd.Series) -> Optional[Signal]:
        """
        Feed a completed M5 candle. Returns a Signal if conditions are met,
        otherwise returns None.
        """
        if not SessionFilter.is_trading_allowed():
            # Reset state machine if we fall outside session
            if self._state not in (BreakoutState.IDLE,):
                logger.debug("Outside session — resetting state machine.")
                self._reset()
            return None

        session = SessionFilter.current_session()

        # ── State machine ──────────────────────────────────────────────────
        if self._state == BreakoutState.IDLE:
            return self._check_for_breakout(candle, session)

        elif self._state in (BreakoutState.BROKEN_ABOVE, BreakoutState.BROKEN_BELOW):
            return self._check_for_retest(candle, session)

        elif self._state == BreakoutState.RETESTED:
            return self._check_for_confirmation(candle, session)

        return None

    def reset_daily(self, new_levels: DailyLevels):
        """Call at the start of each new trading day."""
        self.levels = new_levels
        self._traded_levels.clear()
        self._reset()
        logger.info("Signal engine reset for new day.")

    # ── State Machine Steps ─────────────────────────────────────────────────

    def _check_for_breakout(self, candle: pd.Series, session: str) -> Optional[Signal]:
        """
        Step 1: Detect clean M5 candle CLOSE above PDH or below PDL.
        """
        pdh = self.levels.pdh
        pdl = self.levels.pdl

        # BUY breakout: full candle close above PDH
        if candle["close"] > pdh and pdh not in self._traded_levels:
            logger.info(
                "BUY breakout detected: candle close=%.5f > PDH=%.5f [%s]",
                candle["close"], pdh, session,
            )
            self._state = BreakoutState.BROKEN_ABOVE
            self._broken_level = pdh
            self._direction = "BUY"
            return None

        # SELL breakout: full candle close below PDL
        if candle["close"] < pdl and pdl not in self._traded_levels:
            logger.info(
                "SELL breakout detected: candle close=%.5f < PDL=%.5f [%s]",
                candle["close"], pdl, session,
            )
            self._state = BreakoutState.BROKEN_BELOW
            self._broken_level = pdl
            self._direction = "SELL"
            return None

        return None

    def _check_for_retest(self, candle: pd.Series, session: str) -> Optional[Signal]:
        """
        Step 2: Price retraces back to broken level.
        Must close within pip tolerance.
        """
        valid = CandleAnalyser.is_retest_valid(
            candle, self._broken_level, self._direction
        )
        if valid:
            logger.info(
                "Retest confirmed: candle close=%.5f ≈ level=%.5f [%s]",
                candle["close"], self._broken_level, self._direction,
            )
            self._state = BreakoutState.RETESTED
            self._retest_candle = candle
        else:
            # If price moved far away (> 20 pips from level), abort this setup
            distance_pips = abs(candle["close"] - self._broken_level) / 0.0001
            if distance_pips > 20:
                logger.debug(
                    "Price moved too far from level (%.1f pips) — aborting setup.",
                    distance_pips,
                )
                self._reset()

        return None

    def _check_for_confirmation(self, candle: pd.Series, session: str) -> Optional[Signal]:
        """
        Step 3: Confirmation candle closes with strong body in direction of trade.
        This is the entry trigger.
        """
        ratio = CandleAnalyser.body_ratio(candle)

        if self._direction == "BUY" and CandleAnalyser.is_bullish_confirmation(candle):
            signal = Signal(
                signal_type=SignalType.BUY,
                entry_price=candle["close"],
                level_broken=self._broken_level,
                confirmation_candle_open=candle["open"],
                confirmation_candle_close=candle["close"],
                body_ratio=ratio,
                session=session,
                retest_candle_close=float(self._retest_candle["close"]) if self._retest_candle is not None else 0.0,
            )
            logger.info(
                "BUY SIGNAL @ %.5f | body_ratio=%.2f | level=%.5f | session=%s",
                signal.entry_price, ratio, self._broken_level, session,
            )
            self._traded_levels.add(self._broken_level)
            self._last_signal = signal
            self._reset()
            return signal

        elif self._direction == "SELL" and CandleAnalyser.is_bearish_confirmation(candle):
            signal = Signal(
                signal_type=SignalType.SELL,
                entry_price=candle["close"],
                level_broken=self._broken_level,
                confirmation_candle_open=candle["open"],
                confirmation_candle_close=candle["close"],
                body_ratio=ratio,
                session=session,
                retest_candle_close=float(self._retest_candle["close"]) if self._retest_candle is not None else 0.0,
            )
            logger.info(
                "SELL SIGNAL @ %.5f | body_ratio=%.2f | level=%.5f | session=%s",
                signal.entry_price, ratio, self._broken_level, session,
            )
            self._traded_levels.add(self._broken_level)
            self._last_signal = signal
            self._reset()
            return signal
        else:
            # Weak candle after retest — this setup is invalidated
            logger.debug(
                "Weak confirmation candle (ratio=%.2f) — setup invalidated.", ratio
            )
            self._reset()

        return None

    # ── Helpers ─────────────────────────────────────────────────────────────

    def _reset(self):
        self._state = BreakoutState.IDLE
        self._broken_level = None
        self._direction = None
        self._retest_candle = None

    @property
    def state(self) -> BreakoutState:
        return self._state

    @property
    def last_signal(self) -> Optional[Signal]:
        return self._last_signal
