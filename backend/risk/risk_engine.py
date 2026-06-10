"""
Risk Engine
Handles all risk and money management calculations:
  - Dynamic lot sizing based on 1.5% account balance risk
  - Stop loss and take profit price calculation
  - Risk/Reward ratio computation
  - Partial TP lot calculation
"""
import logging
import math
from dataclasses import dataclass
from typing import Optional

from backend.core.config import settings
from backend.mt5.bridge import MT5Bridge

logger = logging.getLogger(__name__)

PIP_SIZE = 0.0001   # EURUSD: 1 pip = 0.0001


@dataclass
class TradeParameters:
    direction:       str       # "BUY" | "SELL"
    entry_price:     float
    stop_loss:       float
    take_profit:     float
    lot_size:        float
    risk_amount_usd: float
    risk_percent:    float
    account_balance: float
    sl_pips:         float
    tp_pips:         float
    rr_ratio:        float
    partial_tp:      Optional[float] = None   # price level for partial close
    partial_lots:    Optional[float] = None   # lots to close at partial TP


class RiskEngine:

    def __init__(self, bridge: MT5Bridge):
        self.bridge = bridge

    # ── Main Calculation ────────────────────────────────────────────────────

    def calculate_trade(
        self,
        direction: str,
        entry_price: float,
        h4_target: float,
        h1_partial_level: Optional[float] = None,
    ) -> TradeParameters:
        """
        Build full trade parameters from entry price and targets.

        Parameters
        ----------
        direction        : "BUY" or "SELL"
        entry_price      : current ask/bid at signal
        h4_target        : next H4 level used as main TP
        h1_partial_level : optional H1 reaction level for partial TP
        """
        account = self.bridge.get_account_info()
        balance = account["balance"]

        # ── Stop loss ───────────────────────────────────────────────────────
        sl_price = self._sl_price(direction, entry_price)
        sl_pips  = settings.STOP_LOSS_PIPS

        # ── Lot size ────────────────────────────────────────────────────────
        risk_usd = balance * (settings.RISK_PERCENT / 100.0)
        lot_size = self._calculate_lot_size(risk_usd, sl_pips, account["currency"])
        lot_size = self._clamp_lot(lot_size)

        # ── Take profit ─────────────────────────────────────────────────────
        tp_pips  = abs(h4_target - entry_price) / PIP_SIZE
        rr_ratio = tp_pips / sl_pips if sl_pips > 0 else 0.0

        # ── Partial TP ──────────────────────────────────────────────────────
        partial_tp    = None
        partial_lots  = None
        if h1_partial_level is not None:
            partial_tp   = h1_partial_level
            partial_lots = self._clamp_lot(
                round(lot_size * settings.PARTIAL_TP_RATIO, settings.LOT_PRECISION)
            )

        params = TradeParameters(
            direction=direction,
            entry_price=entry_price,
            stop_loss=sl_price,
            take_profit=h4_target,
            lot_size=lot_size,
            risk_amount_usd=round(risk_usd, 2),
            risk_percent=settings.RISK_PERCENT,
            account_balance=balance,
            sl_pips=sl_pips,
            tp_pips=round(tp_pips, 1),
            rr_ratio=round(rr_ratio, 2),
            partial_tp=partial_tp,
            partial_lots=partial_lots,
        )

        logger.info(
            "%s | balance=$%.2f | risk=$%.2f (%.1f%%) | lots=%.2f | "
            "SL=%.5f (%.0f pips) | TP=%.5f (%.0f pips) | RR=1:%.2f",
            direction, balance, risk_usd, settings.RISK_PERCENT,
            lot_size, sl_price, sl_pips, h4_target, tp_pips, rr_ratio,
        )
        return params

    # ── Helpers ─────────────────────────────────────────────────────────────

    def _sl_price(self, direction: str, entry: float) -> float:
        offset = settings.STOP_LOSS_PIPS * PIP_SIZE
        if direction == "BUY":
            return round(entry - offset, 5)
        return round(entry + offset, 5)

    def _calculate_lot_size(
        self, risk_usd: float, sl_pips: float, account_currency: str = "USD"
    ) -> float:
        """
        Formula (EURUSD, USD account):
            pip_value_per_lot = 10 USD (for 1 standard lot, 1 pip = $10)
            lot_size = risk_usd / (sl_pips × pip_value_per_lot)
        """
        pip_value_per_lot = settings.PIP_VALUE   # $10 per pip for 1 lot EURUSD
        raw_lots = risk_usd / (sl_pips * pip_value_per_lot)

        # Fetch actual volume_step from broker and round accordingly
        try:
            sym = self.bridge.get_symbol_info(settings.SYMBOL)
            step = sym.get("volume_step", 0.01)
            # Round down to nearest step
            raw_lots = math.floor(raw_lots / step) * step
        except Exception:
            pass  # fallback to config precision

        return round(raw_lots, settings.LOT_PRECISION)

    @staticmethod
    def _clamp_lot(lot: float) -> float:
        return max(settings.MIN_LOT, min(settings.MAX_LOT, lot))

    # ── Breakeven Calculation ───────────────────────────────────────────────

    @staticmethod
    def breakeven_price(direction: str, entry_price: float, buffer_pips: float = 2.0) -> float:
        """
        Return the SL price that locks in breakeven + small buffer.
        """
        offset = buffer_pips * PIP_SIZE
        if direction == "BUY":
            return round(entry_price + offset, 5)
        return round(entry_price - offset, 5)

    @staticmethod
    def pip_distance(price_a: float, price_b: float) -> float:
        return round(abs(price_a - price_b) / PIP_SIZE, 1)

    @staticmethod
    def rr_ratio(entry: float, sl: float, tp: float) -> float:
        sl_pips = abs(entry - sl) / PIP_SIZE
        tp_pips = abs(tp - entry) / PIP_SIZE
        return round(tp_pips / sl_pips, 2) if sl_pips > 0 else 0.0
