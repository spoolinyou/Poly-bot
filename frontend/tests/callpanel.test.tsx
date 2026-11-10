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
  it("says why there is no trade when halted", () => {
    render(<CallPanel state="HALTED" side={null} confidence={null} pUp={null} />);
    expect(screen.getByTestId("call-panel").textContent).toContain("No trade right now");
  });
});
