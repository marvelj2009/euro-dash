# EURUSD Professional Rule-Based Trading Bot

A fully structured, rule-based forex trading system specialising in EURUSD.

---

## Architecture

```
MT5 (Exness / FundedNext)
        │
   MT5 Bridge Layer (Python MetaTrader5 lib)
        │
   ┌────┴──────────────────────────┐
   │  Signal Engine                │  Level Detector
   │  ├─ Session Filter            │  ├─ PDH / PDL (H1)
   │  ├─ Breakout Detection        │  ├─ H4 S/R zones
   │  ├─ Retest Validation         │  └─ H1 Internal levels
   │  └─ Confirmation Candle       │
   └────┬──────────────────────────┘
        │
   Risk Engine
   ├─ 1.5% dynamic lot sizing
   ├─ 15-pip fixed SL
   └─ H4 TP + H1 partial TP
        │
   Trade Manager
   ├─ Market order execution
   ├─ Partial TP (50-70% at H1 level)
   ├─ Breakeven management
   └─ Runner to H4 target
        │
   FastAPI (REST + WebSocket)
        │
   React Dashboard
```

---

## Quick Start

### Prerequisites
- Windows PC or VPS (MetaTrader5 Python library is Windows-only)
- MetaTrader 5 terminal installed
- Python 3.11+
- Node.js 20+
- Docker Desktop (for PostgreSQL + Redis)

### 1. Clone and configure

```bash
git clone <repo>
cd eurusd_bot
cp .env.example .env
# Edit .env with your MT5 credentials
```

### 2. Start infrastructure

```bash
docker compose up postgres redis -d
```

### 3. Run database migrations

```bash
# Schema is auto-applied via docker-entrypoint-initdb.d
# For manual apply:
psql -h localhost -U trader -d eurusd_bot -f database/schema.sql
```

### 4. Start the backend

```bash
cd backend
pip install -r requirements.txt
uvicorn api.main:app --reload --host 0.0.0.0 --port 8000
```

### 5. Start the frontend

```bash
cd frontend
npm install
npm run dev
# Open http://localhost:5173
```

---

## Strategy Rules (Summary)

| Rule | Detail |
|------|--------|
| Symbol | EURUSD only |
| Sessions | London (07:00–12:00 UTC) · NY (12:00–20:00 UTC) |
| Breakout | M5 candle CLOSE above PDH or below PDL |
| Retest | Candle close within 2 pips of broken level |
| Confirmation | Body ≥ 60% of range, directional close |
| Stop Loss | 15 pips (fixed) |
| Take Profit | Next H4 S/R zone |
| Partial TP | 60% closed at H1 internal level, SL → breakeven |
| Risk | 1.5% of account balance per trade |
| Max trades | 1 concurrent EURUSD position |

---

## Folder Structure

```
eurusd_bot/
├── backend/
│   ├── api/            FastAPI app, REST endpoints, WebSocket
│   ├── core/           Config, orchestrator (main bot loop)
│   ├── mt5/            MT5 bridge, connection manager, order executor
│   ├── signals/        Level detector, signal engine, session filter
│   ├── risk/           Risk engine, lot calculator
│   ├── trade/          Trade manager (lifecycle, partial TP, breakeven)
│   ├── backtester/     Historical backtesting framework
│   ├── journal/        Trade journal (DB writes, screenshot logic)
│   ├── alerts/         Telegram / Pushover alert sender
│   └── requirements.txt
├── frontend/
│   └── src/
│       ├── App.jsx     Main dashboard
│       ├── components/ Reusable UI components
│       ├── pages/      Journal, Backtest, Settings pages
│       ├── hooks/      useWebSocket, useAccount, useLevels
│       └── services/   API service layer
├── database/
│   └── schema.sql      Full PostgreSQL schema
├── docker-compose.yml
├── .env.example
└── README.md
```

---

## Backtesting

```python
from backend.backtester.backtester import Backtester
from backend.mt5.bridge import bridge
from datetime import datetime

bridge.connect()
m5 = bridge.get_ohlcv("EURUSD", "M5", 5000)
h1 = bridge.get_ohlcv("EURUSD", "H1", 2000)
h4 = bridge.get_ohlcv("EURUSD", "H4", 500)

bt = Backtester(m5_data=m5, h1_data=h1, h4_data=h4, initial_balance=10000)
result = bt.run(
    from_date=datetime(2024, 1, 1),
    to_date=datetime(2024, 6, 30),
)
print(result.summary())
```

---

## Deployment (Production VPS)

### Recommended: Windows VPS + Docker

1. Use a Windows Server 2022 VPS (required for MT5)
2. Install MT5 terminal and log in manually first
3. Clone repo, configure `.env`
4. `docker compose up -d` for Postgres + Redis
5. Run backend as a Windows Service using NSSM:
   ```
   nssm install EURUSDBot "python" "-m uvicorn api.main:app --host 0.0.0.0 --port 8000"
   nssm start EURUSDBot
   ```
6. Run frontend build: `npm run build` → serve via Nginx

### Cloud options
- **Vultr / Contabo**: Windows VPS ~$20-40/month
- **AWS EC2**: Windows Server instance (c5.large sufficient)
- Keep MT5 terminal running and logged in at all times

---

## Risk Disclaimer

This software is for educational and personal use. Forex trading involves
significant risk of loss. Past backtested performance does not guarantee
future results. Always test on a demo account before live trading.
