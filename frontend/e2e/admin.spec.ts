import { expect, test, type Page } from "@playwright/test";
import { accounts, login, Totp } from "./helpers";

async function confirm(page: Page, totp: Totp, reason: string) {
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Reason (saved in the log)").fill(reason);
  await dialog.getByLabel("2FA code").fill(await totp.code());
  await dialog.getByRole("button", { name: "Confirm" }).click();
}

test("kill switch drill: stop all trading, then restart, each with a fresh 2FA code", async ({ page }) => {
  const admin = accounts().admin;
  const totp = new Totp(admin.totp_secret!);
  await login(page, admin, totp);
  await page.goto("/bot");
  await expect(page.getByRole("heading", { name: "TickLock Engine" })).toBeVisible();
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
  const admin = accounts().admin;
  await login(page, admin);
  await page.goto("/bot");
  await expect(page.getByRole("button", { name: "Turn live trading on…" })).toBeDisabled();
});

test("admin pages load: settings history, logs, Setup & Ops", async ({ page }) => {
  const admin = accounts().admin;
  await login(page, admin);
  await page.goto("/settings");
  await expect(page.getByText("Version history")).toBeVisible();
  await page.goto("/admin/ops");
  await expect(page.getByText("Server health")).toBeVisible();
  await expect(page.getByText("Engine heartbeat")).toBeVisible();
  await page.goto("/admin/logs");
  await expect(page.getByText("Last 24 hours")).toBeVisible();
});
