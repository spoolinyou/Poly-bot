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
  it("shows right / called and the share, with one mark per call", () => {
    const { container } = render(<TodayTally t={tally} open={2} />);
    expect(screen.getByText("9/12")).toBeTruthy();
    expect(screen.getByText("75%")).toBeTruthy();
    expect(container.textContent).toContain("1 flipped");
    expect(container.textContent).toContain("2 calls still open");
    const marks = container.querySelectorAll("[aria-label='Each call today, oldest first'] > span");
    expect(marks.length).toBe(12);
    expect([...marks].map((m) => m.textContent).join("")).toBe("✓✓✓✓✓✓✓✓✓✕✕↺");
  });
  it("colours the rate: green from 75%, amber from 60%, red below, neutral under 10 calls", () => {
    expect(rateTone(0.8, 20)).toBe("good");
    expect(rateTone(0.65, 20)).toBe("ok");
    expect(rateTone(0.5, 20)).toBe("bad");
    expect(rateTone(0.9, 5)).toBe("none");
  });
  it("says so when nothing has settled yet today", () => {
    render(<TodayTally t={{ ...tally, n: 0, right: 0, accuracy: null, ci: null, flipped: 0, horizons: [], calls: [] }} />);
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
