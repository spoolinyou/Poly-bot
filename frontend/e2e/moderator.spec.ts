import { expect, test } from "@playwright/test";
import { authFile, openAs } from "./helpers";

test.use({ storageState: authFile("moderator") });

test("a moderator reaches moderation but not admin-only sections", async ({ page }) => {
  await openAs(page);
  await page.goto("/admin");
  await expect(page.getByText("Reports to review")).toBeVisible();
  await expect(page.getByRole("link", { name: "Users" })).toHaveCount(0);
  await page.goto("/bot");
  await expect(page.getByText("You don't have access")).toBeVisible();
});
