import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { EnsemblePanel, VoteStrip, FlipWatchLine, WeightBar } from "../src/pages/Grid";
import type { EnsembleVote } from "../src/lib/types";

afterEach(cleanup);

// 3 algos pull UP with 15% of the weight in all; 1 pulls DOWN with 30%; others share the rest.
const algos = [
  { name: "a", label: "Trend", toward: "UP", share: 0.05 }, { name: "b", label: "Oscillators", toward: "UP", share: 0.05 },
  { name: "c", label: "Streak", toward: "UP", share: 0.05 }, { name: "d", label: "Position", toward: "DOWN", share: 0.30 },
  { name: "e", label: "Crowd drift", toward: "DOWN", share: 0.55 },
].map((a) => ({ ...a, p_up: a.toward === "UP" ? 0.6 : 0.3, inputs: 3, of: 3, votes: true, pull: 0 })) as EnsembleVote["algos"];
const vote: EnsembleVote = { p_up: 0.3, side: "DOWN", conf: 0.7, agree: 2, voting: 5, algos, at: Date.now(), price: 0.6,
  edge: 0.01, usable: true, weight_up: 0.15, weight_side: 0.85, pulling_up: 3, pulling_down: 2 };

describe("vote weights", () => {
  it("shows the share of the weight on each side, not just a head count", () => {
    render(<WeightBar wUp={0.15} nUp={3} nDown={2} />);
    expect(screen.getByText(/UP 15%/)).toBeTruthy();
    expect(screen.getByText(/DOWN 85%/)).toBeTruthy();
    expect(screen.getByText(/3 algos/)).toBeTruthy();
  });
  it("draws one segment per algo, as wide as its share, coloured by the side it pulls to", () => {
    const { container } = render(<EnsemblePanel v={vote} status="ok" />);
    expect(screen.getByText("2/5 agree")).toBeTruthy();
    const segs = [...container.querySelectorAll("[role=img] > div")] as HTMLElement[];
    expect(segs.length).toBe(5);
    expect(segs.slice(0, 3).every((d) => d.className.includes("bg-up"))).toBe(true);           // UP segments first
    expect(segs[4].style.flexGrow).toBe("0.55");                                               // the 55% DOWN algo, last and widest
    expect(segs[4].getAttribute("title")).toMatch(/Crowd drift: pulls DOWN with 55% of the weight/);
    expect(container.textContent).not.toContain("Biggest pulls");
  });
});

describe("weight bar with all thirteen algos", () => {
  it("draws every algo, including ones the combiner gives almost no weight", () => {
    const algos = Array.from({ length: 13 }, (_, i) => ({
      name: `a${i}`, label: `Algo ${i}`, p_up: 0.6, inputs: 4, of: 4, votes: true,
      share: i < 3 ? 0 : 0.1, toward: (i % 2 ? "UP" : "DOWN") as "UP" | "DOWN" }));
    const { container } = render(<VoteStrip algos={algos} />);
    const segs = [...container.querySelectorAll("[role=img] > div")] as HTMLElement[];
    expect(segs.length).toBe(13);
    const thin = segs.filter((d) => d.getAttribute("title")?.includes("almost no weight"));
    expect(thin.length).toBe(3);
    expect(thin.every((d) => d.className.includes("bg-line") && d.style.minWidth === "3px")).toBe(true);
  });
});

describe("flip watch", () => {
  it("warns when a flip is likely or close", () => {
    render(<FlipWatchLine f={{ side: "UP", conf: 0.8, chance: 0.4, trend_30s: -0.05, toward: true, eta_s: 40, level: "high" }} />);
    expect(screen.getByText("FLIP RISK")).toBeTruthy();
    expect(screen.getByText(/Flip chance 40%.*~40 s at this pace/)).toBeTruthy();
  });
  it("says when the call's side is already behind", () => {
    render(<FlipWatchLine f={{ side: "DOWN", conf: 0.4, chance: 1, trend_30s: -0.1, toward: true, eta_s: null, level: "behind" }} />);
    expect(screen.getByText(/DOWN is behind the price to beat now/)).toBeTruthy();
  });
  it("is quiet when the call is safe", () => {
    const { container } = render(<FlipWatchLine f={{ side: "UP", conf: 0.97, chance: 0.06, trend_30s: 0.01, toward: false, eta_s: null, level: "low" }} />);
    expect(container.textContent).toMatch(/Flip chance 6% before the close · moving away from the line/);
    expect(container.textContent).not.toContain("FLIP RISK");
  });
});
