"""
MT5 Bridge Layer
Manages connections to Exness and FundedNext MT5 accounts.
Provides unified interface for data fetching and order management.
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional

import MetaTrader5 as mt5
import pandas as pd

from backend.core.config import settings

logger = logging.getLogger(__name__)

# ─── Constants ────────────────────────────────────────────────────────────────
TF_MAP = {
    "M5":  mt5.TIMEFRAME_M5,
    "H1":  mt5.TIMEFRAME_H1,
    "H4":  mt5.TIMEFRAME_H4,
    "D1":  mt5.TIMEFRAME_D1,
}

ACCOUNT_PROFILES = {
    "exness": {
        "login":    settings.MT5_LOGIN_EXNESS,
        "password": settings.MT5_PASSWORD_EXNESS,
        "server":   settings.MT5_SERVER_EXNESS,
    },
    "fundednext": {
        "login":    settings.MT5_LOGIN_FUNDEDNEXT,
        "password": settings.MT5_PASSWORD_FUNDEDNEXT,
        "server":   settings.MT5_SERVER_FUNDEDNEXT,
    },
}


class MT5Bridge:
    """
    Singleton-style bridge to MetaTrader 5.
    Must be used from a single thread (MT5 is not thread-safe).
    All async methods offload to a dedicated executor.
    """

    def __init__(self):
        self._connected = False
        self._active_account: str = settings.ACTIVE_ACCOUNT
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    # ── Connection ─────────────────────────────────────────────────────────

    def connect(self, account: Optional[str] = None) -> bool:
        """Initialise MT5 and log in to the specified account."""
        account = account or self._active_account
        profile = ACCOUNT_PROFILES.get(account)
        if not profile:
            raise ValueError(f"Unknown account profile: {account}")

        if not mt5.initialize():
            err = mt5.last_error()
            logger.error("MT5 initialize() failed: %s", err)
            return False

        auth = mt5.login(
            login=profile["login"],
            password=profile["password"],
            server=profile["server"],
        )
        if not auth:
            err = mt5.last_error()
            logger.error("MT5 login failed for %s: %s", account, err)
            mt5.shutdown()
            return False

        self._connected = True
        self._active_account = account
        info = mt5.account_info()
        logger.info(
            "Connected to %s | balance=%.2f %s",
            account, info.balance, info.currency
        )
        return True

    def disconnect(self):
        mt5.shutdown()
        self._connected = False
        logger.info("MT5 disconnected.")

    def ensure_connected(self):
        if not self._connected:
            raise RuntimeError("MT5 bridge is not connected. Call connect() first.")

    # ── Account ────────────────────────────────────────────────────────────

    def get_account_info(self) -> dict:
        self.ensure_connected()
        info = mt5.account_info()
        if info is None:
            raise RuntimeError("Failed to retrieve account info: " + str(mt5.last_error()))
        return {
            "login":    info.login,
            "balance":  info.balance,
            "equity":   info.equity,
            "margin":   info.margin,
            "free_margin": info.margin_free,
            "currency": info.currency,
            "leverage": info.leverage,
            "profit":   info.profit,
            "server":   info.server,
        }

    # ── Market Data ────────────────────────────────────────────────────────

    def get_ohlcv(self, symbol: str, timeframe: str, count: int) -> pd.DataFrame:
        """
        Fetch OHLCV bars as a DataFrame.
        Columns: time, open, high, low, close, tick_volume
        """
        self.ensure_connected()
        tf = TF_MAP.get(timeframe)
        if tf is None:
            raise ValueError(f"Unknown timeframe: {timeframe}")

        rates = mt5.copy_rates_from_pos(symbol, tf, 0, count)
        if rates is None or len(rates) == 0:
            raise RuntimeError(
                f"No data returned for {symbol} {timeframe}: {mt5.last_error()}"
            )

        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
        df.set_index("time", inplace=True)
        return df[["open", "high", "low", "close", "tick_volume"]]

    def get_current_price(self, symbol: str) -> dict:
        """Return latest bid/ask tick."""
        self.ensure_connected()
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise RuntimeError(f"Cannot get tick for {symbol}: {mt5.last_error()}")
        return {
            "bid": tick.bid,
            "ask": tick.ask,
            "time": datetime.fromtimestamp(tick.time, tz=timezone.utc),
        }

    def get_symbol_info(self, symbol: str) -> dict:
        self.ensure_connected()
        info = mt5.symbol_info(symbol)
        if info is None:
            raise RuntimeError(f"Symbol info not found for {symbol}")
        return {
            "point":       info.point,
            "digits":      info.digits,
            "trade_contract_size": info.trade_contract_size,
            "volume_min":  info.volume_min,
            "volume_max":  info.volume_max,
            "volume_step": info.volume_step,
        }

    # ── Order Execution ────────────────────────────────────────────────────

    def place_market_order(
        self,
        symbol: str,
        order_type: str,   # "BUY" | "SELL"
        lot_size: float,
        sl_price: float,
        tp_price: float,
        comment: str = "EURUSD_BOT",
        magic: int = 20240101,
    ) -> dict:
        """Place a market order and return the result dict."""
        self.ensure_connected()

        action = (
            mt5.ORDER_TYPE_BUY
            if order_type == "BUY"
            else mt5.ORDER_TYPE_SELL
        )
        tick = mt5.symbol_info_tick(symbol)
        price = tick.ask if order_type == "BUY" else tick.bid

        request = {
            "action":    mt5.TRADE_ACTION_DEAL,
            "symbol":    symbol,
            "volume":    round(lot_size, settings.LOT_PRECISION),
            "type":      action,
            "price":     price,
            "sl":        sl_price,
            "tp":        tp_price,
            "deviation": 10,
            "magic":     magic,
            "comment":   comment,
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }

        result = mt5.order_send(request)
        if result is None:
            raise RuntimeError("order_send returned None: " + str(mt5.last_error()))

        if result.retcode != mt5.TRADE_RETCODE_DONE:
            raise RuntimeError(
                f"Order failed retcode={result.retcode}: {result.comment}"
            )

        logger.info(
            "Order placed: %s %s lots @ %.5f | SL=%.5f TP=%.5f | ticket=%d",
            order_type, lot_size, price, sl_price, tp_price, result.order,
        )
        return {
            "ticket":    result.order,
            "price":     price,
            "lot_size":  lot_size,
            "sl":        sl_price,
            "tp":        tp_price,
            "comment":   comment,
        }

    def close_position_partial(
        self, ticket: int, close_lots: float, symbol: str
    ) -> dict:
        """Close a fraction of an open position by ticket."""
        self.ensure_connected()
        positions = mt5.positions_get(ticket=ticket)
        if not positions:
            raise RuntimeError(f"No open position with ticket {ticket}")

        pos = positions[0]
        close_type = (
            mt5.ORDER_TYPE_SELL if pos.type == mt5.POSITION_TYPE_BUY
            else mt5.ORDER_TYPE_BUY
        )
        tick = mt5.symbol_info_tick(symbol)
        price = tick.bid if close_type == mt5.ORDER_TYPE_SELL else tick.ask

        request = {
            "action":    mt5.TRADE_ACTION_DEAL,
            "symbol":    symbol,
            "volume":    round(close_lots, settings.LOT_PRECISION),
            "type":      close_type,
            "position":  ticket,
            "price":     price,
            "deviation": 10,
            "magic":     pos.magic,
            "comment":   "partial_tp",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        result = mt5.order_send(request)
        if result.retcode != mt5.TRADE_RETCODE_DONE:
            raise RuntimeError(f"Partial close failed: {result.comment}")
        return {"ticket": result.order, "closed_lots": close_lots}

    def modify_sl(self, ticket: int, new_sl: float) -> bool:
        """Move stop loss (e.g. to breakeven)."""
        self.ensure_connected()
        request = {
            "action":   mt5.TRADE_ACTION_SLTP,
            "position": ticket,
            "sl":       new_sl,
        }
        result = mt5.order_send(request)
        if result.retcode != mt5.TRADE_RETCODE_DONE:
            logger.error("Modify SL failed: %s", result.comment)
            return False
        logger.info("SL moved to %.5f for ticket %d", new_sl, ticket)
        return True

    def get_open_positions(self, symbol: Optional[str] = None) -> list[dict]:
        """Return all open positions, optionally filtered by symbol."""
        self.ensure_connected()
        positions = (
            mt5.positions_get(symbol=symbol)
            if symbol
            else mt5.positions_get()
        )
        if positions is None:
            return []
        result = []
        for p in positions:
            result.append({
                "ticket":     p.ticket,
                "symbol":     p.symbol,
                "type":       "BUY" if p.type == mt5.POSITION_TYPE_BUY else "SELL",
                "volume":     p.volume,
                "open_price": p.price_open,
                "current_price": p.price_current,
                "sl":         p.sl,
                "tp":         p.tp,
                "profit":     p.profit,
                "swap":       p.swap,
                "open_time":  datetime.fromtimestamp(p.time, tz=timezone.utc),
                "comment":    p.comment,
                "magic":      p.magic,
            })
        return result

    def get_history(self, from_date: datetime, to_date: datetime) -> list[dict]:
        """Retrieve closed deal history."""
        self.ensure_connected()
        deals = mt5.history_deals_get(from_date, to_date)
        if deals is None:
            return []
        result = []
        for d in deals:
            result.append({
                "ticket":   d.ticket,
                "order":    d.order,
                "symbol":   d.symbol,
                "type":     d.type,
                "entry":    d.entry,
                "volume":   d.volume,
                "price":    d.price,
                "profit":   d.profit,
                "swap":     d.swap,
                "time":     datetime.fromtimestamp(d.time, tz=timezone.utc),
                "comment":  d.comment,
            })
        return result


# ── Singleton ──────────────────────────────────────────────────────────────────
bridge = MT5Bridge()
