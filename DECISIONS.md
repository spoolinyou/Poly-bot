# DECISIONS.md

Each entry: what was decided, why, and the alternatives considered. Newest last.
Facts about the venue are in `docs/market-mechanics.md` (with sources and dates).

## D1 — Repository: use `spoolinyou/Poly-bot`
- **Decision:** TickLock lives in the existing private repo `spoolinyou/Poly-bot`.
- **Why:** The build session is bound to this repo; a new `ticklock` repo can't be
  created or reached from it. Renaming later is safe (GitHub redirects old URLs).
- **Alternatives:** create `ticklock` with `gh repo create --private` (not possible here).

## D2 — How a Claude session presses the buttons
- **Decision:** every button workflow has `workflow_dispatch` (for you and the
  dashboard) **and** a `push` trigger on `ops/requests/<button>.json` for `claude/**`
  branches. Claude starts a button by committing a request file.
- **Why:** `workflow_dispatch` through the Claude GitHub App returns
  `403 Resource not accessible by integration` (the app has no Actions write).
  Request files are allowlisted inputs only and leave an audit trail in git.
- **Alternatives:** have you click every run (blocks a hands-off build); give the
  session a personal access token (secrets would reach the AI session — rejected).

## D3 — Accept the `CLOUDFARE_*` spelling for the Cloudflare secrets
- **Decision:** workflows read `CLOUDFLARE_*` first and fall back to `CLOUDFARE_*`.
- **Why:** the secrets were saved with that typo; values can't be re-read to rename.
  "Check my setup" shows an optional rename reminder.

## D4 — Skipped optional intake items
- Anthropic key → AI buttons run in "Copy prompt for Claude" mode until added.
- SMTP → invite-link sign-up; no verification emails (owner bootstrap uses a
  one-time setup code, see D13).
- Stripe → paid plans built but off; tests use a local Stripe test double.
- GitHub token for the dashboard → Setup & Ops buttons link to GitHub's
  "Run workflow" page; "Fix with Claude" opens a pre-filled issue to submit.
All are on the README to-do list.

## D5 — Infrastructure as code: CloudFormation
- **Why:** no state backend to create or lose (Terraform needs an S3 bucket + lock
  table, outside the IAM scope Ty approved); native rollback on failed updates;
  `aws cloudformation deploy` is idempotent for button 1.
- **Alternatives:** Terraform (needs S3/DynamoDB permissions and state handling).

## D6 — Exposing the API without a domain: Worker → CloudFront → EC2
- **Decision:** Browser → Cloudflare Worker (`*.workers.dev`, serves the app and
  proxies `/api` and `/ws`) → CloudFront (`*.cloudfront.net`) → EC2 port 8080.
  The EC2 security group allows port 8080 only from the AWS managed prefix list
  `com.amazonaws.global.cloudfront.origin-facing`. The backend requires two secret
  headers: one CloudFront adds as an origin custom header (proves the request came
  through CloudFront) and one the Worker adds (proves it came through the Worker).
- **Why:** prompt order says Cloudflare Tunnel only with a domain on Cloudflare,
  otherwise CloudFront. CloudFront supports WebSockets with the AllViewer origin
  request policy (AWS docs, checked 2026-11-02).
- **Trade-off:** the CloudFront→EC2 hop is HTTP (an EC2 public DNS name can't get a
  public TLS certificate). It runs on AWS's network, never the open internet path
  from your browser. Adding a domain (button 4) moves the API to Cloudflare Tunnel
  with TLS end to end.
- **Alternatives:** CloudFront VPC origins (requires a private subnet → NAT gateway,
  ~$32+/month extra); direct Worker → EC2 (Workers can't fetch bare IPs; no TLS).

## D7 — Frontend hosting: Cloudflare Workers with static assets
- **Why:** Cloudflare's Pages docs (updated 2026-08-25) say "Start new projects with
  Workers." One Worker serves the built app and proxies `/api` and `/ws` on the same
  origin, so there are no CORS or mixed-content issues.

## D8 — Server builds images from a git checkout
- **Decision:** deploys clone the repo on the server with a short-lived `GITHUB_TOKEN`
  (passed through an SSM SecureString that's deleted after the run) and build with
  Docker Compose. Rollback = deploy the previous good commit (layers are cached).
- **Why:** GitHub Free gives private repos 500 MB of Packages storage — too small for
  versioned backend images on GHCR.
- **Alternatives:** GHCR images (storage limit); S3 artifacts (outside IAM scope).

## D9 — "Stale feed" means late versus the feed's own cadence
- **Decision:** a feed is stale when no update arrives within its expected interval
  plus 500 ms (e.g. the 1 Hz index is stale after 1.5 s; a streaming book after 0.5 s
  of silence while the market is open and active).
- **Why:** the settlement index publishes once per second; a flat 500 ms rule would
  halt forever. This keeps the hard rule's intent (no trading on old data).

## D10 — Settlement averaging window convention is a setting
- **Decision:** default `[T−60 s, T)` (the 60 one-second prints before the boundary).
- **Why:** the Crypto FAQ, Crypto Schema and Asset Prices docs say `[T−60 s, T)` and the
  Asset Prices page gives a worked example that matches only that window; the
  Sept 21, 2026 changelog entry says "from 59 seconds before … up to and including".
  The recorder re-checks every stamped `priceToBeat` against both conventions and
  raises an alert if the default stops matching.

## D11 — Market data source
- Polymarket books/trades: authenticated WebSocket (`/v1/ws/markets`) when the API key
  is present, else REST polling of the public gateway.
- Settlement index (BRTI, ETHUSD_RTI, SOLUSD_RTI, XRPUSD_RTI): the venue's own
  `GET /v1/asset-prices/history` (1-second candles, ~0.1–1 s old in tests).
- Spot feeds (for lead/lag research and index reconstruction): Coinbase, Kraken,
  Bitstamp, Gemini, Binance.US — all reachable from US IPs.
- **Not used:** Binance.com (HTTP 451 from US IPs), Bybit (403). OKX and Deribit are
  reachable but their terms restrict US persons → adapters off by default.

## D12 — Windows traded
- Default: 5-minute, 15-minute and 1-hour Up/Down series for every listed coin.
  Daily (1d) windows and gold/silver Up/Down are recorded for research but not traded.

## D13 — Owner bootstrap without email
- The server creates a one-time owner setup code for `OWNER_EMAIL` (from
  `config/deploy.env`); "2 · Deploy backend" shows the setup link in its run summary
  until the owner account exists. The owner sets a password and must enrol TOTP.

## D14 — Fees are modelled exactly and conservatively
- Taker fee = Θ × C × p × (1 − p) with Θ read per market (`feeCoefficient`, 0.0695
  today). Gates use the unrounded fee (the exchange rounds per fill with banker's
  rounding, which can round small fills to $0; TickLock never splits orders to
  exploit that). Maker rebate = 0 (tier 1 below $10M monthly maker volume).

## D15 — Server size
- t3.medium (2 vCPU / 4 GB) with **unlimited** CPU credits so the engine is never
  throttled, 60 GB encrypted gp3 disk, 2 GB swap. Instance type is a setting.
- **Amended 2026-11-03:** the AWS account is on AWS's Free plan, which refuses sizes
  that aren't free-tier-eligible ("The specified instance type is not eligible for Free
  Tier", run 41493526007). Default while on that plan: **c7i-flex.large** (2 vCPU / 4 GB,
  same memory as designed, no CPU-credit throttling), paid from the account's AWS
  credits (about $62/month of credit vs about $30 for t3.medium).
  Alternatives: t3.small (2 GB — too tight for Postgres + Engine + research builds);
  m7i-flex.large (8 GB, about $70/month — more than needed). The setup button learns
  the plan from AWS's own refusal and remembers it in SSM; after upgrading the AWS
  account to the paid plan, run **1 · Set up server** with `aws_plan: paid` to switch
  back to t3.medium (an in-place stop/start, the disk is kept).

## D16 — Complete-set gaps on a one-book venue
- Polymarket US Up/Down is one instrument with a long and a short side on one book,
  so "Up ask + Down ask < $1" means a crossed book. The check stays (it doubles as a
  crossed-book detector) but can't produce trades on a sane book.

## D17 — Non-secret settings live in `config/deploy.env`
- Owner email, region, instance size and names are in the repo so the buttons work
  without extra GitHub variables. A repository variable with the same name overrides.

## D18 — Only the owner's pushes press buttons
- Button workflows also start from request files on `claude/*` branches (D2). The
  'Fix with Claude' bot works on `claude/*` branches too, so without a guard it could start
  a deploy. Every button job now runs on `push` only when `github.actor` is the repository
  owner. Alternative considered: a separate branch prefix for bot work — rejected because the
  action's default prefix is `claude/` and a guard in the workflow can't be bypassed by a prompt.

## D19 — End-to-end test accounts
- Fresh random credentials each run, generated in the workflow, stored as an SSM
  SecureString and piped to `ticklock.tools.e2e_users` on the server. Accounts are
  `is_test`, use a subdomain of the IANA-reserved `example.com` (`e2e.ticklock.example.com`; `.invalid` is rejected by the email validator), never count as the owner, and
  the tool refuses to touch a non-test account. Alternative: fixed accounts in GitHub
  secrets — rejected (long-lived credentials for a live admin).
- A failed kill-switch drill leaves trading stopped and says so; it never restarts
  automatically (restart is manual by rule).

## D20 — CI tool pinning
- actionlint and gitleaks are built with `go install …@<version>`: module checksums are
  verified against the Go checksum database, so no unverifiable release hash is needed.
- cfn-lint is hash-pinned (`infra/ci/requirements-lint.txt`, a release ≥ 2 weeks old).
- Node.js comes from the runner image (checked ≥ 20.19 / 22.12) instead of a setup action
  whose commit SHA couldn't be verified from the build environment.

## D21 — AI helpers
- Routine work (Analyze, Explain, Ask Claude) uses `claude-sonnet-5-5`; deep work
  (Troubleshoot, Recreate) uses `claude-opus-5-5` — both are settings. Requests opt into the
  server-side refusal fallback. Spend is estimated from Anthropic list prices (claude-api
  reference, cached 2026-10-06: Opus 5.5 $4/$20, Sonnet 5.5 $2/$10 per million tokens);
  unknown models are priced at the top tier so the cap errs safe. Monthly cap default $20.
- Log text is untrusted: redacted again, fenced in `<log_bundle>` / `<failed_log>`, and the
  system prompt forbids following instructions inside it. The AI has no tools.

## D22 — Kill switch works without the Engine
- Turning the kill switch on also calls cancel-all from the API process (when keys exist),
  in addition to the Engine and the dead-man watchdog, so a crashed Engine can't keep
  orders alive.

## D23 — Failed sign-ins are committed before refusing
- The request transaction rolls back on errors; the failure counter and lockout are
  committed first (found by the lockout test — docs/failures.md).

## D24 — Click feedback is global CSS + one listener
- Every `button`, link, tab, switch, `summary` and `select` gets a pointer cursor, hover
  lift, press-down and a keyboard focus ring from `index.css`; `lib/clickFx.ts` adds a short
  pulse ring after a click or Enter/Space. Respects `prefers-reduced-motion`.
- Alternative: a `<Clickable>` wrapper on each element — rejected, easy to miss new buttons.

## D25 — Live gauges and My board
- Confidence dial runs 50% → 100% with the CALLED and LOCKED marks; the call-to-lock track
  is piecewise (0–15% to LEAN, 15–45% to CALLED, 45–100% to LOCKED) and the last leg moves
  by the weaker of confidence and σ distance, because LOCKED needs both. The Engine now
  publishes its thresholds with the grid so gauges never drift from the bot's settings.
- "First call" tick is what this browser saw first (no server history of the first call
  yet). Alternative: store first-call per market in the Engine — later, if wanted.
- My board layout is saved to the account (`user_prefs` table, `GET/PUT /api/me/prefs/board`,
  strict schema, whitelisted keys only) so it follows the user to every signed-in device. A
  per-account local copy paints instantly and covers outages; the account copy wins, saves are
  debounced (600 ms) and the board re-pulls on window focus. The first sync uploads any layout
  the browser already had.
- Detail level follows tile size: ≤3 across and ≤2 down → full, ≤4/≤3 → compact, else mini.

## D26 — Threshold sweep is research only
- `ticklock.research.sweep` grid-searches `called`, `min_edge`, `max_spread` and the late
  window fraction on walk-forward development data, picks per strategy the config with the
  best *lower* 95% bound on pooled return per $ staked (≥30 trades, fees + slippage in),
  prefers earlier entries on ties, then scores that config once on the untouched holdout.
- It never changes live or paper config by itself. A winner goes through the normal
  backtest → paper → live gates (CLAUDE.md).
- Data is the venue's 1-minute backfill (no depth): lower fidelity than our own recording.

## D27 — Patient entries (resting limit buy after a call)
- After a strategy decides to enter, `entry.mode = patient` rests a limit buy at
  min(ask at the call − discount, price cap, the sizing gate's limit) instead of buying at
  the ask. If the ask is already at or below that price, it buys at once (IOC), no higher.
- Cancelled when the call drops below CALLED or flips, a risk or halt condition appears, the
  index moves > 2σ in 5 s (hard rule FAST_MOVE_CANCEL_SIGMA, now enforced), the wait limit
  passes (hard cap 15 min), or the window is within `min_seconds_left` (hard floor 10 s).
- Live orders are GOOD_TILL_DATE (they expire on the venue even if the Engine dies) and
  post-only (they can never take liquidity). Any order left open from a previous run is
  canceled at startup; the kill switch and dead-man switch cancel all as before.
- Paper fills need the ask to trade *through* the limit by ≥ 1¢ (queue-position haircut) and
  fill at the limit, never better. Maker fills pay no fee (verified on docs.polymarket.us/fees,
  2026-11-26); the 70% API taker rebate running to 2026-12-31 is ignored (conservative).
- Ships as `take` (unchanged). The backtest reports missed calls and their win rate, because
  waiting for a dip selects for calls that are going wrong (adverse selection).
- Alternatives: chase the price (re-price the order upward) — rejected, it turns into paying
  the ask late; ladder several limits — later, if the single-limit study shows promise.
