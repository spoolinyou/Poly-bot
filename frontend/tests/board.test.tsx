import { describe, expect, it } from "vitest";
import { DEFAULT_THRESHOLDS, lockProgress, sideConfidence, sideSigma } from "../src/components/Gauges";
import { DEFAULT_LAYOUT, densityFor, normalize, pickMarket } from "../src/pages/Board";
import type { GridRow } from "../src/lib/types";

const row = (p: Partial<GridRow>): GridRow => ({
  slug: "s", asset: "btc", horizon: "5m", index: "", window_start_ms: 0, window_end_ms: 300_000, seconds_left: 100,
  price_to_beat: "1", ptb_source: null, index_value: "1", index_age_ms: 0, state: "WATCHING", label: "", side: null,
  confidence: null, p_up: null, edge: null, reason: "", z: null, bid: null, ask: null, size: null, traded: true,
  rule: "RECOGNIZED", settled: false, ...p,
});

describe("lock progress gauge", () => {
  const th = DEFAULT_THRESHOLDS;
  it("is 0 at a coin flip and 1 when LOCKED", () => {
    expect(lockProgress(0.5, 0, "WATCHING", th)).toBe(0);
    expect(lockProgress(0.8, 1, "LOCKED", th)).toBe(1);
  });
  it("hits the CALLED mark at the called threshold", () => {
    expect(lockProgress(th.called, 0, "CALLED", th)).toBeCloseTo(0.45);
  });
  it("the call-to-lock leg moves by the weaker of confidence and σ", () => {
    const highConfLowSigma = lockProgress(0.97, 1.5, "CALLED", th);
    expect(highConfLowSigma).toBeCloseTo(0.45 + 0.55 * 0.5);
  });
  it("is monotonic in confidence", () => {
    let prev = -1;
    for (let c = 0.5; c <= 0.97; c += 0.01) { const p = lockProgress(c, 5, "CALLED", th); expect(p).toBeGreaterThanOrEqual(prev); prev = p; }
  });
  it("reads confidence and σ in the direction of the call", () => {
    expect(sideConfidence({ confidence: null, p_up: 0.2 })).toBeCloseTo(0.8);
    expect(sideSigma({ z: -2, side: "DOWN", p_up: 0.1 })).toBe(2);
  });
});

describe("board layout", () => {
  it("fewer columns → more detail", () => {
    expect(densityFor({ w: 1, h: 1 }, 2, 2)).toBe("full");
    expect(densityFor({ w: 1, h: 1 }, 3, 2)).toBe("full");
    expect(densityFor({ w: 1, h: 1 }, 4, 3)).toBe("compact");
    expect(densityFor({ w: 1, h: 1 }, 6, 4)).toBe("mini");
    expect(densityFor({ w: 3, h: 2 }, 6, 4)).toBe("full");
  });
  it("normalize clamps sizes into the grid", () => {
    const n = normalize({ cols: 99, rows: 0, tiles: [{ id: "x", asset: "btc", horizon: "5m", w: 50, h: 9 }] });
    expect(n.cols).toBe(6); expect(n.rows).toBe(1);
    expect(n.tiles[0].w).toBe(6); expect(n.tiles[0].h).toBe(1);
    expect(normalize(DEFAULT_LAYOUT).tiles[0]).toMatchObject({ asset: "btc", horizon: "5m" });
  });
  it("picks the open window ending soonest, ignoring settled ones and other markets", () => {
    const rows = [
      row({ slug: "next", window_start_ms: 300_000, window_end_ms: 600_000 }),
      row({ slug: "now", window_start_ms: 0, window_end_ms: 300_000 }),
      row({ slug: "old", window_start_ms: -300_000, window_end_ms: 0, settled: true }),
      row({ slug: "eth", asset: "eth" }),
    ];
    expect(pickMarket(rows, "btc", "5m", 100_000)?.slug).toBe("now");
    expect(pickMarket(rows, "btc", "5m", 310_000)?.slug).toBe("next");
    expect(pickMarket(rows, "sol", "5m", 0)).toBeNull();
  });
});

describe("first-call tick from the Engine", () => {
  it("places the tick from the recorded first call, in the call's direction", async () => {
    const { firstCallProgress } = await import("../src/components/Gauges");
    expect(firstCallProgress({ gauge_call: null }, DEFAULT_THRESHOLDS)).toBeNull();
    const up = firstCallProgress({ gauge_call: { ts: 1, state: "CALLED", side: "UP", confidence: 0.75, z: 0 } }, DEFAULT_THRESHOLDS);
    expect(up).toBeCloseTo(0.45);
    const down = firstCallProgress({ gauge_call: { ts: 1, state: "CALLED", side: "DOWN", confidence: 0.97, z: -3 } }, DEFAULT_THRESHOLDS);
    expect(down).toBeCloseTo(1);
    expect(firstCallProgress({ gauge_call: { ts: 1, state: "LOCKED", side: "UP", confidence: 0.99, z: 4 } }, DEFAULT_THRESHOLDS)).toBe(1);
  });
});
