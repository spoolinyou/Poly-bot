import { test as setup } from "@playwright/test";
import { accounts, authFile, login, Totp, type Role } from "./helpers";

// Each role signs in once through the real sign-in page (admin with 2FA); every other test
// reuses the saved session.
for (const role of ["member", "moderator", "admin"] as Role[]) {
  setup(`sign in as ${role}`, async ({ page }) => {
    const acct = accounts()[role];
    await login(page, acct, acct.totp_secret ? new Totp(acct.totp_secret) : undefined);
    await page.context().storageState({ path: authFile(role) });
  });
}
