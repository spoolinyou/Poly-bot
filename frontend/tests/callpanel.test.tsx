import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { CallPanel } from "../src/components/ui";

describe("call panel", () => {
  afterEach(cleanup);
  it("shows the called side, confidence and when it was first called", () => {
    render(<CallPanel state="CALLED" side="UP" confidence={0.78} pUp={0.78} firstCall={{ type: "called", side: "UP", conf: 0.76, frac: 0.23 }} />);
    expect(screen.getByText("▲ UP")).toBeTruthy();
    expect(screen.getByText("78%")).toBeTruthy();
    expect(screen.getByTestId("call-panel").textContent).toContain("first CALLED UP 76% at 23% of the window");
  });
  it("shows a lean from P(Up) when there is no call, and says it isn't a call", () => {
    render(<CallPanel state="LEAN" side={null} confidence={null} pUp={0.36} />);
    expect(screen.getByText("▼ DOWN")).toBeTruthy();
    expect(screen.getByText("64%")).toBeTruthy();
    expect(screen.getByTestId("call-panel").textContent).toContain("Leaning only — not a call");
  });
  it("keeps the call visible when a risk filter pauses trading", () => {
    render(<CallPanel state="NO_TRADE_RISK" callState="CALLED" blockedWhy="wide spread (9¢)" side="UP" confidence={0.84} pUp={0.84} />);
    expect(screen.getByText("▲ UP")).toBeTruthy();
    expect(screen.getByText("84%")).toBeTruthy();
    const text = screen.getByTestId("call-panel").textContent ?? "";
    expect(text).toContain("CALLED — the bot is confident");
    expect(screen.getByTestId("trade-paused").textContent).toContain("trading paused: wide spread (9¢)");
    expect(text).not.toContain("No trade right now");
  });
  it("says a clear direction with no edge is a call without a trade", () => {
    render(<CallPanel state="NO_TRADE_NO_EDGE" side="DOWN" confidence={0.9} pUp={0.1} />);
    expect(screen.getByTestId("call-panel").textContent).toContain("the price already reflects it");
  });
  it("says why there is no trade when halted", () => {
    render(<CallPanel state="HALTED" side={null} confidence={null} pUp={null} />);
    expect(screen.getByTestId("call-panel").textContent).toContain("No trade right now");
  });
});
