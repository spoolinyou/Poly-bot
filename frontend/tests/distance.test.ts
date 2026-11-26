import { describe, expect, it } from "vitest";
import { distance } from "../src/pages/Grid";
import type { GridRow } from "../src/lib/types";

const row = (over: Partial<GridRow>): GridRow =>
  ({ price_to_beat: "87000.00", index_value: "87013.00", live_value: "87026.50", live_age_ms: 400, z: 0.8, ...over }) as GridRow;

describe("distance from the price to beat", () => {
  it("shows the live price's distance next to the 60 s average's (the average trails in a move)", () => {
    const d = distance(row({}));
    expect(d.live).toBeCloseTo(26.5);
    expect(d.avg).toBeCloseTo(13);
  });
  it("hides a stale live price instead of showing an old distance", () => {
    expect(distance(row({ live_age_ms: 9000 })).live).toBeNull();
    expect(distance(row({ live_value: null })).live).toBeNull();
  });
  it("shows nothing before the price to beat is known", () => {
    expect(distance(row({ price_to_beat: null }))).toEqual({ live: null, avg: null, sigma: null });
  });
});
