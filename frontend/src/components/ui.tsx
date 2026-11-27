import clsx from "clsx";
import { useEffect, useState, type ReactNode } from "react";
import { STATE_STYLE } from "../lib/states";

/**
 * Holds the width of the widest text it could show, so a value that changes length never moves or
 * resizes anything around it (mobile jitter). The candidates share its grid cell, drawn invisibly by CSS.
 */
export function Fit({ widest, children, align = "left", className }: { widest: string[]; children: ReactNode; align?: "left" | "right" | "center"; className?: string }) {
  const place = align === "right" ? "justify-self-end" : align === "center" ? "justify-self-center" : "justify-self-start";
  return (
    <span className={clsx("inline-grid whitespace-nowrap", className)}>
      {/* drawn by CSS only: it takes up width but adds no text for readers, copy-paste or search */}
      {widest.map((w, i) => <span key={i} aria-hidden data-fit={w} className="fit-sizer col-start-1 row-start-1" />)}
      <span className={clsx("col-start-1 row-start-1", place)}>{children}</span>
    </span>
  );
}

const SIDED = ["CALLED", "LOCKED", "LOCKED_AT_RISK", "FLIPPED", "LEAN", "RESOLVED"];
const BADGE_WIDEST = Object.entries(STATE_STYLE).map(([k, v]) => `${v.label}${SIDED.includes(k) ? " ▼ DOWN" : ""}`);

/** `fixed`: always as wide as the widest state, for places that update in place (cards, tiles). */
export function StateBadge({ state, side, fixed }: { state: string; side?: string | null; fixed?: boolean }) {
  const s = STATE_STYLE[state] ?? STATE_STYLE.WATCHING;
  const body = (
    <>
      {s.label}
      {side && SIDED.includes(state) && (
        <span className={side === "UP" ? "text-up" : "text-down"}>{side === "UP" ? "▲ UP" : "▼ DOWN"}</span>
      )}
    </>
  );
  return (
    <span title={s.help} className={clsx("inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2 py-[3px] font-mono text-[9.5px] font-medium uppercase leading-none tracking-[0.06em]", s.cls, fixed && "justify-center")}>
      <span aria-hidden className="h-1.5 w-1.5 shrink-0 rounded-full bg-current" />
      {fixed ? <Fit widest={BADGE_WIDEST} align="center"><span className="inline-flex items-center gap-1">{body}</span></Fit> : body}
    </span>
  );
}

const CALL_KIND: Record<string, string> = { locked: "LOCKED", called: "CALLED", lean: "LEAN" };

/** The bot's call, readable at a glance: direction, how sure it is, and since when. */
export function CallPanel({ state, side, confidence, pUp, firstCall, callState, blockedWhy }: {
  state: string; side: string | null | undefined; confidence: number | null | undefined; pUp: number | null | undefined;
  firstCall?: { type: string; side: string | null; conf: number | null; frac: number | null } | null;
  /** The model's call while a risk filter blocks trading, and why trading is blocked. */
  callState?: string | null; blockedWhy?: string | null;
}) {
  const leanSide = side ?? (pUp == null ? null : pUp >= 0.5 ? "UP" : "DOWN");
  const conf = confidence ?? (pUp == null ? null : Math.max(pUp, 1 - pUp));
  // A risk filter blocks trading, not the call: show the call it would otherwise be.
  const paused = state === "NO_TRADE_RISK" && !!callState && callState !== "NO_TRADE_RISK";
  const call = paused ? (callState as string) : state;
  const committed = ["CALLED", "NO_TRADE_NO_EDGE", "LOCKED", "LOCKED_AT_RISK", "FLIPPED"].includes(call);
  const blocked = ["HALTED", "NO_TRADE_RISK", "WATCHING"].includes(call);
  const tone = leanSide === "UP" ? "text-up" : leanSide === "DOWN" ? "text-down" : "text-muted";
  const bar = leanSide === "UP" ? "bg-up" : "bg-down";
  return (
    <div className={clsx("mt-3 rounded-md border px-3 py-2.5", committed ? (leanSide === "UP" ? "border-up/30 bg-up/[0.035]" : "border-down/30 bg-down/[0.035]") : "border-line bg-panel2/30", tone)} data-testid="call-panel">
      <div className="flex items-end justify-between gap-2">
        <Fit widest={["▼ DOWN"]} className={clsx("pb-0.5 text-[17px] font-medium tracking-tight", !committed && "opacity-70")}>
          {leanSide == null ? "—" : leanSide === "UP" ? "▲ UP" : "▼ DOWN"}
        </Fit>
        <Fit widest={["100%"]} align="right" className="num text-[30px] font-light leading-none tracking-[-0.04em]">{conf == null ? "—" : `${(conf * 100).toFixed(0)}%`}</Fit>
      </div>
      <div className="mt-2 h-[2px] overflow-hidden rounded bg-line2" aria-hidden>
        {conf != null && <div className={clsx("h-full", bar)} style={{ width: `${Math.max(0, (conf - 0.5) / 0.5) * 100}%` }} />}
      </div>
      {/* always two lines tall: a pause reason or first-call note never changes the height */}
      <div className="mt-1.5 h-8 overflow-hidden text-[11px] leading-4 text-muted line-clamp-2">
        {blocked ? (call === "WATCHING" ? "Watching — no call yet" : "No trade right now — see reason below")
          : call === "NO_TRADE_NO_EDGE" ? "CALLED — but the price already reflects it, so no trade"
          : committed ? `${STATE_STYLE[call]?.label ?? call} — the bot is ${(conf ?? 0) >= 0.97 ? "very " : ""}confident`
          : call === "LEAN" ? "Leaning only — not a call" : "Too close to call"}
        {paused && <span className="text-warn" data-testid="trade-paused"> · trading paused: {blockedWhy || "risk filter on"}</span>}
        {firstCall?.frac != null && firstCall.side && (
          <> · first {CALL_KIND[firstCall.type] ?? firstCall.type} {firstCall.side} {firstCall.conf != null && `${(firstCall.conf * 100).toFixed(0)}%`} at {(firstCall.frac * 100).toFixed(0)}% of the window</>
        )}
      </div>
    </div>
  );
}

export function ModeTag({ mode, stage }: { mode: string; stage?: string }) {
  return (
    <span className={clsx("rounded px-1.5 py-0.5 text-[10px] font-bold uppercase", mode === "live" ? "bg-down/20 text-down" : "bg-info/15 text-info")}>
      {mode}
      {stage ? ` · ${stage}` : ""}
    </span>
  );
}

export function Card({ title, actions, children, className }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={clsx("card", className)}>
      {(title || actions) && (
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className="eyebrow flex items-center gap-2"><span aria-hidden className="h-1 w-1 rounded-full bg-fg/70" />{title}</h2>
          <div className="flex items-center gap-2">{actions}</div>
        </div>
      )}
      {children}
    </section>
  );
}

export function Stat({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: "up" | "down" | "warn" }) {
  return (
    <div className="rounded-lg border border-line bg-panel/60 px-3 py-2.5">
      <div className="eyebrow">{label}</div>
      <div className={clsx("num mt-1 text-xl font-light tracking-tight", tone === "up" && "text-up", tone === "down" && "text-down", tone === "warn" && "text-warn")}>{value}</div>
      {sub && <div className="mt-0.5 text-xs text-muted">{sub}</div>}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="rounded-lg border border-dashed border-line2 p-8 text-center text-sm text-muted">{children}</div>;
}

export function ErrorBox({ error }: { error: string | null | undefined }) {
  if (!error) return null;
  return <div role="alert" className="rounded-lg border border-down/40 bg-down/10 p-3 text-sm text-down">{error}</div>;
}

export function Spinner() {
  return <div className="h-4 w-4 animate-spin rounded-full border border-line2 border-t-fg" aria-label="Loading" />;
}

export function Modal({ open, title, children, onClose }: { open: boolean; title: string; children: ReactNode; onClose: () => void }) {
  useEffect(() => {
    const k = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    if (open) window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/70 p-3 backdrop-blur-sm sm:items-center" onClick={onClose}>
      <div role="dialog" aria-modal="true" aria-label={title} className="card max-h-[90vh] w-full max-w-lg overflow-auto" onClick={(e) => e.stopPropagation()}>
        <div className="mb-3 flex items-center justify-between">
          <h3 className="text-base font-medium tracking-tight">{title}</h3>
          <button className="btn-ghost h-8 w-8 p-0" onClick={onClose} aria-label="Close">✕</button>
        </div>
        {children}
      </div>
    </div>
  );
}

/** Confirm dialog; with `needCode`, asks for a 2FA code (admin actions). */
export function Confirm({ open, title, body, danger, needCode, onCancel, onConfirm }: {
  open: boolean; title: string; body: ReactNode; danger?: boolean; needCode?: boolean;
  onCancel: () => void; onConfirm: (code: string, reason: string) => Promise<void> | void;
}) {
  const [code, setCode] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { if (open) { setCode(""); setReason(""); setErr(null); } }, [open]);
  return (
    <Modal open={open} title={title} onClose={onCancel}>
      <div className="space-y-3 text-sm">
        <div className="text-muted">{body}</div>
        <div>
          <label className="label" htmlFor="confirm-reason">Reason (saved in the log)</label>
          <input id="confirm-reason" className="input" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why are you doing this?" />
        </div>
        {needCode && (
          <div>
            <label className="label" htmlFor="confirm-code">2FA code</label>
            <input id="confirm-code" className="input num" inputMode="numeric" autoComplete="one-time-code" maxLength={8} value={code} onChange={(e) => setCode(e.target.value)} placeholder="123456" />
            <p className="mt-1 text-[11px] text-muted">Each code works once. If you just used one, wait for the next code (up to 30 s).</p>
          </div>
        )}
        <ErrorBox error={err} />
        <div className="flex justify-end gap-2">
          <button className="btn-ghost" onClick={onCancel}>Cancel</button>
          <button
            className={danger ? "btn-danger" : "btn-primary"}
            disabled={busy || (needCode && code.replace(/\D/g, "").length < 6)}
            onClick={async () => {
              setBusy(true); setErr(null);
              try { await onConfirm(code, reason); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
            }}
          >
            Confirm
          </button>
        </div>
      </div>
    </Modal>
  );
}

export function Tabs<T extends string>({ value, options, onChange }: { value: T; options: { value: T; label: string }[]; onChange: (v: T) => void }) {
  return (
    <div className="inline-flex flex-wrap gap-0.5 rounded-full border border-line bg-panel/60 p-0.5" role="tablist">
      {options.map((o) => (
        <button key={o.value} role="tab" aria-selected={o.value === value} onClick={() => onChange(o.value)}
          className={clsx("rounded-full px-3 py-1 font-mono text-[10.5px] uppercase tracking-[0.08em]", o.value === value ? "bg-fg text-ink" : "text-muted hover:text-fg")}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

export function Toggle({ checked, onChange, label, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: string; disabled?: boolean }) {
  return (
    <label className={clsx("flex cursor-pointer items-center gap-3 text-sm", disabled && "cursor-not-allowed opacity-60")}>
      <button type="button" role="switch" aria-checked={checked} aria-label={label} disabled={disabled} onClick={() => onChange(!checked)}
        className={clsx("relative h-6 w-11 rounded-full border transition", checked ? "border-up/60 bg-up/80" : "border-line2 bg-panel2")}>
        <span className={clsx("absolute top-0.5 h-4.5 w-4.5 rounded-full transition", checked ? "left-5.5 bg-ink" : "left-0.5 bg-fg")} />
      </button>
      {label}
    </label>
  );
}

export function Honest({ children }: { children?: ReactNode }) {
  return <p className="text-xs text-muted">{children ?? "Every rate shows its sample size and 95% confidence interval, after fees and slippage. Paper and live are never mixed."}</p>;
}

/**
 * A page's head, as in the references: a small numbered monospace label, then a two-tone title
 * (the statement in white, the explanation in grey), with controls on the right.
 */
export function PageHeader({ index, label, title, sub, actions }: {
  index?: string; label?: string; title: ReactNode; sub?: ReactNode; actions?: ReactNode;
}) {
  return (
    <header className="flex flex-wrap items-end justify-between gap-3 pb-1 pt-2 sm:pt-4">
      <div className="min-w-0">
        {(index || label) && (
          <div className="eyebrow mb-2 flex items-center gap-2">
            {index && <span className="text-faint">{index}</span>}
            {index && label && <span aria-hidden className="h-px w-5 bg-line2" />}
            {label && <span>{label}</span>}
          </div>
        )}
        <h1 className="page-title">
          {title}
          {sub && <span className="block text-muted">{sub}</span>}
        </h1>
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  );
}

/** The title part of a page head, for pages whose head row also holds controls. */
export function TitleBlock({ index, label, title, sub }: { index?: string; label?: string; title: ReactNode; sub?: ReactNode }) {
  return (
    <div className="mr-auto min-w-0 pt-2 sm:pt-4">
      {(index || label) && (
        <div className="eyebrow mb-2 flex items-center gap-2">
          {index && <span className="text-faint">{index}</span>}
          {index && label && <span aria-hidden className="h-px w-5 bg-line2" />}
          {label && <span>{label}</span>}
        </div>
      )}
      <h1 className="page-title">{title}{sub && <span className="block text-muted">{sub}</span>}</h1>
    </div>
  );
}
