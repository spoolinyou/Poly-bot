import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DEFAULT_LAYOUT, PREF_PATH, useAccountLayout, type BoardLayout } from "../src/pages/Board";

const server: BoardLayout = { cols: 2, rows: 1, tiles: [{ id: "x", asset: "eth", horizon: "15m", w: 1, h: 1 }] };
let calls: { method: string; url: string; body?: unknown }[];
let stored: BoardLayout | null;

beforeEach(() => {
  calls = []; stored = null; localStorage.clear();
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, url, body });
    if (method === "PUT") stored = body;
    return new Response(JSON.stringify(method === "GET" ? { value: stored } : { value: body }), { status: 200 });
  }));
});
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("board layout follows the account", () => {
  it("loads the account's layout over the local copy", async () => {
    stored = server;
    const { result } = renderHook(() => useAccountLayout(1));
    await waitFor(() => expect(result.current.sync).toBe("saved"));
    expect(result.current.layout.tiles[0].asset).toBe("eth");
    expect(localStorage.getItem("ticklock.board.v1:1")).toContain("eth");
  });

  it("uploads the existing local layout the first time an account has none", async () => {
    localStorage.setItem("ticklock.board.v1", JSON.stringify(server));      // pre-account browser copy
    const { result } = renderHook(() => useAccountLayout(2));
    await waitFor(() => expect(result.current.sync).toBe("saved"));
    expect(calls.some((c) => c.method === "PUT" && c.url === PREF_PATH)).toBe(true);
    expect(stored?.tiles[0].asset).toBe("eth");
  });

  it("debounces saves to one PUT", async () => {
    stored = DEFAULT_LAYOUT;
    const { result } = renderHook(() => useAccountLayout(3));
    await waitFor(() => expect(result.current.sync).toBe("saved"));
    calls = [];
    act(() => { result.current.setLayout({ ...result.current.layout, cols: 4 }); });
    act(() => { result.current.setLayout({ ...result.current.layout, cols: 5 }); });
    expect(result.current.sync).toBe("saving");
    await waitFor(() => expect(result.current.sync).toBe("saved"), { timeout: 2000 });
    const puts = calls.filter((c) => c.method === "PUT");
    expect(puts).toHaveLength(1);
    expect((puts[0].body as BoardLayout).cols).toBe(5);
  });

  it("keeps the local copy and says so when the server can't be reached", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "down" }), { status: 503 })));
    const { result } = renderHook(() => useAccountLayout(4));
    await waitFor(() => expect(result.current.sync).toBe("error"));
    expect(result.current.layout.cols).toBe(DEFAULT_LAYOUT.cols);
  });
});
