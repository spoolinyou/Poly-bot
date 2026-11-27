import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Spark } from "../src/components/TileGraphs";
import { GraphsEditor, normalize } from "../src/pages/Board";

afterEach(cleanup);

describe("board tile graphs", () => {
  it("keeps only known graph types and at most four", () => {
    const l = normalize({ cols: 2, rows: 2, tiles: [{ id: "a", asset: "btc", horizon: "5m", w: 1, h: 1,
      graphs: ["price", "candles", "sides", "pup", "algos", "price"] as never }] });
    expect(l.tiles[0].graphs).toEqual(["price", "sides", "pup", "algos"]);
    expect(normalize({ cols: 1, rows: 1, tiles: [{ id: "b", asset: "eth", horizon: "5m", w: 1, h: 1 }] }).tiles[0].graphs).toEqual([]);
  });
  it("adds, retypes and removes graphs, up to four", () => {
    const change = vi.fn();
    const { rerender } = render(<GraphsEditor graphs={["price"]} onChange={change} />);
    fireEvent.click(screen.getByText("+ Add graph"));
    expect(change).toHaveBeenLastCalledWith(["price", "pup"]);
    fireEvent.change(screen.getByLabelText("Graph 1 type"), { target: { value: "sides" } });
    expect(change).toHaveBeenLastCalledWith(["sides"]);
    fireEvent.click(screen.getByLabelText("Remove graph 1"));
    expect(change).toHaveBeenLastCalledWith([]);
    rerender(<GraphsEditor graphs={["price", "pup", "sides", "algos"]} onChange={change} />);
    expect(screen.queryByText("+ Add graph")).toBeNull();
    expect(screen.getByText("Graphs (4/4)")).toBeTruthy();
  });
  it("draws a line with its last value, or says it is still collecting", () => {
    const { container } = render(<Spark fmt={(v) => v.toFixed(0)} refY={5} lines={[{ label: "a", color: "#fff", pts: [[1, 2], [2, 4], [3, 9]] }]} />);
    expect(container.querySelectorAll("polyline").length).toBe(1);
    expect(container.textContent).toContain("9");
    cleanup();
    render(<Spark fmt={(v) => String(v)} lines={[{ label: "a", color: "#fff", pts: [[1, 2]] }]} />);
    expect(screen.getByText("collecting…")).toBeTruthy();
  });
});
