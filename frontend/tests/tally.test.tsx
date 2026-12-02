import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { rateTone, TodayTally, type Tally } from "../src/components/TodayTally";
import { feedMark } from "../src/pages/Grid";

afterEach(cleanup);

const call = (i: number, win: boolean, flipped = false) => ({
  slug: `m${i}`, asset: "btc", horizon: "5m", window_end: "2026-11-26T10:00:00Z", side: "UP" as const, conf: 0.8,
  outcome: (win ? "UP" : "DOWN") as "UP" | "DOWN", flipped, win,
});
const tally: Tally = {
  n: 12, right: 9, accuracy: 0.75, ci: [0.47, 0.91], flipped: 1, day: "2026-11-26", tz: "America/Indiana/Indianapolis",
  rule: "Graded from the first CALLED signal.", horizons: [{ horizon: "5m", n: 12, right: 9, accuracy: 0.75, ci: null, flipped: 1 }],
  calls: [...Array.from({ length: 9 }, (_, i) => call(i, true)), call(9, false), call(10, false), call(11, false, true)],
};

describe("today's tally", () => {
  const withMarkets: Tally = { ...tally, markets: [
    { asset: "btc", horizon: "5m", n: 12, right: 9, accuracy: 0.75, ci: null, flipped: 1 },
    { asset: "btc", horizon: "15m", n: 3, right: 2, accuracy: 2 / 3, ci: null, flipped: 0 },
    { asset: "eth", horizon: "5m", n: 10, right: 5, accuracy: 0.5, ci: null, flipped: 0 },
  ] };
  it("shows one simple record per coin and timeframe, no marks and no combined total", () => {
    const { container } = render(<TodayTally t={withMarkets} />);
    expect(screen.getByText("9/12 · 75%")).toBeTruthy();
    expect(screen.getByText("2/3 · 67%")).toBeTruthy();
    expect(screen.getByText("5/10 · 50%")).toBeTruthy();
    expect(container.querySelectorAll("tbody tr").length).toBe(2);                 // BTC and ETH
    expect(container.querySelectorAll("thead th").length).toBe(3);                 // corner, 5m, 15m
    expect(container.textContent).not.toMatch(/[✓✕↺]/);
    expect(container.textContent).not.toContain("still open");
    expect(screen.getByText("—")).toBeTruthy();                                    // ETH 15m: nothing yet
  });
  it("colours each record: green from 75%, amber from 60%, red below, neutral under 10 calls", () => {
    expect(rateTone(0.8, 20)).toBe("good");
    expect(rateTone(0.65, 20)).toBe("ok");
    expect(rateTone(0.5, 20)).toBe("bad");
    expect(rateTone(0.9, 5)).toBe("none");
    render(<TodayTally t={withMarkets} />);
    expect(screen.getByText("5/10 · 50%").className).toContain("text-down");
  });
  it("keeps every coin and timeframe on screen from the first paint, so the box never grows", () => {
    const { container } = render(<TodayTally t={null} assets={["eth", "btc"]} horizons={["15m", "5m"]} />);
    expect(container.querySelectorAll("tbody tr").length).toBe(2);
    expect(container.querySelectorAll("thead th").length).toBe(3);
    expect(container.querySelectorAll("tbody td span.text-muted").length).toBe(4);   // a dash in every cell
  });
  it("says so when nothing has settled yet today", () => {
    render(<TodayTally t={{ ...tally, n: 0, right: 0, accuracy: null, ci: null, flipped: 0, horizons: [], markets: [], calls: [] }} />);
    expect(screen.getByText(/No called signal has settled yet today/)).toBeTruthy();
  });
});

describe("feed marks", () => {
  it("a flip is never a win, even when the result was graded a win", () => {
    expect(feedMark({ result: "WIN", flipped: true })).toBe("flipped");
    expect(feedMark({ result: "WIN" })).toBe("win");
    expect(feedMark({ result: "LOSS" })).toBe("loss");
    expect(feedMark({ result: "VOID" })).toBe("void");
  });
});
