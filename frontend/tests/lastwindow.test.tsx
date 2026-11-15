import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { LastWindow } from "../src/pages/Grid";

const base = { slug: "btc-5m", window_end_ms: Date.UTC(2026, 10, 13, 15, 5), outcome: null, reversed: false };

describe("how the previous window ended, under the live card", () => {
  afterEach(cleanup);
  it("says the last call and whether it was right", () => {
    render(<LastWindow p={{ ...base, side: "UP", call: "LOCKED", result: "WIN", outcome: "UP" }} />);
    const t = document.body.textContent ?? "";
    expect(t).toContain("▲ UP");
    expect(screen.getByText(/right/)).toBeTruthy();
  });
  it("says settling until the venue has graded it", () => {
    render(<LastWindow p={{ ...base, side: "DOWN", call: "CALLED", result: null }} />);
    expect(document.body.textContent).toContain("settling");
  });
  it("calls a reversed call wrong", () => {
    render(<LastWindow p={{ ...base, side: "DOWN", call: "FLIPPED", result: "LOSS", outcome: "DOWN", reversed: true }} />);
    expect(document.body.textContent).toContain("wrong (flipped)");
  });
  it("says no call when there was none, and how the window went", () => {
    render(<LastWindow p={{ ...base, side: null, call: "LEAN", result: "VOID", outcome: "UP" }} />);
    const t = document.body.textContent ?? "";
    expect(t).toContain("no call");
    expect(t).toContain("went UP");
  });
  it("shows nothing when there is no previous window", () => {
    const { container } = render(<LastWindow p={null} />);
    expect(container.textContent).toBe("");
  });
});
