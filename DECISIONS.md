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
