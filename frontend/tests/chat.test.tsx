import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Body, type Msg } from "../src/pages/Chat";

const base: Msg = {
  id: 1, channel: "general", user: { id: 2, name: "Sam", role: "member", staff_badge: false }, body: "",
  created_at: "2026-11-03T00:00:00Z", edited_at: null, deleted: false, reply_to: null, reactions: [], pinned: false,
  attachments: [], links: [],
};

describe("chat message rendering", () => {
  it("renders HTML in messages as plain text", () => {
    const m = { ...base, body: '<img src=x onerror="alert(1)"><script>alert(2)</script>' };
    const { container } = render(<Body m={m} me="Ty" />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("script")).toBeNull();
    expect(container.textContent).toContain("<script>alert(2)</script>");
  });
  it("links only safe http(s) URLs and hides unsafe ones", () => {
    const m = { ...base, body: "rules https://docs.polymarket.us/x and https://po1ymarket.app/claim",
      links: [{ url: "https://docs.polymarket.us/x", safe: true }, { url: "https://po1ymarket.app/claim", safe: false }] };
    const { container } = render(<Body m={m} me="Ty" />);
    const anchors = [...container.querySelectorAll("a")];
    expect(anchors.map((a) => a.getAttribute("href"))).toEqual(["https://docs.polymarket.us/x"]);
    expect(anchors[0].getAttribute("rel")).toContain("noopener");
    expect(container.textContent).toContain("[link removed]");
  });
  it("highlights mentions of the viewer", () => {
    const { container } = render(<Body m={{ ...base, body: "hey @Ty look" }} me="Ty" />);
    expect(container.querySelector(".text-warn")?.textContent).toBe("@Ty");
  });
});
