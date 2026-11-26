import { describe, expect, it } from "vitest";
import { labelTables } from "../src/lib/stackTables";

describe("stacked tables on phones", () => {
  it("copies each column header onto its cells, following column spans", () => {
    document.body.innerHTML = `<table class="rt"><thead><tr><th>Time</th><th>Call</th><th>Right?</th></tr></thead>
      <tbody><tr><td>10:00</td><td>UP</td><td>yes</td></tr><tr><td colspan="2">both</td><td>no</td></tr></tbody></table>
      <table><thead><tr><th>Other</th></tr></thead><tbody><tr><td>x</td></tr></tbody></table>`;
    labelTables();
    const tds = [...document.querySelectorAll("table.rt td")].map((td) => td.getAttribute("data-label"));
    expect(tds).toEqual(["Time", "Call", "Right?", "Time", "Right?"]);
    expect(document.querySelector("table:not(.rt) td")?.hasAttribute("data-label")).toBe(false);
    expect(labelTables()).toBe(0);                     // nothing to change the second time
  });
});
