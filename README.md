# PolyCracker

*(formerly TickLock. Owner: Captain Polly. Internal names still say `ticklock`; see DECISIONS D49.)*

PolyCracker watches Polymarket US crypto **Up/Down** markets (5-minute, 15-minute and hourly windows,
BTC first, then other coins). It estimates the chance each window closes **Up**, shows the
estimate next to the market price, and runs a bot — the **CrackerBot** — that trades on
paper. It switches to real money only when a strategy has passed every test, **and** you turn
live trading on yourself.

It also gives your members a private dashboard: live markets, charts, honest results (always
with sample sizes and confidence intervals), and a chat with built-in scam protection.

> **Status:** running on paper. The dashboard is live at
> **https://ticklock.z2jc2n7trs.workers.dev**. Live trading is **off** and can't turn on until a
> strategy earns it (see [How a strategy reaches real money](#how-a-strategy-reaches-real-money)).
> Your Polymarket US keys are on the server, used only to read the balance and to *preview*
> (never place) one order format check.

---

## 1. Create your owner account (do this first)

1. Open GitHub → this repository → **Actions** → **2 · Deploy backend** → the latest run.
2. In the run summary, under **Create your owner account**, open the one-time link
   (valid 7 days, works once).
3. Choose a password (10+ characters — a passphrase of four random words works well).
4. You're taken to **Account & security**: scan the QR code with an authenticator app
   (Google Authenticator, 1Password, Authy…) and enter the 6-digit code. 2FA is required
   for the owner and admins.
5. Optional: add a **passkey** (Face ID / Touch ID) on the same page for faster sign-in.

Lost the link? Run **2 · Deploy backend** again; while no owner exists it shows a new one.

## 2. Invite people

**Admin → Invites → Create link.** Pick *Member* or *Moderator*, how many uses and how many
days. Send the link privately. Sign-up is invite-only; to make someone an admin, invite them
as a member, then change their role in **Admin → Users** (owner only).

## 3. The buttons

Everything is run from **GitHub → Actions**. Pick a workflow, then **Run workflow**.
(Admins can also press them from the dashboard's **Admin → Setup & Ops** once the
`TICKLOCK_GH_TOKEN` secret exists.)

| Button | What it does | When to use it |
|---|---|---|
| **0 · Check my setup** | Checks every key and account and explains anything missing | After adding or changing a secret |
| **1 · Set up server** | Creates or repairs the AWS server and reinstalls PolyCracker. Data is kept | First install, or if the server is broken |
| **2 · Deploy backend** | Ships the latest backend; goes back by itself if the new version fails its checks | After code changes |
| **3 · Deploy frontend** | Builds and publishes the dashboard to Cloudflare | After dashboard changes |
| **4 · Connect domain** | Puts the dashboard on `app.<your domain>` with HTTPS | When you have a domain on Cloudflare |
| **5 · Health check** | Tests the site, every service, the data feeds, latency and that the server is locked down | Any time; also runs every 6 hours |
| **Update everything** | Backend, then frontend, then a health check | The normal "ship it" button |
| **Roll back** | Returns the server to the previous version | If something got worse after a deploy |
| **Backup now** | Encrypted database backup plus a disk snapshot | Before risky changes (daily backups run anyway) |
| **E2E tests** | Signs in as test accounts in a real browser (desktop and phone) and checks every main page, chat protection and a kill-switch drill | After big changes |
| **Ask Claude** | Runs by itself when a button fails and explains why in a GitHub issue | Automatic |
| **Fix with Claude** | Label an issue `fix-with-claude`: Claude opens a pull request **for you to review** | When you want a proposed fix |

AI never deploys anything. It can't press the buttons, merge pull requests, see keys, or touch
the bot.

## 4. Using the dashboard

- **Live** — one card per open market: price to beat, the settlement index now, the model's
  probability, the market price, and the edge after fees. The badge is the call:
  `UNDECIDED → LEAN → CALLED → LOCKED` (LOCKED = ≥ 97% and ≥ 3σ). `NO-TRADE`, `HALTED`,
  `FLIPPED` and `LOCKED · AT RISK` explain themselves on hover.
- **Market page** — charts (settlement index vs price to beat; model vs market price),
  the order book, recent trades, every state change with its reason, and the exact
  resolution rule.
- **Performance** — paper, live and backtest **separately**, each with the number of trades,
  a 95% confidence interval and results after fees and slippage. Small samples are flagged.
- **Strategies** — each strategy's stage and the exact gate checks it has passed or not.
- **Bot** (admins) — kill switch, Live switch, paper books, positions, orders and trades.
- **Settings** (admins) — risk preset, limits, thresholds, windows, coins. Every save is a
  new version you can revert in one click. Hard safety limits live in code and can't be raised.
- **Chat** — channels, replies, reactions, images. Seed phrases, private keys and fake
  Polymarket links are blocked automatically; "DM me"-style messages go to moderators.
- **Admin** — users, invites, moderation, logs with AI help, Setup & Ops, billing.

## 5. How a strategy reaches real money

1. **Research** — tested on history with an untouched 20% holdout, purged walk-forward
   tests and false-discovery control. Gate: positive expected value after fees on the
   holdout, at least 300 holdout trades, a calibration chart, and a deflated Sharpe ≥ 95%.
2. **Paper** — trades the live market with simulated fills, its own bankroll and limits.
   Gate: at least 2 weeks and 200 paper trades, results inside the backtest's confidence
   interval, no safety breaches → **Eligible for live**.
3. **Live** — needs the **Live switch** (Bot page, admin + 2FA) and your venue API keys.
   Starts at **25% size** for 2 weeks. If live results drift outside the interval it drops
   back to paper by itself.

The default risk preset is **Conservative**: 0.5% of the bankroll per trade, ⅛ Kelly, at most
20% of the visible order book. Hard caps: 5% per coin, 8% across correlated coins, 10% total.
Breakers: −3% in a day pauses until the next UTC day; −6% in a week pauses until you reset;
5 losses in a row halves the size; a 10% drawdown forces paper-only.

## 6. Safety, in short

- The bot can only place and cancel **limit** orders. There is no code that withdraws,
  transfers or changes account settings.
- It halts by itself on stale data (a required feed more than 500 ms late), clock drift over
  100 ms, a crossed book, an API error spike, a position mismatch or an unexpected fill.
- **Kill switch**: one button (admin + 2FA) cancels every open order; restarting is manual.
  A separate watchdog cancels all orders if the Engine's heartbeat stops.
- The server has no SSH and only the API port open — and only to CloudFront, which only
  accepts requests from the Cloudflare Worker. Disks are encrypted; backups are encrypted
  daily and kept 14 days (disk snapshots 7 days).
- Keys live only in GitHub secrets and AWS Parameter Store, never in the code, logs, chat or
  AI prompts. Logs redact anything that looks like a secret.

Full list: [CLAUDE.md](CLAUDE.md) → *Hard safety rules*. Each rule has a test in
`backend/tests/test_hard_rules.py`.

## 7. Your to-do list

| | Item | Why | How |
|---|---|---|---|
| ☐ | **Create the owner account** | Nobody can sign in yet | Section 1 |
| ☐ | **Rename the Cloudflare secrets** | They're saved as `CLOUDFARE_*` (missing an L); PolyCracker reads both, but the right names avoid surprises | Add `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` with the same values, then delete the misspelled ones |
| ☐ | **Decide on your AWS plan** | Your AWS account is on the **Free plan**, so the server runs as `c7i-flex.large` (about $62/month of credit). The Free plan ends after 6 months or when credits run out | Upgrade in the AWS Billing console when ready, then run **1 · Set up server** with `aws_plan: paid` to switch to the cheaper `t3.medium` (about $30/month) |
| ☐ | Anthropic API key (optional) | Turns on the AI buttons (spend capped at $20/month by default) | `gh secret set ANTHROPIC_API_KEY`, then **2 · Deploy backend** |
| ☐ | Email / SMTP (optional) | Password-reset and verification emails | `gh secret set SMTP_HOST` (and `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`), then **2 · Deploy backend** |
| ☐ | Dashboard buttons (optional) | Press the buttons from Admin → Setup & Ops | Fine-grained GitHub token with *Actions: read and write* on this repo → `gh secret set TICKLOCK_GH_TOKEN` |
| ☐ | Custom domain (optional) | A nicer address than workers.dev | Add the domain to Cloudflare, set `CUSTOM_DOMAIN` in `config/deploy.env`, run **4 · Connect domain** |
| ☐ | Paid plans (later, optional) | Charge members | Stripe keys (`STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`, `STRIPE_WEBHOOK_SECRET`), then Settings → Paid plans |

`gh secret set NAME` asks for the value and hides what you type. Never paste a secret into chat.

## 8. Costs (estimates, not verified bills)

| Item | Monthly |
|---|---|
| AWS server `c7i-flex.large` (Free plan) — or `t3.medium` after upgrading | ≈ $62 of credit — or ≈ $30 |
| 60 GB encrypted disk + 7 daily snapshots | ≈ $5–8 |
| Public IPv4 address | ≈ $3.60 |
| CloudFront and Cloudflare Workers | ≈ $0 at this traffic (free tiers) |
| Anthropic (only if you add a key) | capped at $20 by default |

## 9. If something breaks

1. Run **5 · Health check** — the summary says what's wrong in plain English.
2. A failed button opens an **Ask Claude** issue with the likely cause and the fix.
3. Still stuck: **Roll back**, then look at **Admin → Logs** (each entry has a permalink,
   the code location and AI help).

Every fixed problem is written up in [docs/failures.md](docs/failures.md).

## 10. For developers

- `backend/` — Python 3.12 package `ticklock` (FastAPI API, Engine, research). Tests:
  `pytest` (API tests need `TEST_DATABASE_URL` and `TEST_REDIS_URL`).
- `frontend/` — Vite + React + TypeScript + Tailwind, plus the Cloudflare Worker. Tests:
  `npm test`; end to end: `npx playwright test` with `E2E_BASE_URL` and `E2E_ACCOUNTS_FILE`.
- `infra/` — CloudFormation, `install.sh` (idempotent), Docker Compose, server scripts.
- `docs/` — [architecture](docs/ARCHITECTURE.md), [market mechanics](docs/market-mechanics.md),
  [test matrix](docs/TEST-MATRIX.md), [test report](docs/TEST-REPORT.md), [failures](docs/failures.md).
- Rules for anyone (or any AI) changing the code: [CLAUDE.md](CLAUDE.md). Design decisions:
  [DECISIONS.md](DECISIONS.md).

## Legal

PolyCracker shares research; it is **not financial advice**. Past results — backtest, paper or
live — don't guarantee future results, and prediction markets can lose all the money you put
in. The bot trades only the owner's dedicated Polymarket US account; it never holds or trades
members' money. Use only venues and accounts you're legally allowed to use, without VPNs or
other workarounds. PolyCracker isn't affiliated with Polymarket. The in-app Terms, Privacy and
Risk pages are plain-English templates — have a lawyer review them before charging members.
