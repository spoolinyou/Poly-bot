/** Shapes published by the Engine (engine/runner.py) and returned by the API. */
export type GridRow = {
  slug: string;
  asset: string;
  horizon: string;
  index: string;
  window_start_ms: number;
  window_end_ms: number;
  seconds_left: number;
  price_to_beat: string | null;
  ptb_source: string | null;
  /** The venue's 1 s index value: the rolling 60 s average that settles the market. It lags in a move. */
  index_value: string | null;
  index_age_ms: number | null;
  /** The live index price, estimated from the constituent exchanges. */
  live_value?: string | null;
  live_age_ms?: number | null;
  state: string;
  label: string;
  side: "UP" | "DOWN" | null;
  confidence: number | null;
  p_up: number | null;
  edge: number | null;
  reason: string;
  z: number | null;
  bid: string | null;
  ask: string | null;
  size: { usd: string; contracts: string; why: string } | null;
  traded: boolean;
  rule: string;
  settled: boolean;
  first_call?: CallRead | null;
  early_read?: CallRead | null;
  /** The model's call while a risk filter blocks trading (same as state otherwise). */
  call_state?: string;
  call_label?: string;
  /** Why trading is blocked right now, when it is. The call above still stands and is graded. */
  blocked?: string | null;
  /** How the previous window of the same coin and length ended (null result = still settling). */
  previous?: { slug: string; window_end_ms: number; side: "UP" | "DOWN" | null; call: string;
    result: "WIN" | "LOSS" | "VOID" | null; outcome: "UP" | "DOWN" | null; reversed: boolean } | null;
  /** The algorithm ensemble's vote (DECISIONS D38): seven algos over indicator groups, stacked. Null when
   *  there is no model yet, the vote is stale, or the window has not opened. Research stage, paper only. */
  ensemble?: EnsembleVote | null;
  ensemble_status?: string;
  flip?: FlipWatch | null;
  /** The window's first CALLED/LOCKED as the Engine saw it, for the lock-track gauge (D44). */
  gauge_call?: { ts: number; state: string; side: "UP" | "DOWN" | null; confidence: number | null; z: number | null } | null;
};

export type AlgoVote = { name: string; label: string; p_up: number; inputs: number; of: number; votes?: boolean;
  /** Its pull on the combined vote (combiner weight × its log-odds), its share of all the pull, and which side it pulls to. */
  pull?: number; share?: number; toward?: "UP" | "DOWN" | null };
export type EnsembleVote = {
  p_up: number; side: "UP" | "DOWN"; conf: number; agree: number; voting: number; algos: AlgoVote[];
  at: number; price: number | null; edge: number | null; trained_through?: number | null;
  /** False while warming up or with too few algos holding inputs: shown, never graded or traded. */
  usable?: boolean; why_not?: string; model?: string;
  /** Share of the combined pull toward UP, and toward the vote's side; how many algos pull each way. */
  weight_up?: number; weight_side?: number; pulling_up?: number; pulling_down?: number;
  /** Change in the vote's confidence over ~30 s (+ = firming). */
  trend_30s?: number;
};

/** Flip watch (D41): chance the call's side is behind at some point before the close, its trend, and
 *  seconds until it reaches the line at the current pace. */
export type FlipWatch = {
  side: "UP" | "DOWN"; conf: number; chance: number; trend_30s: number | null; toward: boolean | null;
  eta_s: number | null; level: "low" | "watch" | "high" | "behind";
};

/** One read of the call ledger: side, confidence, and when in the window (0–1). */
export type CallRead = { type: string; side: "UP" | "DOWN" | null; conf: number | null; frac: number | null; price: number | null };


export type GaugeThresholds = { lean: number; called: number; locked_confidence: number; locked_sigma: number };

export type Grid = { ts: number | null; markets: GridRow[]; delayed_s?: number; thresholds?: GaugeThresholds };

export type FeedRow = {
  feed: string;
  status: string;
  required: boolean;
  age_ms: number | null;
  latency_ms: number | null;
  p50_latency_ms?: number | null;
  msgs?: number;
  gaps?: number;
  expected_interval_ms?: number;
};

export type Feeds = {
  ts?: number;
  feeds: FeedRow[];
  clock_drift_ms?: number | null;
  api_errors_60s?: number;
  venue_latency_ms?: number | null;
  ws_mode?: string;
  heartbeat_ms?: number | null;
};

export type MarketLive = {
  slug: string;
  ts: number;
  bids: [string, string][];
  asks: [string, string][];
  trades: { t: number; p: string; q: string; s: string }[];
  fair_up: number | null;
  mean_close: number | null;
  sd_close: number | null;
  phase: string | null;
};

export type SignalMsg = {
  slug: string;
  state: string;
  label: string;
  side: string | null;
  confidence: number | null;
  asset: string;
  horizon: string;
  reason: string;
  /** ms when the Engine announced it */
  at?: number;
  /** for state RESOLVED: how the call was graded */
  result?: "WIN" | "LOSS" | "VOID";
  outcome?: string | null;
  reversed?: boolean;
  /** RESOLVED only: the call flipped at some point (today's tally counts it as wrong, D42); its first called side. */
  flipped?: boolean; first_side?: "UP" | "DOWN" | null;
};

export type Stats = {
  n: number;
  wins: number;
  win_rate: number | null;
  win_ci: [number, number] | null;
  pnl: string;
  fees: string;
  ev_per_trade: number | null;
  ev_ci: [number, number] | null;
  brier?: number | null;
  max_drawdown?: string | null;
};

export const HORIZON_LABEL: Record<string, string> = { "5m": "5 min", "15m": "15 min", "1h": "1 hour", "4h": "4 hours", "1d": "1 day" };
