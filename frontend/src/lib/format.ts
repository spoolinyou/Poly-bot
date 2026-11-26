export const pct = (x: number | null | undefined, d = 1) => (x == null || Number.isNaN(x) ? "—" : `${(x * 100).toFixed(d)}%`);
export const cents = (x: number | null | undefined) => (x == null ? "—" : `${x >= 0 ? "+" : "−"}${Math.abs(x * 100).toFixed(1)}¢`);
export const usd = (x: number | string | null | undefined, d = 2) => {
  if (x == null || x === "") return "—";
  const n = typeof x === "string" ? Number(x) : x;
  if (Number.isNaN(n)) return "—";
  return `${n < 0 ? "−" : ""}$${Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d })}`;
};
export const num = (x: number | string | null | undefined, d = 2) => {
  if (x == null || x === "") return "—";
  const n = typeof x === "string" ? Number(x) : x;
  return Number.isNaN(n) ? "—" : n.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
};
export function countdown(seconds: number): string {
  if (seconds <= 0) return "0:00";
  const s = Math.floor(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}` : `${m}:${String(sec).padStart(2, "0")}`;
}
export const ago = (iso: string | number | null | undefined) => {
  if (!iso) return "—";
  const t = typeof iso === "number" ? iso : Date.parse(iso);
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 60) return `${Math.floor(s)}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
};
/** Times are shown on a 12-hour clock (3:05:10 PM) in the viewer's own time zone. */
export const time = (iso: string | number) => new Date(iso).toLocaleString(undefined, { hour12: true });
export const clock = (t: string | number, seconds = true) =>
  new Date(t).toLocaleTimeString(undefined, { hour12: true, hour: "numeric", minute: "2-digit", ...(seconds ? { second: "2-digit" } : {}) });
export const ci = (c: [number, number] | number[] | null | undefined) => (c ? `${pct(c[0])}–${pct(c[1])}` : "—");
