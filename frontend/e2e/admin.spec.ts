import { expect, test, type Page } from "@playwright/test";
import { Totp, accounts, authFile, openAs } from "./helpers";

test.use({ storageState: authFile("admin") });

async function confirm(page: Page, totp: Totp, reason: string) {
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Reason (saved in the log)").fill(reason);
  await dialog.getByLabel("2FA code").fill(await totp.code());
  await dialog.getByRole("button", { name: "Confirm" }).click();
}

test("kill switch drill: stop all trading, then restart, each with a fresh 2FA code", async ({ page }) => {
  const admin = accounts().admin;
  const totp = new Totp(admin.totp_secret!);
  await openAs(page);
  await page.goto("/bot");
  await expect(page.getByRole("heading", { name: "CrackerBot" })).toBeVisible();
  await page.getByRole("button", { name: "Stop all trading now" }).click();
  await confirm(page, totp, "e2e drill");
  await expect(page.getByText("Kill switch ON")).toBeVisible();
  await page.getByRole("button", { name: "Restart trading…" }).click();
  await confirm(page, totp, "e2e drill done");
  await expect(page.getByText("Trading restarted.")).toBeVisible();
  await page.goto("/admin/logs?q=Kill%20switch");
  await expect(page.getByText("Kill switch ON from the dashboard").first()).toBeVisible();
});

test("live trading can't be switched on while its checks fail", async ({ page }) => {
  await openAs(page);
  await page.goto("/bot");
  await expect(page.getByRole("button", { name: "Turn live trading on…" })).toBeDisabled();
});

test("admin pages load: settings history, logs, Setup & Ops", async ({ page }) => {
  await openAs(page);
  await page.goto("/settings");
  await expect(page.getByText("Version history")).toBeVisible();
  await page.goto("/admin/ops");
  await expect(page.getByText("Server health")).toBeVisible();
  await expect(page.getByText("Engine heartbeat", { exact: true })).toBeVisible();
  await page.goto("/admin/logs");
  await expect(page.getByText("Last 24 hours")).toBeVisible();
});

test("SquawkBot page, its settings group and its place on Strategies and Bot (paper only)", async ({ page }) => {
  await openAs(page);
  await page.goto("/squawk");
  await expect(page.getByRole("heading", { name: /SquawkBot/ })).toBeVisible();
  await expect(page.getByText("SquawkBot total")).toBeVisible();
  await expect(page.getByText(/blocked by a hard rule until selling before resolution is verified/)).toBeVisible();
  await page.getByRole("tab", { name: "Backtest" }).click();
  await expect(page.getByText("Run a SquawkBot backtest")).toBeVisible();
  await page.goto("/settings");
  await expect(page.getByText(/SquawkBot \(second bot/)).toBeVisible();
  await expect(page.locator("[data-squawk-window=m15] summary")).toContainText("15-minute windows");
  await expect(page.locator('[data-setting="squawk.m15.entry_max_seconds_left"] input')).toHaveValue("5:00");
  await page.goto("/strategies");
  await expect(page.locator("[data-bot=squawk]")).toContainText("SquawkBot · threshold");
  await expect(page.locator("[data-bot=squawk]")).toContainText("Live is blocked by a hard rule");
  await page.goto("/bot");
  await expect(page.locator("[data-bot=squawk]").first()).toContainText("squawk_cross");
  const wide = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(wide).toBeLessThanOrEqual(1);
});
