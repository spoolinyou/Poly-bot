/** Settings helpers shared by the Settings and Backtest pages. */
export type S = Record<string, any>;
export type HelpEntry = { group: string; label: string; unit: string; what: string; higher: string; lower: string };

export function getPath(o: S, path: string): any {
  return path.split(".").reduce((a, k) => (a == null ? a : a[k]), o);
}

export function setPath(o: S, path: string, v: unknown): S {
  const keys = path.split(".");
  const out: S = structuredClone(o);
  let cur = out;
  keys.slice(0, -1).forEach((k) => { cur[k] = cur[k] ?? {}; cur = cur[k]; });
  cur[keys[keys.length - 1]] = v;
  return out;
}

const SCALED = new Set(["pct", "cents", "price"]);

/** Seconds as m:ss (the Settings page shows SquawkBot's times this way; they are stored in seconds). */
export function mmss(v: unknown): string {
  const n = Math.max(0, Math.round(Number(v)));
  if (!Number.isFinite(n)) return "";
  return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`;
}

/** "m:ss", "mm:ss" or plain seconds → seconds (NaN when it can't be read). */
export function parseMmss(text: string): number {
  const t = text.trim();
  const m = /^(\d{1,4}):([0-5]?\d)$/.exec(t);
  if (m) return Number(m[1]) * 60 + Number(m[2]);
  return /^\d+$/.test(t) ? Number(t) : NaN;
}

/** Value as typed in the input: percentages and cents are shown ×100. */
export function toInput(unit: string, v: unknown): string {
  const n = Number(v);
  if (!Number.isFinite(n)) return "";
  return String(SCALED.has(unit) ? +(n * 100).toFixed(4) : n);
}

export function fromInput(unit: string, text: string): number {
  const n = Number(text);
  return SCALED.has(unit) ? +(n / 100).toFixed(6) : n;
}

export function fmtSetting(unit: string, v: unknown): string {
  if (v == null) return "—";
  if (Array.isArray(v)) return v.length ? v.join(", ") : "none";
  if (typeof v === "boolean") return v ? "on" : "off";
  const n = Number(v);
  if (!Number.isFinite(n)) return String(v);
  switch (unit) {
    case "pct": return `${+(n * 100).toFixed(2)}%`;
    case "cents": return `${+(n * 100).toFixed(2)}¢`;
    case "price": return `${+(n * 100).toFixed(2)}¢`;
    case "mmss": return mmss(n);
    case "ms": return `${n} ms`;
    case "sigma": return `${n}σ`;
    case "seconds": return `${n} s`;
    case "usd": return `$${n}`;
    case "contracts": return `${n} contracts`;
    default: return String(n);
  }
}

/** Paths whose values differ between two settings objects, with labels. */
export function changedPaths(a: S, b: S, prefix = ""): string[] {
  const out: string[] = [];
  for (const k of new Set([...Object.keys(a ?? {}), ...Object.keys(b ?? {})])) {
    const p = prefix ? `${prefix}.${k}` : k;
    const x = a?.[k], y = b?.[k];
    if (x && y && typeof x === "object" && typeof y === "object" && !Array.isArray(x)) out.push(...changedPaths(x, y, p));
    else if (JSON.stringify(x) !== JSON.stringify(y)) out.push(p);
  }
  return out;
}
