import { expect, test } from "@playwright/test";
import { watchConsole } from "./helpers";

test("signed-out visitors land on the sign-in page with no errors", async ({ page }) => {
  const errors = watchConsole(page);
  await page.goto("/grid");
  await expect(page).toHaveURL(/\/login/);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await expect(page.getByText("invite-only")).toBeVisible();
  expect(errors).toEqual([]);
});

test("legal pages and the app manifest are public", async ({ page, request }) => {
  for (const p of ["terms", "privacy", "disclaimer"]) {
    await page.goto(`/legal/${p}`);
    await expect(page.locator("article h1")).toBeVisible();
  }
  const manifest = await request.get("/manifest.webmanifest");
  expect(manifest.ok()).toBeTruthy();
  expect((await manifest.json()).name).toBe("PolyCracker");
});

test("security headers are set on the app and the API refuses anonymous access", async ({ request, baseURL }) => {
  test.skip(!!baseURL && /localhost|127\.0\.0\.1/.test(baseURL), "headers are added by Cloudflare, not the dev server");
  const page = await request.get("/");
  expect(page.headers()["content-security-policy"]).toContain("frame-ancestors 'none'");
  expect(page.headers()["x-frame-options"]).toBe("DENY");
  expect((await request.get("/api/auth/me")).status()).toBe(401);
  expect((await request.get("/api/bot")).status()).toBe(401);
  const health = await request.get("/api/health/details");
  expect((await health.json()).engine).toBe("ok");
});
