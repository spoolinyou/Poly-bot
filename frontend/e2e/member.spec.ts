import { expect, test } from "@playwright/test";
import { accounts, login, watchConsole } from "./helpers";

test("a member sees live markets, honest performance and their account", async ({ page }) => {
  const errors = watchConsole(page);
  await login(page, accounts().member);
  await expect(page.getByText("Data feeds")).toBeVisible();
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
  await login(page, accounts().member);
  for (const path of ["/bot", "/settings", "/admin/users"]) {
    await page.goto(path);
    await expect(page.getByText("You don't have access")).toBeVisible();
  }
});

test("chat posts, blocks seed phrases and lets you delete your own message", async ({ page }) => {
  await login(page, accounts().member);
  await page.goto("/chat/general");
  const box = page.getByLabel("Message");
  const text = `e2e check ${Date.now()}`;
  await box.fill(text);
  await box.press("Enter");
  const msg = page.locator("li", { hasText: text });
  await expect(msg).toBeVisible();
  await box.fill("abandon ability able about above absent absorb abstract absurd abuse access accident");
  await box.press("Enter");
  await expect(page.getByRole("alert")).toContainText("seed phrase");
  await msg.hover();
  await msg.getByRole("button", { name: "Delete" }).click();
  await expect(page.locator("li", { hasText: text })).toHaveCount(0);
});
