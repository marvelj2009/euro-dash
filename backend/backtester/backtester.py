"""
Backtesting Framework
Replays historical OHLCV data through the full strategy engine.
Produces trade-by-trade results and aggregate statistics.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

import pandas as pd
import numpy as np

from backend.core.config import settings
from backend.signals.level_detector import DailyLevels, LevelDetector
from backend.signals.signal_engine import SignalEngine, Signal, SessionFilter
from backend.risk.risk_engine import RiskEngine

logger = logging.getLogger(__name__)

PIP_SIZE = 0.0001


@dataclass
class BacktestTrade:
    signal:         Signal
    entry_price:    float
    stop_loss:      float
    take_profit:    float
    partial_tp:     Optional[float]
    lot_size:       float
    sl_pips:        float
    tp_pips:        float
    rr_ratio:       float
    close_price:    float = 0.0
    close_time:     Optional[datetime] = None
    outcome:        str = "PENDING"      # WIN | LOSS | BREAKEVEN
    pnl_pips:       float = 0.0
    partial_hit:    bool = False


@dataclass
class BacktestResult:
    from_date:      datetime
    to_date:        datetime
    trades:         list[BacktestTrade] = field(default_factory=list)

    @property
    def total(self):     return len(self.trades)
    @property
    def wins(self):      return sum(1 for t in self.trades if t.outcome == "WIN")
    @property
    def losses(self):    return sum(1 for t in self.trades if t.outcome == "LOSS")
    @property
    def breakevens(self):return sum(1 for t in self.trades if t.outcome == "BREAKEVEN")
    @property
    def win_rate(self):
        return round(100 * self.wins / self.total, 2) if self.total else 0.0
    @property
    def avg_rr(self):
        rrs = [t.rr_ratio for t in self.trades]
        return round(np.mean(rrs), 2) if rrs else 0.0
    @property
    def total_pips(self):
        return round(sum(t.pnl_pips for t in self.trades), 1)
    @property
    def profit_factor(self):
        gross_win  = sum(t.pnl_pips for t in self.trades if t.pnl_pips > 0)
        gross_loss = abs(sum(t.pnl_pips for t in self.trades if t.pnl_pips < 0))
        return round(gross_win / gross_loss, 2) if gross_loss else 0.0
    @property
    def london_trades(self):
        return [t for t in self.trades if t.signal.session == "LONDON"]
    @property
    def ny_trades(self):
        return [t for t in self.trades if t.signal.session == "NEW_YORK"]

    def summary(self) -> dict:
        return {
            "period":       f"{self.from_date.date()} → {self.to_date.date()}",
            "total_trades": self.total,
            "wins":         self.wins,
            "losses":       self.losses,
            "breakevens":   self.breakevens,
            "win_rate":     f"{self.win_rate}%",
            "avg_rr":       f"1:{self.avg_rr}",
            "total_pips":   self.total_pips,
            "profit_factor":self.profit_factor,
            "london": {
                "trades":   len(self.london_trades),
                "wins":     sum(1 for t in self.london_trades if t.outcome == "WIN"),
            },
            "new_york": {
                "trades":   len(self.ny_trades),
                "wins":     sum(1 for t in self.ny_trades if t.outcome == "WIN"),
            },
        }


class Backtester:
    """
    Walks through historical data day by day.
    For each day:
      1. Builds PDH/PDL from the prior day's H1 bars
      2. Computes H4 S/R and H1 internal levels from historical H4/H1 data
      3. Feeds M5 bars through the signal engine (London + NY session only)
      4. Simulates trade outcomes against subsequent M5 price action
    """

    def __init__(
        self,
        m5_data:  pd.DataFrame,
        h1_data:  pd.DataFrame,
        h4_data:  pd.DataFrame,
        initial_balance: float = 10_000.0,
    ):
        """
        Parameters
        ----------
        m5_data  : Full historical M5 OHLCV DataFrame (index = datetime UTC)
        h1_data  : Full historical H1 OHLCV DataFrame
        h4_data  : Full historical H4 OHLCV DataFrame
        """
        self.m5  = m5_data.copy()
        self.h1  = h1_data.copy()
        self.h4  = h4_data.copy()
        self.balance  = initial_balance
        self._result: Optional[BacktestResult] = None

    def run(self, from_date: datetime, to_date: datetime) -> BacktestResult:
        result = BacktestResult(from_date=from_date, to_date=to_date)

        trading_days = pd.date_range(from_date, to_date, freq="B", tz="UTC")

        for day in trading_days:
            day_trades = self._run_day(day, result)
            for t in day_trades:
                result.trades.append(t)
                # Update running balance
                pip_pnl = t.pnl_pips
                self.balance += pip_pnl * (settings.PIP_VALUE * t.lot_size)

        self._result = result
        logger.info("Backtest complete: %s", result.summary())
        return result

    # ── Day simulation ──────────────────────────────────────────────────────

    def _run_day(self, day: pd.Timestamp, result: BacktestResult) -> list[BacktestTrade]:
        trades_today: list[BacktestTrade] = []

        # Build daily levels from data available before this day
        daily = self._build_daily_levels(day)
        if daily is None:
            return []

        signal_engine = SignalEngine(daily)

        # Get today's M5 bars (session hours only)
        day_m5 = self._session_bars(self.m5, day)
        if day_m5.empty:
            return []

        active_trade: Optional[BacktestTrade] = None

        for i in range(1, len(day_m5)):
            closed_bar = day_m5.iloc[i - 1]

            # Monitor active trade first
            if active_trade is not None and active_trade.outcome == "PENDING":
                self._simulate_trade(active_trade, day_m5.iloc[i])
                if active_trade.outcome != "PENDING":
                    active_trade = None
                continue

            if active_trade is None:
                signal = signal_engine.process_candle(closed_bar)
                if signal is not None:
                    trade = self._build_backtest_trade(signal, closed_bar)
                    if trade is not None:
                        active_trade = trade
                        trades_today.append(trade)

        # If trade still open at day end, mark as incomplete (exclude)
        if active_trade and active_trade.outcome == "PENDING":
            active_trade.outcome = "OPEN_EOD"

        return [t for t in trades_today if t.outcome not in ("PENDING", "OPEN_EOD")]

    def _build_daily_levels(self, day: pd.Timestamp) -> Optional[DailyLevels]:
        """Build level map using only data available before 'day'."""
        prev_day_start = day - timedelta(days=1)
        prev_day_end   = day

        h1_prev = self.h1[(self.h1.index >= prev_day_start) & (self.h1.index < prev_day_end)]
        if h1_prev.empty:
            return None

        pdh = float(h1_prev["high"].max())
        pdl = float(h1_prev["low"].min())

        h4_hist  = self.h4[self.h4.index < day].tail(settings.H4_LOOKBACK_BARS)
        h1_hist  = self.h1[self.h1.index < day].tail(settings.H1_LOOKBACK_BARS)

        h4_res, h4_sup = self._compute_h4_levels(h4_hist)
        h1_int = self._compute_h1_internal(h1_hist, pdh, pdl)

        return DailyLevels(
            pdh=pdh, pdl=pdl, date=day,
            h4_resistance=h4_res, h4_support=h4_sup, h1_internal=h1_int,
        )

    # ── Trade simulation ────────────────────────────────────────────────────

    def _build_backtest_trade(
        self, signal: Signal, entry_bar: pd.Series
    ) -> Optional[BacktestTrade]:
        """Build TradeParameters equivalent for backtest."""
        direction = signal.signal_type.value
        entry     = signal.entry_price
        sl_offset = settings.STOP_LOSS_PIPS * PIP_SIZE

        sl = entry - sl_offset if direction == "BUY" else entry + sl_offset

        # Simplified TP: use nearest H4 level
        daily = None  # will pick from signal context
        # For simplicity in backtest: use 2:1 RR as fallback TP
        tp_offset = settings.STOP_LOSS_PIPS * 2.0 * PIP_SIZE
        tp = entry + tp_offset if direction == "BUY" else entry - tp_offset

        # Dynamic lot based on balance at time of trade
        risk_usd = self.balance * (settings.RISK_PERCENT / 100.0)
        lot = round(risk_usd / (settings.STOP_LOSS_PIPS * settings.PIP_VALUE), 2)
        lot = max(settings.MIN_LOT, min(settings.MAX_LOT, lot))

        tp_pips = abs(tp - entry) / PIP_SIZE
        rr      = round(tp_pips / settings.STOP_LOSS_PIPS, 2)

        if rr < 1.5:
            return None

        return BacktestTrade(
            signal=signal,
            entry_price=entry,
            stop_loss=sl,
            take_profit=tp,
            partial_tp=None,
            lot_size=lot,
            sl_pips=settings.STOP_LOSS_PIPS,
            tp_pips=round(tp_pips, 1),
            rr_ratio=rr,
        )

    def _simulate_trade(self, trade: BacktestTrade, bar: pd.Series):
        """Check if bar hits SL or TP."""
        direction = trade.signal.signal_type.value

        if direction == "BUY":
            if bar["low"] <= trade.stop_loss:
                trade.close_price = trade.stop_loss
                trade.pnl_pips    = -trade.sl_pips
                trade.outcome     = "LOSS"
            elif bar["high"] >= trade.take_profit:
                trade.close_price = trade.take_profit
                trade.pnl_pips    = trade.tp_pips
                trade.outcome     = "WIN"
        else:  # SELL
            if bar["high"] >= trade.stop_loss:
                trade.close_price = trade.stop_loss
                trade.pnl_pips    = -trade.sl_pips
                trade.outcome     = "LOSS"
            elif bar["low"] <= trade.take_profit:
                trade.close_price = trade.take_profit
                trade.pnl_pips    = trade.tp_pips
                trade.outcome     = "WIN"

        if trade.outcome != "PENDING":
            trade.close_time = bar.name if hasattr(bar, "name") else datetime.now(timezone.utc)

    # ── Level calculation helpers ────────────────────────────────────────────

    @staticmethod
    def _compute_h4_levels(df: pd.DataFrame) -> tuple[list[float], list[float]]:
        if df.empty:
            return [], []
        pw = 3
        resistance, support = [], []
        highs, lows = df["high"].values, df["low"].values
        for i in range(pw, len(df) - pw):
            if all(highs[i] >= highs[i-j] for j in range(1, pw+1)) and \
               all(highs[i] >= highs[i+j] for j in range(1, pw+1)):
                resistance.append(highs[i])
            if all(lows[i] <= lows[i-j] for j in range(1, pw+1)) and \
               all(lows[i] <= lows[i+j] for j in range(1, pw+1)):
                support.append(lows[i])
        cluster = settings.H4_CLUSTER_PIPS * PIP_SIZE
        return (
            Backtester._cluster(resistance, cluster),
            Backtester._cluster(support, cluster),
        )

    @staticmethod
    def _compute_h1_internal(df: pd.DataFrame, pdh: float, pdl: float) -> list[float]:
        if df.empty:
            return []
        pw = 2
        levels = []
        highs, lows = df["high"].values, df["low"].values
        for i in range(pw, len(df) - pw):
            if all(highs[i] >= highs[i-j] for j in range(1, pw+1)) and \
               all(highs[i] >= highs[i+j] for j in range(1, pw+1)) and pdl < highs[i] < pdh:
                levels.append(highs[i])
            if all(lows[i] <= lows[i-j] for j in range(1, pw+1)) and \
               all(lows[i] <= lows[i+j] for j in range(1, pw+1)) and pdl < lows[i] < pdh:
                levels.append(lows[i])
        return Backtester._cluster(levels, 5 * PIP_SIZE)

    @staticmethod
    def _cluster(prices: list[float], threshold: float) -> list[float]:
        if not prices:
            return []
        s = sorted(set(prices))
        clusters, cur = [], [s[0]]
        for p in s[1:]:
            if p - cur[-1] <= threshold:
                cur.append(p)
            else:
                clusters.append(cur)
                cur = [p]
        clusters.append(cur)
        return [round(float(np.mean(c)), 5) for c in clusters]

    @staticmethod
    def _session_bars(df: pd.DataFrame, day: pd.Timestamp) -> pd.DataFrame:
        """Return M5 bars for London + NY sessions on the given day."""
        day_start = day.replace(hour=settings.LONDON_OPEN_UTC, minute=0, second=0)
        day_end   = day.replace(hour=settings.NY_CLOSE_UTC, minute=0, second=0)
        return df[(df.index >= day_start) & (df.index <= day_end)]
