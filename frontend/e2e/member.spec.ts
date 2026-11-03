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
