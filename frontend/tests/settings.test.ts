import { describe, expect, it } from "vitest";
import { changedPaths, fmtSetting, fromInput, getPath, setPath, toInput } from "../src/lib/settings";

describe("settings helpers", () => {
  it("shows percentages and cents ×100 and stores them as fractions", () => {
    expect(toInput("pct", 0.75)).toBe("75");
    expect(fromInput("pct", "72.5")).toBe(0.725);
    expect(toInput("cents", "0.02")).toBe("2");
    expect(fromInput("cents", "3")).toBe(0.03);
    expect(toInput("sigma", 3)).toBe("3");
    expect(fromInput("contracts", "20")).toBe(20);
  });
  it("formats values with their unit", () => {
    expect(fmtSetting("pct", 0.03)).toBe("3%");
    expect(fmtSetting("cents", 0.02)).toBe("2¢");
    expect(fmtSetting("list", ["5m", "15m"])).toBe("5m, 15m");
    expect(fmtSetting("bool", false)).toBe("off");
  });
  it("edits nested paths without mutating the original and lists what changed", () => {
    const a = { thresholds: { called: 0.75, lean: 0.55 }, windows: ["5m"] };
    const b = setPath(a, "thresholds.called", 0.8);
    expect(getPath(a, "thresholds.called")).toBe(0.75);
    expect(getPath(b, "thresholds.called")).toBe(0.8);
    expect(changedPaths(a, setPath(b, "windows", ["5m", "1h"]))).toEqual(["thresholds.called", "windows"]);
  });
});
