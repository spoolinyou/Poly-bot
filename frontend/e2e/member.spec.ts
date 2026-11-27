import { expect, test } from "@playwright/test";
import { authFile, openAs, watchConsole } from "./helpers";

test.use({ storageState: authFile("member") });

test("a member sees live markets, honest performance and their account", async ({ page }) => {
  const errors = watchConsole(page);
  await openAs(page);
  await expect(page.getByText("Data feeds")).toBeVisible();
  // The live connection opens (the pill leaves "reconnecting"): live updates work.
  await expect(page.locator('a[href="/grid#feeds"]')).not.toContainText("reconnecting", { timeout: 20_000 });
  const cards = page.locator('a[href^="/market/"]');
  if (await cards.count()) {
    await cards.first().click();
    await expect(page.getByText("Resolution rule")).toBeVisible();
    await expect(page.getByText("Order book (Up)")).toBeVisible();
  }
  await page.goto("/performance");
  await expect(page.getByText("Trades (n)")).toBeVisible();
  await expect(page.getByText("never mixed", { exact: false }).first()).toBeVisible();
  await page.goto("/account");
  await expect(page.getByText("Two-factor authentication (2FA)")).toBeVisible();
  expect(errors).toEqual([]);
});

test("a member can't open the bot, settings or admin pages", async ({ page }) => {
  await openAs(page);
  for (const path of ["/bot", "/settings", "/admin/users"]) {
    await page.goto(path);
    await expect(page.getByText("You don't have access")).toBeVisible();
  }
});

test("chat posts, blocks seed phrases and lets you delete your own message", async ({ page }) => {
  await openAs(page);
  await page.goto("/chat/general");
  const box = page.getByRole("textbox", { name: "Message" });
  const text = `e2e check ${Date.now()}`;
  await box.fill(text);
  await box.press("Enter");
  const msg = page.locator("li", { hasText: text });
  await expect(msg).toBeVisible();
  await box.fill("abandon ability able about above absent absorb abstract absurd abuse access accident");
  await box.press("Enter");
  await expect(page.getByRole("alert")).toContainText("seed phrase");
  await msg.click();                               // tap (phone) or click: shows the message's actions
  await msg.getByRole("button", { name: "Delete" }).click();
  await expect(page.locator("li", { hasText: text })).toHaveCount(0);
});

test("board tile graphs draw inside their tile", async ({ page }) => {
  // The layout is served to this page only (nothing is saved to the account), so parallel runs can't clash.
  const layout = { cols: 2, rows: 2, tiles: [{ id: "e2e", asset: "btc", horizon: "5m", w: 1, h: 1, graphs: ["price", "pup", "sides", "algos"] }] };
  await page.route("**/api/me/prefs/board", (r) => r.fulfill({ status: 200, contentType: "application/json",
    body: JSON.stringify({ key: "board", value: layout }) }));
  await openAs(page);
  await page.goto("/board");
  const tile = page.locator('a[href^="/market/"]').first();
  // wait for the board to load: either the tile or its "no open window" note
  await expect(tile.or(page.getByText(/No open BTC/))).toBeVisible({ timeout: 20_000 });
  if (!(await tile.count())) test.skip(true, "no open BTC 5 min window right now");
  await expect(tile.getByText("Price vs price to beat")).toBeVisible();
  await expect(tile.locator("polyline").first()).toBeAttached({ timeout: 20_000 });
  const box = (await tile.boundingBox())!;
  for (const name of ["Price vs price to beat", "Algos' P(Up)"]) {
    const g = (await tile.getByText(name).boundingBox())!;
    expect(g.y + g.height, `${name} is inside the tile, not clipped`).toBeLessThanOrEqual(box.y + box.height);
  }
});

test("no page is wider than the screen, and live cards keep their size as data changes", async ({ page }) => {
  await openAs(page);
  for (const path of ["/grid", "/calls", "/review", "/board", "/performance"]) {
    await page.goto(path);
    await page.waitForTimeout(1500);
    const [sw, vw] = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
    expect(sw, `${path} is ${sw}px wide on a ${vw}px screen`).toBeLessThanOrEqual(vw);
  }
  await page.goto("/grid");
  const cards = page.locator('a[href^="/market/"]');
  if (!(await cards.count())) return;
  const sizes = () => cards.evaluateAll((els) => els.map((e) => Math.round(e.getBoundingClientRect().height)));
  const first = await sizes();
  await page.waitForTimeout(8000);           // several live updates
  expect(await sizes()).toEqual(first);
});

test("every live algos bar has one segment per algo (13)", async ({ page }) => {
  await openAs(page);
  await page.goto("/grid");
  await expect(page.locator('a[href^="/market/"]').first()).toBeVisible({ timeout: 20_000 });
  const bars = page.locator('[role=img][aria-label^="Vote weight"]');
  if (!(await bars.count())) test.skip(true, "no algos vote on screen right now");
  const counts = await bars.evaluateAll((els) => els.map((e) => e.children.length));
  expect(counts.every((n) => n === 13), `segments per bar: ${counts.join(", ")}`).toBe(true);
});
