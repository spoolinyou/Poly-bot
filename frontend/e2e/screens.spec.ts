import { test } from "@playwright/test";
import { authFile, openAs } from "./helpers";

// A visual tour for design review (D58): full-page screenshots of the main pages, as a member,
// saved with the run's results (artifact "playwright-report"). Never fails on looks.
test.use({ storageState: authFile("member") });

test("screenshot tour of the main pages", async ({ page }, info) => {
  test.setTimeout(120_000);
  await openAs(page);
  for (const path of ["/grid", "/calls", "/review", "/board", "/performance", "/strategies", "/chat/general", "/account"]) {
    await page.goto(path);
    await page.waitForTimeout(3500);
    const name = path.replace(/\//g, "_").replace(/^_/, "");
    await page.screenshot({ path: info.outputPath(`${info.project.name}-${name}.png`), fullPage: true });
  }
});
