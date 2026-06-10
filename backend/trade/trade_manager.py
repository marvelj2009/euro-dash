"""
Trade Manager
Orchestrates the full trade lifecycle:
  1. Execute entry order
  2. Monitor partial TP level → close partial lots, move to breakeven
  3. Monitor main TP / SL
  4. Persist all actions to database
"""
import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from backend.core.config import settings
from backend.mt5.bridge import MT5Bridge
from backend.risk.risk_engine import RiskEngine, TradeParameters
from backend.signals.signal_engine import Signal

logger = logging.getLogger(__name__)

PIP_SIZE = 0.0001


@dataclass
class ManagedTrade:
    ticket:          int
    signal:          Signal
    params:          TradeParameters
    opened_at:       datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    state:           str = "OPEN"    # OPEN | PARTIAL_TP | BREAKEVEN | CLOSED
    partial_done:    bool = False
    breakeven_done:  bool = False
    closed_at:       Optional[datetime] = None
    pnl_pips:        float = 0.0
    pnl_usd:         float = 0.0


class TradeManager:

    def __init__(self, bridge: MT5Bridge, risk_engine: RiskEngine):
        self.bridge      = bridge
        self.risk_engine = risk_engine
        self._active_trades: dict[int, ManagedTrade] = {}

    # ── Trade Entry ─────────────────────────────────────────────────────────

    def execute_signal(self, signal: Signal, params: TradeParameters) -> Optional[ManagedTrade]:
        """
        Place market order and begin managing the trade.
        Returns ManagedTrade object or None on failure.
        """
        try:
            result = self.bridge.place_market_order(
                symbol=settings.SYMBOL,
                order_type=signal.signal_type.value,
                lot_size=params.lot_size,
                sl_price=params.stop_loss,
                tp_price=params.take_profit,
                comment=f"EURUSD_{signal.session[:3]}",
            )
        except Exception as e:
            logger.error("Order execution failed: %s", e)
            return None

        trade = ManagedTrade(
            ticket=result["ticket"],
            signal=signal,
            params=params,
        )
        self._active_trades[trade.ticket] = trade
        logger.info(
            "Trade opened: ticket=%d | %s %.2f lots | entry=%.5f | SL=%.5f | TP=%.5f",
            trade.ticket,
            signal.signal_type.value,
            params.lot_size,
            params.entry_price,
            params.stop_loss,
            params.take_profit,
        )
        return trade

    # ── Trade Monitoring ────────────────────────────────────────────────────

    def monitor_trades(self):
        """
        Call this on every M5 candle close to manage open trades.
        Handles partial TP and breakeven logic.
        """
        if not self._active_trades:
            return

        open_positions = {
            p["ticket"]: p
            for p in self.bridge.get_open_positions(symbol=settings.SYMBOL)
        }

        for ticket, trade in list(self._active_trades.items()):
            if ticket not in open_positions:
                # Trade was closed (SL hit or TP reached externally)
                self._handle_closed_trade(trade)
                continue

            pos = open_positions[ticket]
            current_price = pos["current_price"]

            # ── Partial TP check ──────────────────────────────────────────
            if (
                not trade.partial_done
                and trade.params.partial_tp is not None
                and trade.params.partial_lots is not None
            ):
                if self._should_partial_tp(trade, current_price):
                    self._execute_partial_tp(trade, pos)

            # ── Breakeven check ───────────────────────────────────────────
            if trade.partial_done and not trade.breakeven_done:
                be_price = RiskEngine.breakeven_price(
                    trade.params.direction,
                    trade.params.entry_price,
                )
                self._move_to_breakeven(trade, be_price)

    # ── Partial TP ──────────────────────────────────────────────────────────

    def _should_partial_tp(self, trade: ManagedTrade, current_price: float) -> bool:
        """
        Returns True when price has reached or exceeded the partial TP level.
        """
        level = trade.params.partial_tp
        if trade.params.direction == "BUY":
            return current_price >= level
        else:
            return current_price <= level

    def _execute_partial_tp(self, trade: ManagedTrade, position: dict):
        """Close partial lots and mark trade for breakeven move."""
        close_lots = trade.params.partial_lots
        remaining  = round(position["volume"] - close_lots, settings.LOT_PRECISION)

        if remaining < settings.MIN_LOT:
            logger.warning(
                "Partial TP would leave %.2f lots (below min) — skipping.",
                remaining,
            )
            return

        try:
            self.bridge.close_position_partial(
                ticket=trade.ticket,
                close_lots=close_lots,
                symbol=settings.SYMBOL,
            )
            trade.partial_done = True
            trade.state = "PARTIAL_TP"
            logger.info(
                "Partial TP executed: ticket=%d | closed=%.2f lots @ ~%.5f | remaining=%.2f",
                trade.ticket, close_lots,
                trade.params.partial_tp, remaining,
            )
        except Exception as e:
            logger.error("Partial TP failed for ticket %d: %s", trade.ticket, e)

    # ── Breakeven ────────────────────────────────────────────────────────────

    def _move_to_breakeven(self, trade: ManagedTrade, be_price: float):
        """
        Shift SL to breakeven only if it would improve on current SL.
        """
        current_sl = trade.params.stop_loss
        if trade.params.direction == "BUY" and be_price <= current_sl:
            return
        if trade.params.direction == "SELL" and be_price >= current_sl:
            return

        success = self.bridge.modify_sl(trade.ticket, be_price)
        if success:
            trade.params.stop_loss = be_price
            trade.breakeven_done   = True
            trade.state = "BREAKEVEN"
            logger.info("Breakeven set: ticket=%d | new_SL=%.5f", trade.ticket, be_price)

    # ── Closed Trade Handling ────────────────────────────────────────────────

    def _handle_closed_trade(self, trade: ManagedTrade):
        """Update trade state when position is found closed."""
        trade.state = "CLOSED"
        trade.closed_at = datetime.now(timezone.utc)

        # Calculate P&L (approximate from params)
        duration = trade.closed_at - trade.opened_at
        logger.info(
            "Trade closed: ticket=%d | duration=%s | state_before_close=%s",
            trade.ticket, duration, trade.state,
        )
        del self._active_trades[trade.ticket]

    # ── Accessors ────────────────────────────────────────────────────────────

    @property
    def active_trades(self) -> dict[int, ManagedTrade]:
        return self._active_trades

    def get_trade(self, ticket: int) -> Optional[ManagedTrade]:
        return self._active_trades.get(ticket)

    def has_open_trade(self) -> bool:
        """Strategy takes max 1 concurrent EURUSD trade."""
        return bool(self._active_trades)
