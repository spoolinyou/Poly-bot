import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clickTarget, installClickFx } from "../src/lib/clickFx";

describe("click feedback", () => {
  let off: () => void;
  beforeEach(() => { vi.useFakeTimers(); document.body.innerHTML = ""; off = installClickFx(); });
  afterEach(() => { off(); vi.useRealTimers(); });

  it("pulses a clicked button, then clears", () => {
    document.body.innerHTML = '<button id="b"><span id="inner">Go</span></button>';
    document.getElementById("inner")!.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    const b = document.getElementById("b")!;
    expect(b.classList.contains("tl-clicked")).toBe(true);
    vi.advanceTimersByTime(500);
    expect(b.classList.contains("tl-clicked")).toBe(false);
  });
  it("covers links, tabs and switches", () => {
    document.body.innerHTML = '<a id="a" href="/x">x</a><div id="t" role="tab"></div><div id="s" role="switch"></div>';
    for (const id of ["a", "t", "s"]) expect(clickTarget(document.getElementById(id))).not.toBeNull();
  });
  it("ignores disabled and non-interactive elements", () => {
    document.body.innerHTML = '<button id="d" disabled>x</button><div id="p">plain</div><div id="ad" role="button" aria-disabled="true"></div>';
    for (const id of ["d", "p", "ad"]) expect(clickTarget(document.getElementById(id))).toBeNull();
  });
  it("pulses on keyboard activation", () => {
    document.body.innerHTML = '<button id="b">Go</button>';
    const b = document.getElementById("b")!;
    b.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    expect(b.classList.contains("tl-clicked")).toBe(true);
  });
});
