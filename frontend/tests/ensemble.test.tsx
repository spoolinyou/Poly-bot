import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { EnsemblePanel } from "../src/pages/Grid";
import type { EnsembleVote } from "../src/lib/types";

const vote: EnsembleVote = {
  p_up: 0.22, side: "DOWN", conf: 0.78, agree: 5, voting: 6, at: Date.now(), price: 0.41, edge: 0.03,
  algos: ["trend", "oscillators", "position", "order_flow", "momentum", "custom", "streak"].map((n, i) => ({
    name: n, label: n, p_up: i === 0 ? 0.6 : 0.3, inputs: i === 6 ? 0 : 3, of: 3,
  })),
};

afterEach(cleanup);

describe("EnsemblePanel", () => {
  it("shows the side, how many algos agree (weight on hover) and the weight strip, no extra text", () => {
    const { container } = render(<EnsemblePanel v={{ ...vote, weight_up: 0.2, weight_side: 0.8 }} status="ok" />);
    expect(screen.getByText(/DOWN 78%/)).toBeTruthy();
    expect(screen.getByText("5/6 agree")).toBeTruthy();
    expect(screen.getByText("5/6 agree").getAttribute("title")).toContain("80% of the vote's weight");
    expect(container.textContent).not.toContain("Biggest pulls");
    expect(container.querySelectorAll("[aria-label=\"Each algorithm's P(Up)\"] > div").length).toBe(7);   // no weights: old columns
  });
  it("says why there is no vote instead of showing nothing", () => {
    render(<EnsemblePanel v={null} status="waiting for the first research run" />);
    expect(screen.getByText(/waiting for the first research run/)).toBeTruthy();
  });
  it("says a warming-up vote is not counted instead of showing it as a call", () => {
    render(<EnsemblePanel v={{ ...vote, usable: false, why_not: "warming up: 40% of the last 3 h of spot data held" }} status="ok" />);
    expect(screen.getByText(/warming up: 40%/)).toBeTruthy();
    expect(screen.queryByText(/DOWN 78%/)).toBeNull();
  });
  it("stays quiet before the window opens", () => {
    const { container } = render(<EnsemblePanel v={null} status="ok" pre />);
    expect(container.textContent).toBe("");
  });
});
