import { describe, expect, it } from "vitest";
import { STATE_STYLE, resultLabel } from "../src/lib/states";

describe("how a settled call is shown", () => {
  it("says right, wrong or no call", () => {
    expect(resultLabel("WIN").text).toBe("right");
    expect(resultLabel("LOSS").text).toBe("wrong");
    expect(resultLabel("VOID").text).toBe("no call");
    expect(resultLabel("VOID").title).toMatch(/No call to grade/);
  });
  it("explains a call that reversed and never came back", () => {
    const r = resultLabel("LOSS", "UP", "DOWN");
    expect(r.text).toBe("wrong (flipped)");
    expect(r.title).toMatch(/reversed from UP to DOWN and never came back/);
    expect(r.title).toMatch(/whatever the outcome/);
  });
  it("never calls a reversed call right", () => {
    expect(resultLabel("WIN", "UP", "DOWN").text).toBe("wrong (flipped)");
    expect(resultLabel("WIN", null).text).toBe("right");
    expect(resultLabel("LOSS", undefined, "DOWN").text).toBe("wrong");
  });
  it("tells members what FLIPPED means for the result", () => {
    expect(STATE_STYLE.FLIPPED.help).toMatch(/graded wrong/);
  });
});
