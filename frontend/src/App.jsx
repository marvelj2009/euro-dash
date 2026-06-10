import { useState, useEffect, useCallback, useRef } from "react";

const API = import.meta.env.VITE_API_URL || "http://localhost:8000";
const WS  = import.meta.env.VITE_WS_URL  || "ws://localhost:8000/ws/live";

// ── Helpers ────────────────────────────────────────────────────────────────────
const fmt = {
  price:   (v) => v?.toFixed(5) ?? "—",
  pips:    (v) => v != null ? `${v > 0 ? "+" : ""}${v.toFixed(1)}` : "—",
  usd:     (v) => v != null ? `$${v.toLocaleString("en-US", { minimumFractionDigits: 2 })}` : "—",
  pct:     (v) => v != null ? `${v.toFixed(2)}%` : "—",
  lots:    (v) => v?.toFixed(2) ?? "—",
};

function Badge({ label, color = "blue" }) {
  const colors = {
    blue:   "bg-blue-100 text-blue-800",
    green:  "bg-green-100 text-green-800",
    amber:  "bg-amber-100 text-amber-800",
    red:    "bg-red-100 text-red-800",
    gray:   "bg-gray-100 text-gray-600",
  };
  return (
    <span className={`text-xs font-medium px-2 py-0.5 rounded-full ${colors[color] || colors.gray}`}>
      {label}
    </span>
  );
}

function StatCard({ title, value, sub, accent }) {
  return (
    <div className="bg-white dark:bg-gray-800 rounded-xl border border-gray-200 dark:border-gray-700 p-4">
      <p className="text-xs text-gray-500 dark:text-gray-400 mb-1">{title}</p>
      <p className={`text-2xl font-semibold ${accent || "text-gray-900 dark:text-white"}`}>{value}</p>
      {sub && <p className="text-xs text-gray-400 mt-1">{sub}</p>}
    </div>
  );
}

function LevelTag({ label, price, color }) {
  return (
    <div className={`flex items-center gap-2 px-3 py-1.5 rounded-lg border ${color}`}>
      <span className="text-xs font-medium opacity-70">{label}</span>
      <span className="text-sm font-mono font-semibold">{fmt.price(price)}</span>
    </div>
  );
}

function PositionRow({ pos }) {
  const isLong = pos.type === "BUY";
  const pnlColor = pos.profit >= 0 ? "text-green-600" : "text-red-500";
  return (
    <div className="flex items-center justify-between py-2 border-b border-gray-100 dark:border-gray-700 last:border-0">
      <div className="flex items-center gap-3">
        <Badge label={pos.type} color={isLong ? "green" : "red"} />
        <span className="text-sm font-mono">{fmt.lots(pos.volume)} lots</span>
        <span className="text-xs text-gray-500">@ {fmt.price(pos.open_price)}</span>
      </div>
      <div className="flex items-center gap-4 text-sm">
        <span className="text-gray-500">SL {fmt.price(pos.sl)}</span>
        <span className="text-gray-500">TP {fmt.price(pos.tp)}</span>
        <span className={`font-semibold ${pnlColor}`}>{fmt.usd(pos.profit)}</span>
      </div>
    </div>
  );
}

// ── Session Clock ───────────────────────────────────────────────────────────
function SessionStatus() {
  const [session, setSession] = useState(null);
  useEffect(() => {
    const update = () => {
      const h = new Date().getUTCHours() + new Date().getUTCMinutes() / 60;
      if (h >= 7 && h < 12)       setSession("LONDON");
      else if (h >= 12 && h < 20) setSession("NEW_YORK");
      else                         setSession(null);
    };
    update();
    const t = setInterval(update, 60_000);
    return () => clearInterval(t);
  }, []);

  if (!session) return <Badge label="Asian — No trades" color="gray" />;
  return <Badge label={`${session} session active`} color="green" />;
}

// ── Main Dashboard ───────────────────────────────────────────────────────────
export default function App() {
  const [status,   setStatus]   = useState(null);
  const [levels,   setLevels]   = useState(null);
  const [positions,setPositions]= useState([]);
  const [wsAlive,  setWsAlive]  = useState(false);
  const [lastUpdate, setLastUpdate] = useState(null);
  const wsRef = useRef(null);

  const fetchAll = useCallback(async () => {
    try {
      const [s, l, p] = await Promise.all([
        fetch(`${API}/api/status`).then(r => r.json()),
        fetch(`${API}/api/levels`).then(r => r.json()),
        fetch(`${API}/api/positions`).then(r => r.json()),
      ]);
      setStatus(s);
      setLevels(l);
      setPositions(p);
      setLastUpdate(new Date().toLocaleTimeString());
    } catch { /* server not connected yet */ }
  }, []);

  useEffect(() => {
    fetchAll();

    const ws = new WebSocket(WS);
    wsRef.current = ws;
    ws.onopen  = () => setWsAlive(true);
    ws.onclose = () => setWsAlive(false);
    ws.onmessage = (e) => {
      try {
        const data = JSON.parse(e.data);
        setStatus(data);
        setPositions(data.open_positions || []);
        setLastUpdate(new Date().toLocaleTimeString());
      } catch {}
    };
    const poll = setInterval(fetchAll, 30_000);
    return () => { ws.close(); clearInterval(poll); };
  }, [fetchAll]);

  const account  = status?.account || {};
  const sigState = status?.signal_state || "—";

  const stateColor = {
    IDLE:           "gray",
    BROKEN_ABOVE:   "amber",
    BROKEN_BELOW:   "amber",
    RETESTED:       "blue",
    SIGNAL_READY:   "green",
  };

  return (
    <div className="min-h-screen bg-gray-50 dark:bg-gray-900 text-gray-900 dark:text-white font-sans">
      {/* Header */}
      <header className="bg-white dark:bg-gray-800 border-b border-gray-200 dark:border-gray-700 px-6 py-3 flex items-center justify-between">
        <div className="flex items-center gap-3">
          <span className="text-lg font-semibold">EURUSD Bot</span>
          <Badge label={settings?.active_account?.toUpperCase() || "—"} color="blue" />
          <SessionStatus />
        </div>
        <div className="flex items-center gap-4 text-sm text-gray-500">
          <span className={`flex items-center gap-1.5 ${wsAlive ? "text-green-600" : "text-red-400"}`}>
            <span className={`w-2 h-2 rounded-full ${wsAlive ? "bg-green-500" : "bg-red-400"}`} />
            {wsAlive ? "Live" : "Reconnecting"}
          </span>
          {lastUpdate && <span>Updated {lastUpdate}</span>}
        </div>
      </header>

      <main className="max-w-7xl mx-auto px-6 py-6 space-y-6">

        {/* Account stats */}
        <section className="grid grid-cols-2 md:grid-cols-4 gap-4">
          <StatCard
            title="Balance"
            value={fmt.usd(account.balance)}
            sub={account.currency}
          />
          <StatCard
            title="Equity"
            value={fmt.usd(account.equity)}
            sub={account.equity < account.balance ? "In drawdown" : "Positive"}
            accent={account.equity < account.balance ? "text-red-500" : "text-green-600"}
          />
          <StatCard
            title="Free margin"
            value={fmt.usd(account.free_margin)}
            sub={`Leverage 1:${account.leverage || "—"}`}
          />
          <StatCard
            title="Open P&L"
            value={fmt.usd(account.profit)}
            accent={account.profit >= 0 ? "text-green-600" : "text-red-500"}
          />
        </section>

        {/* Levels + Signal state */}
        <div className="grid md:grid-cols-2 gap-4">
          {/* Key levels */}
          <div className="bg-white dark:bg-gray-800 rounded-xl border border-gray-200 dark:border-gray-700 p-5">
            <h2 className="text-sm font-semibold text-gray-500 mb-4">Today's Key Levels</h2>
            <div className="flex flex-wrap gap-2">
              <LevelTag
                label="PDH"
                price={levels?.pdh}
                color="border-green-300 text-green-700 bg-green-50 dark:bg-green-900/20 dark:text-green-400"
              />
              <LevelTag
                label="PDL"
                price={levels?.pdl}
                color="border-red-300 text-red-700 bg-red-50 dark:bg-red-900/20 dark:text-red-400"
              />
              {levels?.h4_resistance?.slice(0, 3).map((p, i) => (
                <LevelTag key={`h4r${i}`} label="H4 Res" price={p}
                  color="border-orange-200 text-orange-700 bg-orange-50 dark:bg-orange-900/20 dark:text-orange-400" />
              ))}
              {levels?.h4_support?.slice(0, 3).map((p, i) => (
                <LevelTag key={`h4s${i}`} label="H4 Sup" price={p}
                  color="border-blue-200 text-blue-700 bg-blue-50 dark:bg-blue-900/20 dark:text-blue-400" />
              ))}
              {levels?.h1_internal?.slice(0, 2).map((p, i) => (
                <LevelTag key={`h1i${i}`} label="H1 Int" price={p}
                  color="border-gray-200 text-gray-600 bg-gray-50 dark:bg-gray-700 dark:text-gray-400" />
              ))}
            </div>
          </div>

          {/* Signal state */}
          <div className="bg-white dark:bg-gray-800 rounded-xl border border-gray-200 dark:border-gray-700 p-5">
            <h2 className="text-sm font-semibold text-gray-500 mb-4">Signal Engine State</h2>
            <div className="flex items-center gap-3 mb-4">
              <Badge label={sigState} color={stateColor[sigState] || "gray"} />
              <span className="text-sm text-gray-500">
                {status?.active_trades ?? 0} active trade{status?.active_trades !== 1 ? "s" : ""}
              </span>
            </div>
            <div className="text-xs text-gray-400 space-y-1">
              <p>• Watching PDH breakout → retest → confirmation candle</p>
              <p>• Risk 1.5% / trade · 15 pip SL · H4 TP target</p>
              <p>• London + NY sessions only (07:00 – 20:00 UTC)</p>
            </div>
          </div>
        </div>

        {/* Open positions */}
        <div className="bg-white dark:bg-gray-800 rounded-xl border border-gray-200 dark:border-gray-700 p-5">
          <h2 className="text-sm font-semibold text-gray-500 mb-3">Open Positions</h2>
          {positions.length === 0 ? (
            <p className="text-sm text-gray-400 py-4 text-center">No open positions</p>
          ) : (
            <div>{positions.map(p => <PositionRow key={p.ticket} pos={p} />)}</div>
          )}
        </div>

      </main>
    </div>
  );
}
