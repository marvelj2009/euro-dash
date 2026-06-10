-- ============================================================
-- EURUSD Trading Bot — PostgreSQL Schema
-- ============================================================

-- Extensions
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- ── ACCOUNTS ──────────────────────────────────────────────────────────────────
CREATE TABLE accounts (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name            VARCHAR(50) NOT NULL UNIQUE,        -- "exness" | "fundednext"
    mt5_login       BIGINT NOT NULL,
    mt5_server      VARCHAR(100) NOT NULL,
    currency        VARCHAR(10) DEFAULT 'USD',
    is_active       BOOLEAN DEFAULT FALSE,
    created_at      TIMESTAMPTZ DEFAULT NOW()
);

-- ── DAILY LEVELS ──────────────────────────────────────────────────────────────
CREATE TABLE daily_levels (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    trade_date      DATE NOT NULL UNIQUE,
    pdh             NUMERIC(10, 5) NOT NULL,
    pdl             NUMERIC(10, 5) NOT NULL,
    h4_resistance   NUMERIC(10, 5)[] DEFAULT '{}',
    h4_support      NUMERIC(10, 5)[] DEFAULT '{}',
    h1_internal     NUMERIC(10, 5)[] DEFAULT '{}',
    created_at      TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_daily_levels_date ON daily_levels(trade_date DESC);

-- ── SIGNALS ───────────────────────────────────────────────────────────────────
CREATE TABLE signals (
    id                          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    signal_type                 VARCHAR(10) NOT NULL CHECK (signal_type IN ('BUY', 'SELL')),
    entry_price                 NUMERIC(10, 5) NOT NULL,
    level_broken                NUMERIC(10, 5) NOT NULL,   -- PDH or PDL
    retest_candle_close         NUMERIC(10, 5),
    confirmation_candle_open    NUMERIC(10, 5) NOT NULL,
    confirmation_candle_close   NUMERIC(10, 5) NOT NULL,
    body_ratio                  NUMERIC(5, 4) NOT NULL,
    session                     VARCHAR(20) NOT NULL,       -- LONDON | NEW_YORK
    daily_level_id              UUID REFERENCES daily_levels(id),
    created_at                  TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_signals_created ON signals(created_at DESC);
CREATE INDEX idx_signals_type ON signals(signal_type);

-- ── TRADES ───────────────────────────────────────────────────────────────────
CREATE TABLE trades (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    signal_id       UUID REFERENCES signals(id),
    account_id      UUID REFERENCES accounts(id),
    mt5_ticket      BIGINT UNIQUE NOT NULL,

    -- Entry
    direction       VARCHAR(4) NOT NULL CHECK (direction IN ('BUY', 'SELL')),
    lot_size        NUMERIC(8, 2) NOT NULL,
    entry_price     NUMERIC(10, 5) NOT NULL,
    entry_time      TIMESTAMPTZ NOT NULL,

    -- Risk
    stop_loss       NUMERIC(10, 5) NOT NULL,
    take_profit     NUMERIC(10, 5) NOT NULL,
    risk_percent    NUMERIC(5, 2) NOT NULL,
    risk_usd        NUMERIC(10, 2) NOT NULL,
    sl_pips         NUMERIC(6, 1) NOT NULL,
    tp_pips         NUMERIC(6, 1) NOT NULL,
    rr_ratio        NUMERIC(5, 2) NOT NULL,

    -- Partial TP
    partial_tp_price    NUMERIC(10, 5),
    partial_tp_lots     NUMERIC(8, 2),
    partial_tp_executed BOOLEAN DEFAULT FALSE,
    partial_tp_time     TIMESTAMPTZ,

    -- Breakeven
    breakeven_price     NUMERIC(10, 5),
    breakeven_executed  BOOLEAN DEFAULT FALSE,
    breakeven_time      TIMESTAMPTZ,

    -- Close
    close_price     NUMERIC(10, 5),
    close_time      TIMESTAMPTZ,
    close_reason    VARCHAR(30),   -- SL | TP | MANUAL | PARTIAL_TP

    -- Outcome
    pnl_pips        NUMERIC(8, 1),
    pnl_usd         NUMERIC(10, 2),
    outcome         VARCHAR(10),   -- WIN | LOSS | BREAKEVEN

    -- Meta
    session         VARCHAR(20),
    state           VARCHAR(20) DEFAULT 'OPEN',
    notes           TEXT,
    screenshot_url  TEXT,
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    updated_at      TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_trades_ticket  ON trades(mt5_ticket);
CREATE INDEX idx_trades_state   ON trades(state);
CREATE INDEX idx_trades_entry   ON trades(entry_time DESC);
CREATE INDEX idx_trades_outcome ON trades(outcome);

-- ── TRADE EVENTS ──────────────────────────────────────────────────────────────
-- Granular audit log of every trade action
CREATE TABLE trade_events (
    id          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    trade_id    UUID REFERENCES trades(id) ON DELETE CASCADE,
    event_type  VARCHAR(30) NOT NULL,   -- OPENED | PARTIAL_TP | BREAKEVEN | CLOSED | SL_HIT | TP_HIT
    price       NUMERIC(10, 5),
    lots        NUMERIC(8, 2),
    pnl_usd     NUMERIC(10, 2),
    notes       TEXT,
    created_at  TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_trade_events_trade ON trade_events(trade_id, created_at);

-- ── ACCOUNT SNAPSHOTS (daily) ─────────────────────────────────────────────────
CREATE TABLE account_snapshots (
    id          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    account_id  UUID REFERENCES accounts(id),
    snap_date   DATE NOT NULL,
    balance     NUMERIC(12, 2) NOT NULL,
    equity      NUMERIC(12, 2) NOT NULL,
    profit      NUMERIC(12, 2),
    trades_won  INT DEFAULT 0,
    trades_lost INT DEFAULT 0,
    created_at  TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (account_id, snap_date)
);

-- ── JOURNAL ENTRIES ───────────────────────────────────────────────────────────
CREATE TABLE journal_entries (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    trade_id        UUID REFERENCES trades(id),
    entry_date      DATE NOT NULL DEFAULT CURRENT_DATE,
    pre_trade_notes TEXT,
    post_trade_notes TEXT,
    emotion_score   SMALLINT CHECK (emotion_score BETWEEN 1 AND 10),
    discipline_score SMALLINT CHECK (discipline_score BETWEEN 1 AND 10),
    followed_rules  BOOLEAN DEFAULT TRUE,
    lesson_learned  TEXT,
    screenshot_url  TEXT,
    created_at      TIMESTAMPTZ DEFAULT NOW()
);

-- ── BACKTEST RUNS ─────────────────────────────────────────────────────────────
CREATE TABLE backtest_runs (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name            VARCHAR(100),
    from_date       DATE NOT NULL,
    to_date         DATE NOT NULL,
    config_snapshot JSONB NOT NULL,    -- settings used for this run
    total_trades    INT DEFAULT 0,
    wins            INT DEFAULT 0,
    losses          INT DEFAULT 0,
    breakevens      INT DEFAULT 0,
    win_rate        NUMERIC(5, 2),
    avg_rr          NUMERIC(5, 2),
    total_pnl_pips  NUMERIC(10, 1),
    profit_factor   NUMERIC(6, 2),
    max_drawdown    NUMERIC(5, 2),
    london_trades   INT DEFAULT 0,
    ny_trades       INT DEFAULT 0,
    london_win_rate NUMERIC(5, 2),
    ny_win_rate     NUMERIC(5, 2),
    created_at      TIMESTAMPTZ DEFAULT NOW()
);

-- ── BACKTEST TRADES ───────────────────────────────────────────────────────────
CREATE TABLE backtest_trades (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    run_id          UUID REFERENCES backtest_runs(id) ON DELETE CASCADE,
    signal_type     VARCHAR(4),
    entry_time      TIMESTAMPTZ,
    entry_price     NUMERIC(10, 5),
    stop_loss       NUMERIC(10, 5),
    take_profit     NUMERIC(10, 5),
    close_price     NUMERIC(10, 5),
    close_time      TIMESTAMPTZ,
    lot_size        NUMERIC(8, 2),
    sl_pips         NUMERIC(6, 1),
    tp_pips         NUMERIC(6, 1),
    rr_ratio        NUMERIC(5, 2),
    pnl_pips        NUMERIC(8, 1),
    outcome         VARCHAR(10),
    session         VARCHAR(20),
    level_broken    NUMERIC(10, 5),
    body_ratio      NUMERIC(5, 4)
);

CREATE INDEX idx_backtest_trades_run ON backtest_trades(run_id);

-- ── VIEWS ─────────────────────────────────────────────────────────────────────

-- Summary statistics view
CREATE OR REPLACE VIEW v_trade_stats AS
SELECT
    COUNT(*)                                            AS total_trades,
    COUNT(*) FILTER (WHERE outcome = 'WIN')             AS wins,
    COUNT(*) FILTER (WHERE outcome = 'LOSS')            AS losses,
    COUNT(*) FILTER (WHERE outcome = 'BREAKEVEN')       AS breakevens,
    ROUND(
        100.0 * COUNT(*) FILTER (WHERE outcome = 'WIN') / NULLIF(COUNT(*), 0), 2
    )                                                   AS win_rate_pct,
    ROUND(AVG(rr_ratio), 2)                             AS avg_rr,
    ROUND(SUM(pnl_usd), 2)                              AS total_pnl_usd,
    ROUND(SUM(pnl_pips), 1)                             AS total_pnl_pips,
    ROUND(AVG(pnl_usd) FILTER (WHERE outcome = 'WIN')
          / NULLIF(ABS(AVG(pnl_usd) FILTER (WHERE outcome = 'LOSS')), 0), 2)
                                                        AS profit_factor
FROM trades
WHERE state = 'CLOSED';

-- Session breakdown view
CREATE OR REPLACE VIEW v_session_stats AS
SELECT
    session,
    COUNT(*)                                            AS total,
    COUNT(*) FILTER (WHERE outcome = 'WIN')             AS wins,
    ROUND(
        100.0 * COUNT(*) FILTER (WHERE outcome = 'WIN') / NULLIF(COUNT(*), 0), 2
    )                                                   AS win_rate_pct,
    ROUND(AVG(rr_ratio), 2)                             AS avg_rr,
    ROUND(SUM(pnl_usd), 2)                              AS total_pnl_usd
FROM trades
WHERE state = 'CLOSED'
GROUP BY session;

-- Auto-update updated_at
CREATE OR REPLACE FUNCTION update_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trades_updated_at
    BEFORE UPDATE ON trades
    FOR EACH ROW EXECUTE FUNCTION update_updated_at();
