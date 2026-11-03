import { expect, test } from "@playwright/test";
import { accounts, login } from "./helpers";

test("a moderator reaches moderation but not admin-only sections", async ({ page }) => {
  await login(page, accounts().moderator);
  await page.goto("/admin");
  await expect(page.getByText("Reports to review")).toBeVisible();
  await expect(page.getByRole("link", { name: "Users" })).toHaveCount(0);
  await page.goto("/bot");
  await expect(page.getByText("You don't have access")).toBeVisible();
});
