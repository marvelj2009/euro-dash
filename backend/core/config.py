"""
Central configuration for the EURUSD Trading Bot.
All values are loaded from environment variables.
"""
from pydantic_settings import BaseSettings
from typing import Optional


class Settings(BaseSettings):
    # ── App ──────────────────────────────────────────────────────────────────
    APP_NAME: str = "EURUSD Trading Bot"
    ENV: str = "development"
    DEBUG: bool = False

    # ── Database ─────────────────────────────────────────────────────────────
    DATABASE_URL: str = "postgresql+asyncpg://trader:password@localhost:5432/eurusd_bot"

    # ── MT5 ──────────────────────────────────────────────────────────────────
    MT5_LOGIN_EXNESS: int = 0
    MT5_PASSWORD_EXNESS: str = ""
    MT5_SERVER_EXNESS: str = "Exness-MT5Real"

    MT5_LOGIN_FUNDEDNEXT: int = 0
    MT5_PASSWORD_FUNDEDNEXT: str = ""
    MT5_SERVER_FUNDEDNEXT: str = "FundedNext-Server"

    ACTIVE_ACCOUNT: str = "exness"  # "exness" | "fundednext"

    # ── Strategy ─────────────────────────────────────────────────────────────
    SYMBOL: str = "EURUSD"
    RISK_PERCENT: float = 1.5        # % of balance per trade
    STOP_LOSS_PIPS: int = 15
    PIP_VALUE: float = 10.0          # USD per pip per standard lot (EURUSD)
    LOT_PRECISION: int = 2           # decimal places for lot size
    MIN_LOT: float = 0.01
    MAX_LOT: float = 50.0

    # Retest tolerance (candle close within N pips of the level)
    RETEST_TOLERANCE_PIPS: float = 2.0

    # Confirmation candle: body must be >= this fraction of total range
    CONFIRMATION_BODY_RATIO: float = 0.60

    # Partial TP: close this fraction of position
    PARTIAL_TP_RATIO: float = 0.60   # 60% closed at H1 level

    # ── Session (UTC) ────────────────────────────────────────────────────────
    LONDON_OPEN_UTC: int = 7         # 07:00 UTC
    LONDON_CLOSE_UTC: int = 12       # 12:00 UTC
    NY_OPEN_UTC: int = 12            # 12:00 UTC
    NY_CLOSE_UTC: int = 20           # 20:00 UTC

    # ── H4 level detection ───────────────────────────────────────────────────
    H4_LOOKBACK_BARS: int = 200      # bars to scan for S/R
    H4_CLUSTER_PIPS: float = 10.0   # levels within N pips are merged

    H1_LOOKBACK_BARS: int = 100

    # ── Redis / Websocket ────────────────────────────────────────────────────
    REDIS_URL: str = "redis://localhost:6379"

    # ── Alerts ───────────────────────────────────────────────────────────────
    TELEGRAM_BOT_TOKEN: Optional[str] = None
    TELEGRAM_CHAT_ID: Optional[str] = None
    PUSHOVER_TOKEN: Optional[str] = None
    PUSHOVER_USER: Optional[str] = None

    # ── Security ─────────────────────────────────────────────────────────────
    SECRET_KEY: str = "change-me-in-production"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 1440  # 24h

    class Config:
        env_file = ".env"
        case_sensitive = True


settings = Settings()
