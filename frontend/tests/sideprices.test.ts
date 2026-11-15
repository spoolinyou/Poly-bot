import { describe, expect, it } from "vitest";
import { buyPrice, type Quote } from "../src/components/SidePrices";

describe("price to buy a side", () => {
  const book: Quote[] = [[1000, 0.4, 0.42], [2000, 0.55, 0.58], [3000, null, 0.9]];
  it("UP costs the ask, DOWN costs 1 − the bid, at the last quote before the call", () => {
    expect(buyPrice(book, 2500, "UP")).toBe(0.58);
    expect(buyPrice(book, 2500, "DOWN")).toBeCloseTo(0.45);
    expect(buyPrice(book, 1000, "UP")).toBe(0.42);
  });
  it("is unknown before the first quote or when that side has no quote", () => {
    expect(buyPrice(book, 500, "UP")).toBeNull();
    expect(buyPrice(book, 3500, "DOWN")).toBeNull();
    expect(buyPrice(book, 3500, null)).toBeNull();
  });
});
