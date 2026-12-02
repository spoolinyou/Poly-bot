import clsx from "clsx";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Card, Confirm, Empty, ErrorBox, ModeTag, Spinner, Stat, Tabs } from "../components/ui";
import { post } from "../lib/api";
import { ago, num, time, usd } from "../lib/format";
import { useApi, useLive } from "../lib/hooks";
import { Logo } from "../components/Brand";

type Book = { equity: string; realized: string; today: string; breakers: string[]; size_multiplier: string; stage: string; bot?: string };
const BOTS: [string, string][] = [["crackerbot", "CrackerBot"], ["squawk", "SquawkBot"]];
type Snap = {
  ts: number; live_enabled: boolean; kill_switch: boolean; venue_keys: boolean;
  paper_books: Record<string, Book>;
  live: { balance: Record<string, string>; breakers: string[] } | null;
  resting?: { id: string; strategy: string; mode: string; slug: string; side: string; limit: string; ask_at_call: string; contracts: string; placed_ms: number; expires_ms: number }[];
  positions: { id: string; strategy: string; stage: string; mode: string; slug: string; side: string; qty: string; cost: string; avg: string; opened_ms: number }[];
  exposure: { paper: Record<string, string>; live: Record<string, string> };
  settings_version: number; config_hash: string; no_side_convention: string;
  squawk?: { positions: { strategy: string; slug: string; side: string; held: string; avg: string; trigger: string; floor: string; phase: string; resting_sell: string | null }[] };
};
type BotResp = {
  snapshot: Snap | null;
  engine: { heartbeat_age_ms: number | null; status: Record<string, unknown> | null };
  controls: { kill_switch: { on: boolean; reason?: string; by?: string; at?: string }; live_switch: { enabled: boolean; by?: string; at?: string } };
  live_checklist: { item: string; ok: boolean; detail: string }[];
};
type OrderRow = { id: string; created_at: string; mode: string; slug: string; side: string; intent: string; limit_price: string; qty: string; filled_qty: string; status: string; strategy_id: string; reason: string };
type TradeRow = { id: string; mode: string; slug: string; side: string; qty: string; avg_cost: string; fees: string; outcome: string | null; pnl: string | null; strategy_id: string; state_at_entry: string; opened_at: string; closed_at: string | null; exit_reason: string | null };

type Pending = { kind: "kill-on" | "kill-off" | "live-on" | "live-off" | "breakers" } | null;

export default function BotPage() {
  const bot = useApi<BotResp>("/api/bot");
  const snap = useLive<Snap>("bot", "bot") ?? bot.data?.snapshot ?? null;
  const [tab, setTab] = useState<"orders" | "trades">("trades");
  const [mode, setMode] = useState<"paper" | "live">("paper");
  const orders = useApi<{ orders: OrderRow[] }>(tab === "orders" ? `/api/bot/orders?mode=${mode}&limit=100` : null, [mode]);
  const trades = useApi<{ trades: TradeRow[] }>(tab === "trades" ? `/api/bot/trades?mode=${mode}&limit=100` : null, [mode]);
  const [pending, setPending] = useState<Pending>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const act = async (code: string, reason: string) => {
    if (!pending) return;
    const k = pending.kind;
    if (k === "kill-on" || k === "kill-off") await post("/api/bot/kill", { on: k === "kill-on", code, reason });
    if (k === "live-on" || k === "live-off") await post("/api/bot/live", { enabled: k === "live-on", code, reason });
    if (k === "breakers") await post("/api/bot/breakers/reset", { code, reason });
    setPending(null);
    setMsg(k === "kill-on" ? "Kill switch ON: all open orders canceled, no new orders." : k === "kill-off" ? "Trading restarted." : k === "live-on" ? "Live switch ON. Only strategies promoted to live trade real money." : k === "live-off" ? "Live switch OFF: paper only." : "Breakers reset.");
    bot.reload();
  };

  if (bot.error) return <ErrorBox error={bot.error} />;
  if (!bot.data) return <div className="flex justify-center p-10"><Spinner /></div>;
  const kill = bot.data.controls.kill_switch;
  const liveSw = bot.data.controls.live_switch;
  const hb = bot.data.engine.heartbeat_age_ms;
  const checklist = bot.data.live_checklist;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <Logo kind="crackerbot" size={56} decorative className="ring-1 ring-cyan/40" />
        <h1 className="page-title"><span className="text-up">Cracker</span><span className="text-cyan">Bot</span></h1>
        <ModeTag mode={liveSw.enabled ? "live" : "paper"} />
        <span className={clsx("text-xs", hb != null && hb < 5000 ? "text-up" : "text-down")}>heartbeat {hb == null ? "missing" : `${(hb / 1000).toFixed(1)} s ago`}</span>
        <span className="text-xs text-muted">settings v{snap?.settings_version ?? "—"} · config {snap?.config_hash ?? "—"}</span>
      </div>
      {msg && <div className="rounded-lg border border-info/40 bg-info/10 p-2 text-sm text-info">{msg}</div>}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Kill switch">
          <p className="mb-3 text-sm text-muted">
            {kill.on ? <>Trading is <strong className="text-down">stopped</strong>{kill.reason ? ` — ${kill.reason}` : ""}{kill.at ? ` (${ago(kill.at)}${kill.by ? `, by ${kill.by}` : ""})` : ""}. Restarting is manual only.</>
              : "One press cancels every open order and blocks new ones. Automatic triggers (breakers, stale feeds, position mismatch) also stop trading."}
          </p>
          {kill.on
            ? <button className="btn-ghost" onClick={() => setPending({ kind: "kill-off" })}>Restart trading…</button>
            : <button className="btn-danger" onClick={() => setPending({ kind: "kill-on" })}>Stop all trading now</button>}
        </Card>
        <Card title="Live switch (real money)">
          <p className="mb-2 text-sm text-muted">Off = paper only. On = strategies promoted to live may place real limit orders on your dedicated Polymarket US account. Starts at 25% size.</p>
          <ul className="mb-3 space-y-1 text-xs">
            {checklist.map((c) => <li key={c.item} className={c.ok ? "text-up" : "text-warn"}>{c.ok ? "✓" : "✗"} {c.item}<span className="text-muted"> — {c.detail}</span></li>)}
          </ul>
          {liveSw.enabled
            ? <button className="btn-ghost" onClick={() => setPending({ kind: "live-off" })}>Turn live trading off…</button>
            : <button className="btn-primary" disabled={!checklist.every((c) => c.ok)} onClick={() => setPending({ kind: "live-on" })}>Turn live trading on…</button>}
        </Card>
      </div>

      <Card title="Paper books (one per strategy)" actions={<button className="btn-ghost px-2 py-1 text-xs" onClick={() => setPending({ kind: "breakers" })}>Reset breakers…</button>}>
        {!snap ? <p className="text-xs text-muted">Waiting for the Engine…</p> : (
          <div className="space-y-3">{BOTS.map(([bot, botName]) => {
            const books = Object.entries(snap.paper_books).filter(([, b]) => (b.bot ?? "crackerbot") === bot);
            if (!books.length) return null;
            const total = books.reduce((a, [, b]) => a + Number(b.realized), 0);
            return (
          <div key={bot} data-bot={bot}>
            <div className="mb-1 flex flex-wrap items-baseline gap-2 text-xs">
              <span className="font-semibold">{botName}</span>
              <span className="text-muted">realized total <span className={clsx("num", total >= 0 ? "text-up" : "text-down")}>{usd(total)}</span></span>
              {bot === "squawk" && <Link className="underline" to="/squawk">SquawkBot page →</Link>}
            </div>
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {books.map(([sid, b]) => (
              <div key={sid} className="rounded-lg border border-line bg-panel2 p-3 text-xs">
                <div className="mb-1 flex items-center justify-between"><span className="font-semibold">{sid}</span><ModeTag mode="paper" stage={b.stage} /></div>
                <div className="num grid grid-cols-2 gap-y-0.5">
                  <span className="text-muted">Equity</span><span className="text-right">{usd(b.equity)}</span>
                  <span className="text-muted">Realized</span><span className={clsx("text-right", Number(b.realized) >= 0 ? "text-up" : "text-down")}>{usd(b.realized)}</span>
                  <span className="text-muted">Today</span><span className={clsx("text-right", Number(b.today) >= 0 ? "text-up" : "text-down")}>{usd(b.today)}</span>
                  <span className="text-muted">Size multiplier</span><span className="text-right">{b.size_multiplier}×</span>
                </div>
                {b.breakers.length > 0 && <p className="mt-1 text-warn">Breakers: {b.breakers.join("; ")}</p>}
              </div>
            ))}
          </div>
          </div>
            );
          })}</div>
        )}
        <p className="mt-2 text-xs text-muted">Paper books start at the paper bankroll and include estimated fees and slippage. They never mix with live results. See <Link className="underline" to="/performance">Performance</Link> for win rates with confidence intervals.</p>
      </Card>

      <div className="grid gap-4 lg:grid-cols-3">
        <Stat label="Live account" value={snap?.live ? usd(snap.live.balance.equity) : snap?.venue_keys ? "loading" : "no keys"} sub={snap?.live?.breakers?.length ? `breakers: ${snap.live.breakers.join(", ")}` : "cash + positions on Polymarket US"} />
        <Stat label="Open positions" value={snap?.positions.length ?? 0} sub={Object.entries(snap?.exposure.paper ?? {}).map(([a, v]) => `${a.toUpperCase()} ${usd(v)}`).join(" · ") || "no paper exposure"} />
        <Stat label="NO-side order convention" value={snap?.no_side_convention ?? "unknown"} sub="Checked with an order preview (never a real order) before live trading" tone={snap?.no_side_convention === "unknown" ? "warn" : undefined} />
      </div>

      {snap?.resting && snap.resting.length > 0 && (
        <Card title="Waiting to buy (limit orders resting)">
          <div className="overflow-x-auto"><table className="rt w-full min-w-[640px]">
            <thead><tr>{["Market", "Mode", "Strategy", "Side", "Limit", "Ask at call", "Contracts", "Expires"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
            <tbody>{snap.resting.map((o) => (
              <tr key={o.id} className="border-t border-line">
                <td className="td text-xs"><Link className="text-info" to={`/market/${o.slug}`}>{o.slug}</Link></td><td className="td"><ModeTag mode={o.mode} /></td>
                <td className="td text-xs">{o.strategy}</td><td className={clsx("td", o.side === "UP" ? "text-up" : "text-down")}>{o.side}</td>
                <td className="td num">≤ {o.limit}</td><td className="td num text-muted">{o.ask_at_call}</td><td className="td num">{num(o.contracts, 0)}</td>
                <td className="td num text-xs">{new Date(o.expires_ms).toLocaleTimeString()}</td>
              </tr>
            ))}</tbody>
          </table></div>
        </Card>
      )}

      <Card title="Open positions">
        {!snap || snap.positions.length === 0 ? <Empty>No open positions.</Empty> : (
          <div className="overflow-x-auto"><table className="rt w-full min-w-[640px]">
            <thead><tr>{["Market", "Mode", "Strategy", "Side", "Contracts", "Avg", "Cost", "Opened"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
            <tbody>{snap.positions.map((p) => {
              const sq = snap.squawk?.positions.find((x) => x.strategy === p.strategy && x.slug === p.slug);
              return (
              <tr key={p.id} className="border-t border-line">
                <td className="td text-xs"><Link className="text-info" to={`/market/${p.slug}`}>{p.slug}</Link></td><td className="td"><ModeTag mode={p.mode} stage={p.stage} /></td>
                <td className="td text-xs">{p.strategy}{sq && <span className="block text-muted">stop &lt; {sq.trigger} · floor {sq.floor} · {sq.phase === "RESTING_FLOOR" ? `floor sell resting (${sq.resting_sell})` : sq.phase.toLowerCase()}</span>}</td><td className={clsx("td", p.side === "UP" ? "text-up" : "text-down")}>{p.side}</td>
                <td className="td num">{num(p.qty, 0)}</td><td className="td num">{p.avg}</td><td className="td num">{usd(p.cost)}</td><td className="td num text-xs">{new Date(p.opened_ms).toLocaleTimeString()}</td>
              </tr>
              );
            })}</tbody>
          </table></div>
        )}
      </Card>

      <Card title="History" actions={<>
        <Tabs value={mode} onChange={setMode} options={[{ value: "paper", label: "Paper" }, { value: "live", label: "Live" }]} />
        <Tabs value={tab} onChange={setTab} options={[{ value: "trades", label: "Trades" }, { value: "orders", label: "Orders" }]} />
      </>}>
        {tab === "trades" ? (
          !trades.data ? <Spinner /> : trades.data.trades.length === 0 ? <Empty>No {mode} trades yet.</Empty> : (
            <div className="overflow-x-auto"><table className="rt w-full min-w-[760px]">
              <thead><tr>{["Opened", "Market", "Strategy", "Entry state", "Side", "Contracts", "Avg cost", "Fees", "Exit", "Result", "P&L"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
              <tbody>{trades.data.trades.map((t) => (
                <tr key={t.id} className="border-t border-line">
                  <td className="td num text-xs">{time(t.opened_at)}</td><td className="td text-xs"><Link className="text-info" to={`/market/${t.slug}`}>{t.slug}</Link></td>
                  <td className="td text-xs">{t.strategy_id}</td><td className="td text-xs">{t.state_at_entry}</td>
                  <td className={clsx("td", t.side === "UP" ? "text-up" : "text-down")}>{t.side}</td><td className="td num">{num(t.qty, 0)}</td>
                  <td className="td num">{t.avg_cost}</td><td className="td num">{usd(t.fees)}</td><td className="td text-xs">{t.exit_reason ?? "open"}</td>
                  <td className={clsx("td text-xs font-medium", t.outcome === "WIN" ? "text-up" : t.outcome === "LOSS" ? "text-down" : "text-muted")}>{t.outcome ?? "—"}</td>
                  <td className={clsx("td num", Number(t.pnl) >= 0 ? "text-up" : "text-down")}>{usd(t.pnl)}</td>
                </tr>
              ))}</tbody>
            </table></div>
          )
        ) : (
          !orders.data ? <Spinner /> : orders.data.orders.length === 0 ? <Empty>No {mode} orders yet.</Empty> : (
            <div className="overflow-x-auto"><table className="rt w-full min-w-[760px]">
              <thead><tr>{["Created", "Market", "Strategy", "Intent", "Side", "Limit (Up terms)", "Qty", "Filled", "Status"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
              <tbody>{orders.data.orders.map((o) => (
                <tr key={o.id} className="border-t border-line" title={o.reason}>
                  <td className="td num text-xs">{time(o.created_at)}</td><td className="td text-xs">{o.slug}</td><td className="td text-xs">{o.strategy_id}</td>
                  <td className="td text-xs">{o.intent}</td><td className={clsx("td", o.side === "UP" ? "text-up" : "text-down")}>{o.side}</td>
                  <td className="td num">{o.limit_price}</td><td className="td num">{num(o.qty, 0)}</td><td className="td num">{num(o.filled_qty, 0)}</td><td className="td text-xs">{o.status}</td>
                </tr>
              ))}</tbody>
            </table></div>
          )
        )}
      </Card>

      <Confirm
        open={!!pending}
        danger={pending?.kind === "kill-on" || pending?.kind === "live-on"}
        needCode
        title={pending?.kind === "kill-on" ? "Stop all trading?" : pending?.kind === "kill-off" ? "Restart trading?" : pending?.kind === "live-on" ? "Turn on live trading?" : pending?.kind === "live-off" ? "Turn off live trading?" : "Reset breakers?"}
        body={pending?.kind === "kill-on" ? "Cancels every open order on the venue and blocks new orders until you restart."
          : pending?.kind === "kill-off" ? "Trading resumes on the next tick, in the current mode. Make sure whatever caused the stop is fixed."
          : pending?.kind === "live-on" ? "Real money. Only strategies that passed every gate and were promoted trade live, at 25% size for the first 2 weeks. You can stop at any time."
          : pending?.kind === "live-off" ? "Open live positions are left to settle; no new live orders are placed."
          : "Clears daily/weekly loss and losing-streak breakers. The 10% drawdown breaker can only be cleared by returning to paper."}
        onCancel={() => setPending(null)}
        onConfirm={act}
      />
    </div>
  );
}
