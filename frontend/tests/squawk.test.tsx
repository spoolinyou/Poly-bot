import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import { fmtSetting, mmss, parseMmss, toInput } from "../src/lib/settings";
import { PnlCard } from "../src/pages/Squawk";

afterEach(() => cleanup());

describe("SquawkBot settings units", () => {
  it("shows seconds as min:sec and reads both forms back", () => {
    expect(mmss(300)).toBe("5:00");
    expect(mmss(15)).toBe("0:15");
    expect(fmtSetting("mmss", 1200)).toBe("20:00");
    expect(parseMmss("4:30")).toBe(270);
    expect(parseMmss("90")).toBe(90);
    expect(Number.isNaN(parseMmss("4:75"))).toBe(true);
    expect(toInput("price", "0.8")).toBe("80");
    expect(fmtSetting("price", 0.65)).toBe("65¢");
    expect(fmtSetting("ms", 1500)).toBe("1500 ms");
  });
});

const h = {
  n: 42, net_pnl: -3.21, wins: 34, win_rate: 0.81, win_ci: [0.67, 0.9] as [number, number], ev_trade: -0.076,
  ev_trade_ci: [-0.4, 0.25] as [number, number], ev_contract: -0.013, ev_contract_ci: [-0.07, 0.04] as [number, number],
  fees: 3.3, slippage: 0.4, max_drawdown: 9.1, profit_factor: 0.9, avg_price: 0.84, break_even: 0.86,
  stops: { n: 5, net_vs_hold: -1.2, saved: 2.0, cost: 3.2 }, exit_types: { RESOLVED_WIN: 33, STOP_FILLED: 5, RESOLVED_LOSS: 4 }, clusters: 30,
};

describe("the honest P&L card (rule 8)", () => {
  it("labels the source and slice and shows n, intervals, fees and the stops' effect", () => {
    render(<MemoryRouter><PnlCard title="SquawkBot · threshold" label="BACKTEST" slice="holdout" h={h} foot="settings abc" /></MemoryRouter>);
    expect(screen.getByText("BACKTEST")).toBeTruthy();
    expect(screen.getByText("holdout")).toBeTruthy();
    const card = screen.getByTestId("pnl-card").parentElement!.textContent!;
    expect(card).toContain("n = 42 trades");
    expect(card).toContain("95% CI 67.0%–90.0%");
    expect(card).toContain("break-even 86.0%");
    expect(card).toContain("Fees $3.30");
    expect(card).toContain("Stops 5");
    expect(card).toContain("Only 42 trades");
  });

  it("says so when there are no trades instead of showing zeros", () => {
    render(<MemoryRouter><PnlCard title="x" label="PAPER" h={{ ...h, n: 0 }} /></MemoryRouter>);
    expect(screen.getByText(/No closed trades/)).toBeTruthy();
  });
});
