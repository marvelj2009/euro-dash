"""
Level Detection Engine
Automatically identifies:
  - Previous Day High (PDH) and Previous Day Low (PDL) from H1 data
  - H4 Support / Resistance zones (pivot-based clustering)
  - H1 internal reaction levels (for partial TP decisions)
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import numpy as np
import pandas as pd

from backend.core.config import settings
from backend.mt5.bridge import MT5Bridge

logger = logging.getLogger(__name__)


@dataclass
class Level:
    price: float
    level_type: str        # "PDH" | "PDL" | "H4_RESISTANCE" | "H4_SUPPORT" | "H1_INTERNAL"
    timeframe: str
    detected_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    touches: int = 1
    strength: float = 1.0  # composite score (0-10)

    def __repr__(self):
        return f"<Level {self.level_type} @ {self.price:.5f}>"


@dataclass
class DailyLevels:
    pdh: float
    pdl: float
    date: datetime
    h4_resistance: list[float] = field(default_factory=list)
    h4_support: list[float] = field(default_factory=list)
    h1_internal: list[float] = field(default_factory=list)


class LevelDetector:
    """
    Runs once per day at session open to build the level map.
    Also exposes methods for real-time H4/H1 level queries.
    """

    def __init__(self, bridge: MT5Bridge):
        self.bridge = bridge
        self.symbol = settings.SYMBOL
        self._daily: Optional[DailyLevels] = None

    # ── Public API ──────────────────────────────────────────────────────────

    def run_daily_preparation(self) -> DailyLevels:
        """
        Call this once at the start of each trading day (before London open).
        Returns the full daily level map.
        """
        pdh, pdl = self._detect_pdh_pdl()
        h4_res, h4_sup = self._detect_h4_levels()
        h1_internal = self._detect_h1_internal_levels(pdh, pdl)

        self._daily = DailyLevels(
            pdh=pdh,
            pdl=pdl,
            date=datetime.now(timezone.utc),
            h4_resistance=h4_res,
            h4_support=h4_sup,
            h1_internal=h1_internal,
        )
        logger.info(
            "Daily levels prepared | PDH=%.5f PDL=%.5f | H4_Res=%s | H4_Sup=%s | H1_Int=%s",
            pdh, pdl, [f"{p:.5f}" for p in h4_res],
            [f"{p:.5f}" for p in h4_sup],
            [f"{p:.5f}" for p in h1_internal],
        )
        return self._daily

    @property
    def daily(self) -> Optional[DailyLevels]:
        return self._daily

    def get_next_h4_target(self, direction: str, current_price: float) -> Optional[float]:
        """
        Return the nearest H4 level in the direction of trade for TP placement.
        direction: "BUY" → nearest resistance above price
                   "SELL" → nearest support below price
        """
        if self._daily is None:
            return None
        if direction == "BUY":
            candidates = [r for r in self._daily.h4_resistance if r > current_price]
            return min(candidates) if candidates else None
        else:
            candidates = [s for s in self._daily.h4_support if s < current_price]
            return max(candidates) if candidates else None

    def get_nearest_h1_reaction(
        self, direction: str, entry_price: float, h4_target: float
    ) -> Optional[float]:
        """
        Return the strongest H1 internal level between entry and H4 target.
        Used to decide whether to apply partial TP logic.
        """
        if self._daily is None:
            return None
        if direction == "BUY":
            between = [
                l for l in self._daily.h1_internal
                if entry_price < l < h4_target
            ]
        else:
            between = [
                l for l in self._daily.h1_internal
                if h4_target < l < entry_price
            ]
        if not between:
            return None
        # Return the one closest to entry (first reaction)
        return min(between, key=lambda x: abs(x - entry_price))

    # ── PDH / PDL ──────────────────────────────────────────────────────────

    def _detect_pdh_pdl(self) -> tuple[float, float]:
        """
        Previous Day High and Low from H1 data.
        Uses the last completed daily session (yesterday's full candles).
        """
        df = self.bridge.get_ohlcv(self.symbol, "H1", 50)

        # Identify yesterday's date (UTC)
        today = datetime.now(timezone.utc).date()
        yesterday = pd.Timestamp(today, tz="UTC") - pd.Timedelta(days=1)
        yesterday_start = pd.Timestamp(yesterday.date(), tz="UTC")
        yesterday_end = yesterday_start + pd.Timedelta(days=1)

        mask = (df.index >= yesterday_start) & (df.index < yesterday_end)
        prev_day = df[mask]

        if prev_day.empty:
            # Fallback: use last 24 complete H1 bars
            prev_day = df.iloc[-25:-1]
            logger.warning("No exact yesterday bars found; using last 24 H1 bars as fallback.")

        pdh = float(prev_day["high"].max())
        pdl = float(prev_day["low"].min())
        logger.debug("PDH=%.5f PDL=%.5f from %d H1 bars", pdh, pdl, len(prev_day))
        return pdh, pdl

    # ── H4 Support / Resistance ─────────────────────────────────────────────

    def _detect_h4_levels(self) -> tuple[list[float], list[float]]:
        """
        Detect H4 support and resistance zones using swing-high/low method.
        Clusters levels within H4_CLUSTER_PIPS of each other.
        Returns (resistance_list, support_list) sorted by proximity to current price.
        """
        df = self.bridge.get_ohlcv(self.symbol, "H4", settings.H4_LOOKBACK_BARS)
        current_price = float(df["close"].iloc[-1])

        pivot_window = 3   # bars each side to qualify as a swing point

        resistance_prices = []
        support_prices = []

        highs = df["high"].values
        lows  = df["low"].values

        for i in range(pivot_window, len(df) - pivot_window):
            # Swing High
            if all(highs[i] >= highs[i - j] for j in range(1, pivot_window + 1)) and \
               all(highs[i] >= highs[i + j] for j in range(1, pivot_window + 1)):
                resistance_prices.append(highs[i])

            # Swing Low
            if all(lows[i] <= lows[i - j] for j in range(1, pivot_window + 1)) and \
               all(lows[i] <= lows[i + j] for j in range(1, pivot_window + 1)):
                support_prices.append(lows[i])

        cluster_threshold = settings.H4_CLUSTER_PIPS * 0.0001

        resistance = self._cluster_levels(resistance_prices, cluster_threshold)
        support    = self._cluster_levels(support_prices,    cluster_threshold)

        # Sort by distance from current price (nearest first)
        resistance.sort(key=lambda x: abs(x - current_price))
        support.sort(   key=lambda x: abs(x - current_price))

        return resistance, support

    # ── H1 Internal Levels ──────────────────────────────────────────────────

    def _detect_h1_internal_levels(
        self, pdh: float, pdl: float
    ) -> list[float]:
        """
        Detect significant H1 internal swing levels between PDL and PDH.
        These become candidate partial TP zones.
        """
        df = self.bridge.get_ohlcv(self.symbol, "H1", settings.H1_LOOKBACK_BARS)

        pivot_window = 2
        levels = []
        highs = df["high"].values
        lows  = df["low"].values

        for i in range(pivot_window, len(df) - pivot_window):
            # H1 swing high (inside PDH/PDL range)
            if all(highs[i] >= highs[i - j] for j in range(1, pivot_window + 1)) and \
               all(highs[i] >= highs[i + j] for j in range(1, pivot_window + 1)):
                if pdl < highs[i] < pdh:
                    levels.append(highs[i])

            # H1 swing low (inside PDH/PDL range)
            if all(lows[i] <= lows[i - j] for j in range(1, pivot_window + 1)) and \
               all(lows[i] <= lows[i + j] for j in range(1, pivot_window + 1)):
                if pdl < lows[i] < pdh:
                    levels.append(lows[i])

        cluster_threshold = 5 * 0.0001  # 5-pip clusters for H1
        return self._cluster_levels(levels, cluster_threshold)

    # ── Helpers ─────────────────────────────────────────────────────────────

    @staticmethod
    def _cluster_levels(prices: list[float], threshold: float) -> list[float]:
        """
        Merge nearby price levels into single representative levels.
        Uses a simple single-linkage clustering approach.
        """
        if not prices:
            return []
        prices_sorted = sorted(set(prices))
        clusters: list[list[float]] = []
        current_cluster = [prices_sorted[0]]

        for price in prices_sorted[1:]:
            if price - current_cluster[-1] <= threshold:
                current_cluster.append(price)
            else:
                clusters.append(current_cluster)
                current_cluster = [price]
        clusters.append(current_cluster)

        # Representative = mean of cluster
        return [round(float(np.mean(c)), 5) for c in clusters]
