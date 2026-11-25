import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { EnsemblePanel } from "../src/pages/Grid";
import type { EnsembleVote } from "../src/lib/types";

const vote: EnsembleVote = {
  p_up: 0.22, side: "DOWN", conf: 0.78, agree: 5, voting: 6, at: Date.now(), price: 0.41, edge: 0.03,
  algos: ["trend", "oscillators", "position", "order_flow", "momentum", "custom", "streak"].map((n, i) => ({
    name: n, label: n, p_up: i === 0 ? 0.6 : 0.3, inputs: i === 6 ? 0 : 3, of: 3,
  })),
};

describe("EnsemblePanel", () => {
  it("shows the combined side, how many algos agree, and one bar per algo", () => {
    const { container } = render(<EnsemblePanel v={vote} status="ok" />);
    expect(screen.getByText(/DOWN 78%/)).toBeTruthy();
    expect(screen.getByText("5/6 agree")).toBeTruthy();
    expect(container.querySelectorAll("[aria-label=\"Each algorithm's P(Up)\"] > div").length).toBe(7);
  });
  it("says why there is no vote instead of showing nothing", () => {
    render(<EnsemblePanel v={null} status="waiting for the first research run" />);
    expect(screen.getByText(/waiting for the first research run/)).toBeTruthy();
  });
  it("stays quiet before the window opens", () => {
    const { container } = render(<EnsemblePanel v={null} status="ok" pre />);
    expect(container.textContent).toBe("");
  });
});
