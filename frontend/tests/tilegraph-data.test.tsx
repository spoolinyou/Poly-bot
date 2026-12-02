import { cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GridRow } from "../src/lib/types";

afterEach(cleanup);
const now = Date.now();
const start = now - 120_000;
const series = {
  index: Array.from({ length: 120 }, (_, i) => [start + i * 1000, 87000 + i]),
  spot: Array.from({ length: 120 }, (_, i) => [start + i * 1000, 87010 + i]),
  fair: Array.from({ length: 60 }, (_, i) => [start + i * 2000, 0.5 + i / 200, 0.5 + i / 250, 0.55 + i / 300]),
  book: Array.from({ length: 60 }, (_, i) => [start + i * 2000, 0.48 + i / 250, 0.5 + i / 250]),
};
vi.mock("../src/lib/api", async (orig) => ({ ...(await orig<typeof import("../src/lib/api")>()), get: vi.fn(() => Promise.resolve(series)) }));

const row = { slug: "btc-live", asset: "btc", horizon: "5m", window_start_ms: start, window_end_ms: start + 300_000,
  price_to_beat: "87000", index_value: "87120", live_value: "87125", live_age_ms: 100, p_up: 0.8, bid: "0.7", ask: "0.72",
  ensemble: null } as unknown as GridRow;

describe("tile graph with recorded history", () => {
  for (const kind of ["price", "pup", "sides", "algos"] as const) {
    it(`draws ${kind}`, async () => {
      const { TileGraph } = await import("../src/components/TileGraphs");
      const { container, rerender } = render(<TileGraph r={row} kind={kind} />);
      await new Promise((r) => setTimeout(r, 20));
      rerender(<TileGraph r={{ ...row }} kind={kind} />);
      await waitFor(() => expect(container.querySelectorAll("polyline").length).toBeGreaterThan(0));
    });
  }
  it("shows each line's latest value in the legend", async () => {
    const { TileGraph } = await import("../src/components/TileGraphs");
    const { container } = render(<TileGraph r={{ ...row }} kind="pup" />);
    await waitFor(() => expect(container.textContent).toContain("80%"));
  });
});
