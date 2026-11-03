import { createHmac } from "node:crypto";
import { readFileSync } from "node:fs";
import { expect, type Page } from "@playwright/test";

export type Account = { email: string; password: string; totp_secret?: string };
export type Accounts = { member: Account; moderator: Account; admin: Account };

export function accounts(): Accounts {
  const file = process.env.E2E_ACCOUNTS_FILE;
  if (!file) throw new Error("E2E_ACCOUNTS_FILE is not set");
  return JSON.parse(readFileSync(file, "utf8")) as Accounts;
}

function base32(s: string): Buffer {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  let bits = "";
  for (const c of s.replace(/=+$/, "").toUpperCase()) bits += alphabet.indexOf(c).toString(2).padStart(5, "0");
  const bytes = [];
  for (let i = 0; i + 8 <= bits.length; i += 8) bytes.push(parseInt(bits.slice(i, i + 8), 2));
  return Buffer.from(bytes);
}

function hotp(secret: string, counter: number): string {
  const msg = Buffer.alloc(8);
  msg.writeBigUInt64BE(BigInt(counter));
  const h = createHmac("sha1", base32(secret)).update(msg).digest();
  const o = h[h.length - 1] & 0xf;
  const n = ((h[o] & 0x7f) << 24) | (h[o + 1] << 16) | (h[o + 2] << 8) | h[o + 3];
  return String(n % 1_000_000).padStart(6, "0");
}

/** Codes the server accepts once each (it allows the previous, current and next 30 s step). */
export class Totp {
  private last = -Infinity;
  constructor(private secret: string) {}
  async code(): Promise<string> {
    for (;;) {
      const now = Math.floor(Date.now() / 30_000);
      const step = Math.max(this.last + 1, now - 1);
      if (step <= now + 1) {
        this.last = step;
        return hotp(this.secret, step);
      }
      await new Promise((r) => setTimeout(r, 1000));
    }
  }
}

export async function login(page: Page, acct: Account, totp?: Totp): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email").fill(acct.email);
  await page.getByLabel("Password").fill(acct.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  if (acct.totp_secret) {
    await expect(page.getByRole("heading", { name: "Two-factor check" })).toBeVisible();
    await page.getByLabel("Code").fill(await (totp ?? new Totp(acct.totp_secret)).code());
    await page.getByRole("button", { name: "Verify" }).click();
  }
  await expect(page.getByRole("heading", { name: "Live markets" })).toBeVisible();
}

export function watchConsole(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource.*40[13]/.test(m.text())) errors.push(m.text()); });
  return errors;
}
