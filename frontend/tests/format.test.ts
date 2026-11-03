import { describe, expect, it } from "vitest";
import { cents, ci, countdown, pct, usd } from "../src/lib/format";

describe("format helpers", () => {
  it("formats countdowns", () => {
    expect(countdown(0)).toBe("0:00");
    expect(countdown(65)).toBe("1:05");
    expect(countdown(3725)).toBe("1:02:05");
  });
  it("never invents numbers for missing values", () => {
    expect(pct(null)).toBe("—");
    expect(usd(undefined)).toBe("—");
    expect(cents(null)).toBe("—");
    expect(ci(null)).toBe("—");
  });
  it("shows signs and units", () => {
    expect(pct(0.756)).toBe("75.6%");
    expect(cents(0.021)).toBe("+2.1¢");
    expect(cents(-0.005)).toBe("−0.5¢");
    expect(usd(-12.5)).toBe("−$12.50");
    expect(ci([0.61, 0.79])).toBe("61.0%–79.0%");
  });
});
