import { createHmac } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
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

export type Role = keyof Accounts;
const AUTH_DIR = join(process.env.E2E_AUTH_DIR ?? join(process.cwd(), "e2e", ".auth"));

/** Saved signed-in session for a role (written by auth.setup.ts; contains a session cookie). */
export function authFile(role: Role): string {
  return join(AUTH_DIR, `${role}.json`);
}

// Last TOTP step used per secret, kept on disk: the server accepts each code once, and
// projects can run in different worker processes.
const STEPS = join(AUTH_DIR, "totp-steps.json");
function readSteps(): Record<string, number> {
  try { return existsSync(STEPS) ? (JSON.parse(readFileSync(STEPS, "utf8")) as Record<string, number>) : {}; } catch { return {}; }
}
const lastUsed = {
  get: (k: string): number | undefined => readSteps()[k],
  set: (k: string, v: number): void => {
    mkdirSync(dirname(STEPS), { recursive: true });
    writeFileSync(STEPS, JSON.stringify({ ...readSteps(), [k]: v }));
  },
};

/** Codes the server accepts once each (it allows the previous, current and next 30 s step). */
export class Totp {
  constructor(private secret: string) {}
  async code(): Promise<string> {
    for (;;) {
      const now = Math.floor(Date.now() / 30_000);
      const key = createHmac("sha256", "ticklock-e2e").update(this.secret).digest("hex").slice(0, 12);
      const step = Math.max((lastUsed.get(key) ?? -Infinity) + 1, now - 1);
      if (step <= now + 1) {
        lastUsed.set(key, step);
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

/** Open a page as an already signed-in role (see auth.setup.ts). */
export async function openAs(page: Page, path = "/grid"): Promise<void> {
  await page.goto(path);
  if (path === "/grid") await expect(page.getByRole("heading", { name: "Live markets" })).toBeVisible();
}
