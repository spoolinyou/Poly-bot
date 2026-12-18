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

## D24 — Offline venue mode (`VENUE_MODE=fixtures`)
- Recorded public responses (`backend/tests/fixtures/venue/`) are served through an httpx
  mock transport; the image doesn't ship them — `infra/docker-compose.fixtures.yml` mounts
  them read-only. Only the public gateway is answered; the signed host gets 403, writes 405.
- In fixtures mode `has_venue_keys` is false and `make_client` drops any signer, so nothing
  can be signed even if keys are present (hard-rule test). Spot-exchange feeds are off.
- Recorded settlements are never copied to other markets (only the recorded slug settles).
- The smoke test runs on a compose network with `internal: true`, so "offline" is proved
  (the test also checks the venue is unreachable from inside). Recorded index prices are old,
  so the stale-feed rule halts those markets — the smoke test asserts that halt.
- Alternative considered: shifting recorded timestamps to "now" so paper trading runs. Rejected
  for now: it fabricates live-looking data and would exercise strategy paths on fake prices.
- All services build their venue client through `venue.client.make_client` (one switch).

## D25 — Health check reads engine state read-only
- `5 · Health check` runs read-only `psql` queries over SSM: the NO-side probe result, its
  last events (with the venue's error text) and the latest ERROR/CRITICAL events, so a build
  session can verify the live Engine without a dashboard login. Events are redacted when
  written (`redact.py`), so the run log carries no secrets.

## D26 — Spoof flags expire; degraded recordings don't feed backtests
- A flagged level counts as spoof-like for `SPOOF_RECENT_MS` = 60 s (hard_rules, not a dashboard
  setting). Within that window the size is ignored for sizing and ≥ 3 flags mean NO_TRADE_RISK, as
  before. Alternatives: keep flags for the market's life (blocked 20% of markets for good) or drop
  the NO_TRADE_RISK check (the hard rule only requires ignoring the size) — the 60 s window keeps
  the conservative pause while it means "recent".
- Research uses our own recording of a market only if every `feed_health` sample of `index:<asset>`
  and `venue:markets` during its window was ok; otherwise the venue's backfill (or nothing).
  Reason: while the Engine was CPU-starved (≈ 2026-11-04 → 2026-11-09 04:27 UTC) book snapshots
  were stamped seconds late against a correctly-timed index — a fake, tradable-looking lag.
- Paper trades from that period (all research-stage, 1,443) count toward no gate (gates only count
  trades since a strategy's `paper_since`, and none has passed the backtest gate). They stay in
  the database and on the performance page; this note is their caveat.

## D27 — Review fixes before the second PR
- NO-side probe: post-only previews with a resting and a crossing control (method
  `postonly-control-v2`), book bid in [0.15, 0.45] and < 2 s old, X = bid − 10¢. Same conclusive
  answer twice (≥ 10 min apart) before it counts; older stored answers discarded; a changed answer
  stores `changed` and stops probing until a human clears `no_side_convention`. Alternative:
  trust the docs' "price refers to the YES side" — rejected, docs aren't behaviour (CLAUDE.md rule 2).
- `VENUE_MODE=fixtures` is refused with `TICKLOCK_ENV=prod` (it drops the signer, so cancels
  couldn't reach the venue). Key values are registered for redaction in every mode.
- The Engine writes an `engine:loop` feed-health sample every 10 s (stale if the loop ran ≥ 500 ms
  late). Research trusts our recording only if every minute from 40 min before a window to its end
  has an `engine:loop` sample and all required samples are ok. Recordings from before this sample
  existed fall back to the venue backfill.
- The health check keeps its output under ~100 lines (bounded queries, one-line text, the result
  marker repeated last) so `HEALTH_OK` always reaches the 150-line SSM tail.
- Preview doesn't evaluate post-only crossing (live, 2026-11-09 10:18 UTC: resting, crossing and NO
  previews all accepted), so previews can't settle the NO-side format; the probe then retries daily
  instead of every 10 min. Live NO entries stay blocked until another method is approved (e.g. a
  1-contract live post-only order — a live action, so the owner's call, not a build step).
- Engine task failures record the last 4 stack frames in the event (`data.where`): a one-off
  `_publish` RuntimeError (2026-11-09 10:05 UTC, after the 11-03 fix) left no traceback once the
  container was replaced. All loops over shared state in `_publish`/`_bot_snapshot` now iterate a
  snapshot; the root cause is not yet proven.

## D28 — Call ledger, explained settings, quick backtests, Early value (2026-11-10)
- **Call ledger** (`call_records`): one row per settled market with each type of call — the model's
  read at 10/25/50/75/90% of the window, first LEAN, first CALLED, LOCKED and the final call — its
  side, confidence, window fraction, the side's cost and fee, and right/wrong. "Break-even" = cost +
  fee; a call paid only if accuracy beat it (slippage isn't in the ledger; backtests/paper include
  it). Markets graded before 2026-11-10 are rebuilt from `signal_events` (source "history", no
  checkpoint reads). Alternative: query `signal_events` live per request — rejected (no checkpoint
  reads, slow over 380k rows).
- **Settings help** lives in `settings_help.py`; a test fails if a setting has none. Settings that
  have no effect yet say so.
- **Quick backtests** run in the research container (queue `backtest_jobs`, ≤ 2 active, one at a
  time) on the newest ≤ 2,500 settled markets, with the production calibration and no refit, so both
  columns differ only by settings. Sizing, loss limits and exits aren't simulated and are listed.
- **Early value** (`early_edge`, research stage, paper only): buys the model's side in the first
  part of the window when its own confidence and edge bars are met, from UNDECIDED/LEAN/CALLED/
  NO-EDGE/LOCKED states; risk and halt states still block. Existing strategies keep requiring
  CALLED/LOCKED. Strategy knobs moved to `strategy_params` (bounded, explained, backtestable).
- **Sweep**: 18 Early-value settings, chosen on the older 70% of markets and judged on the newer 30%
  with BH-FDR q=0.10 and deflated Sharpe ≥ 0.95 and ≥ 50 holdout trades. A pass is still only a
  backtest: it goes through paper before live, like everything else.

## D29 — A risk filter blocks trading, not the call (2026-11-12)

Live ledger, 2026-11-10 01:06 → 11-12 08:23 UTC (Research snapshot runs 43149151862, 43182396022):
2,843 of 3,764 settled markets (75.5%) ended **"no call"** — 5m 2,075/2,652, 15m 664/884, 1h 104/220.
Those markets spent 99.6–99.8% of their window in NO-TRADE: RISK; the model was confident and right
(read at 90% of the window in no-call markets: 5m 1,844/1,895 right = 97.3%, 95% CI 96.5–97.9%; 15m
559/602 = 92.9%, CI 90.5–94.7%; 1h 85/96 = 88.5%, CI 80.6–93.5%). The state machine put NO-TRADE: RISK
ahead of the model states, so the call was never recorded.

- **Chosen:** the signal keeps `state = NO_TRADE_RISK` while a filter is on (every trade gate is
  unchanged: no strategy may enter), and carries the model's call in `call_state`. The call sets the
  called / locked side, is logged, shown ("CALLED ▲ UP 84% · trading paused: wide spread") and graded.
  Ledger reads made while paused carry `blocked` so the two groups can be compared.
- A LOCKED call made earlier no longer overrides the filters: while a filter is on it is not
  tradeable either (before, LOCKED ignored risk filters for the rest of the window).
- A call is announced when the call changes, not each time a filter toggles under it.
- Alternative (rejected for now): drop the NO-TRADE: RISK state and gate trades on a separate flag —
  cleaner, but every trade gate would have to learn the new flag; a missed one would let paper trade
  in blocked conditions.
- Rows recorded before this deploy stay "no call"; they can't be regraded (only checkpoints were kept).

## D30 — Spoof gate: block on what is left, not on flicker (2026-11-12)

"Spoof-like liquidity" (≥ 3 top-5 levels that appeared and vanished within 1.5 s in the last 60 s)
was on for ~68% of all window time and named in the block reason of 2,780 markets. Two causes:
(1) a level pushed from 5th to 6th place by a better quote counted as "vanished", was re-aged and
often flagged — a normally re-quoted book looked spoofed; (2) the count says nothing about whether
tradeable size remains.

- **Chosen:** (a) a level still within the best 10 has not vanished and keeps its age; (b) the hard
  rule is unchanged — a price level younger than 1.5 s, or flagged in the last 60 s, is never counted
  for sizing (age is per price level, not per order: size added to an old level counts at once);
  (c) trading is blocked as spoof-like when the size that *is* counted (the best 5 rested levels per
  side) is below `thresholds.min_book_depth`; (d) sizing no longer falls back to the raw book when
  nothing has rested — then there is simply no trade.
- UNVERIFIED how often the new gate fires on live books: the heartbeat now reports open markets,
  blocked, blocked by spoof, calls made while blocked, and how many the old rule would have blocked
  (`flicker3_markets`) — read it in `5 · Health check`.
- Known gaps (clean-review 2026-11-12, not changed here): paper fills are simulated against the raw
  book although the size is capped by the rested book; the post-jitter re-check in `_enter` sees the
  same signal because ticks are sequential (TODO).
- Alternatives: keep the count and make it a setting (still blind to tradeable size); outsized-level
  detection (needs a size threshold we can't calibrate without level data).

## D31 — Paper holds to settlement, like live (2026-11-12)

Paper sold early when the bid (after fee) beat the model's value of holding by 2¢ (`exit_if_better`);
live never did, and backtests never simulated it — so paper measured something neither of the others
does. Paper trades opened 2026-11-10 01:10 → 11-12 08:23 UTC (research stage, fees and paper slippage
included): 177 of 265 closed trades were sold early after 100 s on average, realized −$324.17; held to
settlement the same 177 would have made +$26.26, and 114 of them (64.4%, CI 57.1–71.1%) would have won.
All 88 trades that were held won — the exit rule sold every position whose model value dipped, and the
model's confidence moves more than the price does. By strategy the difference is concentrated:
late_window 10 exits −$45.49 vs +$137.81 held, locked_only 5 exits (5 s after entry) +$2.90 vs +$170.47;
for feed_lag, early_edge, called_edge, cross_window (162 exits) it is a wash (−$281.58 vs −$282.00).

- **Chosen:** default `exit_policy = hold`; migration 0006 saves a new settings version (by
  `system:D31`) when the newest saved one still says `exit_if_better`. The owner can switch it back on
  the Settings page; the old version stays in the history.
- This is not evidence that any strategy is profitable: 15 trades carry the whole difference.

## D32 — What the live reads say about "the best confidence bar and call time" (2026-11-12)

Live ledger reads with a quote, 2026-11-10 → 11-12 (not a backtest; price + taker fee, no slippage):

- **Being right** improves with time and confidence. Buying nothing, just grading the model's side:
  5m 65.0% right at 10% of the window (n=1,370) → 70.1% at 25% (2,643) → 79.6% at 50% (2,574) → 83.8%
  at 75% (1,689); 15m 60.8% → 68.2% → 76.8% → 82.5%; 1h 61.6% → 66.4% → 83.1% → 86.2%. "Call at the
  first checkpoint with confidence ≥ 75%": 5m 1,895/2,327 = 81.4% (CI 79.8–83.0%), 15m 605/770 = 78.6%
  (CI 75.5–81.3%). The CALLED bar of 75% is about calibrated; below it early reads are overconfident.
- **Making money** is a different question, and the answer is no at every bar and time measured: the
  price already equals the accuracy. Expected value of buying the model's side per $1 contract:
  5m −3.8¢ at 10% (CI −6.2…−1.3), −3.8¢ at 25%, −3.3¢ at 50%, −3.6¢ at 75%; 15m −6.6¢, −6.1¢, −4.3¢,
  −2.7¢ (every CI below zero); 1h −9.0¢, −10.1¢, +1.2¢ (CI −3.5…+5.8), −1.4¢.
- **When the model disagrees with the price, the price is right.** Reads where the model claimed
  ≥ 4¢ of edge: 5m n=2,223 (several checkpoints per market), model 77.8% sure, price 67.3¢, right
  65.3% (CI 63.3–67.2%), EV −3.9¢ (CI −5.8…−2.0); same sign in both halves of the period. 15m n=393:
  67.4% right vs 78.1% claimed, EV −4.1¢ (CI −8.6…+0.5). 1h n=347: 73.2% vs 83.4%, EV −1.5¢ (CI −5.9…+2.9).
- **So:** leave `called` at 0.75 and `locked_confidence` at 0.97. No confidence bar or call time is set
  "for profit" — none is supported. The one cell worth watching is 1h at 50–75% of the window
  (n≈100, CI spans zero). The model's "edge" is its own error, not a mispricing: the next research step
  is a model that starts from the market price, not more threshold tuning.
- The Engine first sees a 5m market 8% into its window at the median (15% at p90): half of them
  first appear in our discovery at or after their open (median +5 s, p90 +38 s; discovery polls every
  20 s). UNVERIFIED whether the venue lists them earlier and our list call misses them — check before
  changing the poll (TODO).

## D33 — Signals by the price paid; "Called favourite" added as a paper candidate (2026-11-12)

Research snapshot run 43294465915 (live ledger 2026-11-10 01:10 → 11-12 19:50 UTC, 4,544 markets;
price + taker fee, no slippage; reads at several checkpoints of one market are not independent).

- **Signals bought under 65¢ were right about half the time and lost money.** Checkpoint reads:
  5m 1,352 of 2,573 right (52.5%, 95% CI 50.6–54.5%) at an average 55.5¢; 15m 658 of 1,183 (55.6%,
  CI 52.8–58.4%) at 57.8¢; 1h 128 of 248 (51.6%, CI 45.4–57.8%) at 57.2¢. First LEAN under 65¢: 5m
  496/884 (56.1%). First CALLED under 65¢: 5m 36/63, 1h 11/23, 15m 6/6. Expected value −2¢ to −8¢ per
  $1 contract in nearly every cell and in both halves of the period; no coin, confidence band or
  paused/tradeable split is positive in a sample large enough to count. A cheap price with a confident
  model is the model being wrong, not a bargain.
- **The only positive region is expensive calls.** Paper trades at 85¢+ (2026-11-09 04:27 → 11-12,
  research stage, fees in, each valued as if held to settlement): 162 of 169 won (95.9%, CI 91.7–98.0%),
  average cost 91.9¢, +3.3¢ per contract (CI +0.3…+6.3). At 65–85¢: 219/298, −2.4¢. Under 65¢: 25/53,
  −10.6¢. Caveats: found by looking at bands after the fact (the interval is too narrow for that);
  paper fills use the raw book; the first 22 late_window + 33 cross_window trades held after D31 are
  −$71.83 together; one loss at 92¢ cancels about eleven wins.
- **Chosen:** add `favorite` ("Called favourite", research stage, paper only): CALLED/LOCKED and the
  side costs ≥ `strategy_params.favorite_min_price` (default 85¢). It collects a clean, pre-declared
  sample; it passes nothing until the usual gates (≥ 300 holdout trades, FDR, deflated Sharpe).
- Alternatives: restrict the existing strategies by price (would change what they measure mid-sample).

## D34 — Edge research: a model that starts from the market price, judged once on the newest data (2026-11-12)

The owner asked which early-window information predicts UP/DOWN better than the price, and for a
call rule that is right as often as possible while the side is cheap. Design (`ticklock.research.edge`,
method in `docs/edge-research.md`, reading in `docs/edge-research-notes.md`):

- **Where it runs.** On the server, in a throwaway container (`infra/docker-compose.edge.yml`) started
  by the `Edge research (read-only)` button. The 1-second recordings are several gigabytes, so they
  can't be pulled through a workflow log; the code goes to the data. The container gets the database
  address only (no `app.env`, no venue keys), one CPU and 1.4 GB; its session sets
  `default_transaction_read_only = on` and the job refuses to start otherwise. It runs the research
  code of the pushed commit mounted over the image, so studying new research code needs no deploy
  and never restarts the Engine. Outputs are files on the data volume (dataset per day, `report.md`,
  `report.json`), never database rows. Alternatives: SQL-only through the snapshot button (cannot fit
  models or keep a final slice untouched); export to an Actions artifact (market data would leave
  the server); run inside the long-lived research container (needs a deploy for every change).
- **No look-ahead by construction.** Features only receive *views* cut at the decision second
  (index ticks by arrival time, books and trades by local receive time, a perpetual candle only once
  it has closed, an earlier window's result 2 s after its close). `test_no_feature_can_see_the_future`
  rewrites everything after that second and flips the label; the job repeats the check on real
  markets every run. The quote one second later and the result live in `x1_`/`y_` columns.
- **The price is the baseline, not a feature to beat by accident.** Each feature is tested after a
  price-only fit (logit of the mid, its cube, checkpoint and window terms); ranking is by
  out-of-fold log-loss gain over that fit. State features (spread, volatility, time) are tested as
  "does the favourite win more or less often than priced when …".
- **One look at the newest 30%.** Oldest 55% train, next 15% choose settings, an hour's gap between
  slices; screening, model choice and calibration use the first 70% only. A more complex model is
  kept only if its walk-forward improvement on the first 70% has a 95% interval above zero (the
  15% middle slice alone holds too few independent hours to decide; it sets the settings). All 600 rules (300 on the
  model, 300 using the price itself as the model) are judged on the final slice with false-discovery
  control and deflated Sharpe across all of them. Selecting the "best" rule from that table is itself
  a choice made on the final slice, so a best rule is a candidate for paper, not a result.
- **Error bars assume rows move together.** Everything ending in the same clock hour — the four
  coins, a market's checkpoints, the 5- and 15-minute windows inside the hour — is one cluster for
  every interval and test. (The first run used quarter-hours; slow inputs such as a 50-minute moving
  average are identical across several windows, which made them look more certain than they are.)
- **Costs.** Taker fee at Θ = 0.095 (see D35), 1¢ slippage, bought at the ask (UP) or 1 − bid (DOWN)
  at the decision second; a second column fills at the quote one second later.
- **Checkpoints** 5/10/25/50% of the window. Half of all 5-minute markets are first seen ~8% into
  their window (D32), so the 5% row is missing for many of them — reported, not imputed.
- **Not built:** spot order-book features (the recorder keeps no sizes), macro-release calendar,
  funding/open interest/liquidations (not recorded), a hidden-Markov regime. Listed in every report.
- **Re-run:** the research container re-runs the job after each nightly job (finished days are
  cached, ~minutes); the button's daily schedule does the same once the workflow is on `main`.

## D35 — Fee schedule changed on 2026-11-11; fall back to the highest tier (2026-11-12)

Found while re-checking the docs for D34: taker Θ is now tiered by trailing-30-day taker volume
(0.095 below $10k … 0.0695 from $250k; 0.0695 for an account's first 7 days), and the market list
reports `feeCoefficient: 0.095` on Up/Down markets. The Engine already reads the coefficient per
market, so markets listed since the change are priced at 0.095 in paper and in the call ledger;
earlier rows carry 0.0695 and were right at the time.

- **Chosen:** `DEFAULT_TAKER_THETA` (used only when a market has no coefficient) is now 0.095, the
  highest tier — a missing value can only make a trade look worse. Edge research prices every call
  at 0.095 whatever the market carried, and shows 0.0695 beside it.
- **Consequence for earlier findings (D32, D33):** their expected values used 0.0695. At 0.095 every
  one is lower by 0.0255 × p × (1 − p): 0.6¢ at 50¢, 0.4¢ at 80¢, 0.2¢ at 92¢. The "85¢+" region of
  D33 (+3.3¢, CI +0.3…+6.3) keeps its sign but its lower bound moves to about +0.1¢.
- UNVERIFIED: which tier this account is on, and whether the signed API reports the account's own
  coefficient. Check `GET /v1/account/...` fee fields with the key before any live decision.

## D36 — A call that reverses and never comes back is a loss (2026-11-12, owner's request)

Until now the last called side was graded: CALLED UP → FLIPPED DOWN → settles DOWN counted as a
WIN. Live ledger 2026-11-10 → 11-12 (Research snapshot run 43297466994): 319 markets had a flip and
318 of them were graded "right" — the grading rewarded switching to the winner after the first
call had already failed.

- **Chosen:** the market's result is LOSS when the side graded at settlement (the locked side, else
  the last called side) is not the side of the **first** call (first CALLED, NO-EDGE or LOCKED) —
  whatever the outcome. A call that flips and flips back is graded on its side as before. A market
  with no call stays "no call".
- This covers the owner's case (one flip that sticks) and two neighbours of it, decided the same way
  for the same reason: a call that goes straight from CALLED on one side to LOCKED on the other
  (no FLIPPED state is ever shown), and three flips that end on the other side.
- Each read is still judged on its own side (the first CALLED read and the LOCKED read keep their own
  right/wrong), so "how often is LOCKED right" does not change. Only the market's result and its
  final read do; the final read carries `flipped_from`.
- **Past rows are regraded** by migration 0007 so the Calls page is on one rule: reversed rows marked
  WIN become LOSS, with `regraded: "D36"` and the old value kept in `right_before`; the migration's
  downgrade restores them exactly. Signal events (the raw log) are not rewritten; history rebuilt from
  them applies the same rule. Alternative: grade only new markets (the page would show the same
  pattern as "right" above a date and "wrong" below it).
- **Not affected:** paper and live P&L (positions settle on the outcome, not on the grade), strategy
  gates, the trade gate, and the edge research.
- If the Engine restarts mid-window the first call made before the restart is forgotten, so a
  reversal across a restart is not caught (rare; a deploy restarts it).

## D34 addendum — review fixes to the edge research (2026-11-13)

An independent review of the research code (60 findings) led to these changes; the rest are listed
in `docs/edge-research-results.md` §8 as known limits.

- **Timing.** A spot sample is stamped with the second it was taken in, so it only counts once that
  second is over. Features read a window's open value from the index tick that had arrived, never the
  venue's later stamp; before the open they are empty. A futures candle counts 2 s after it closes.
  The look-ahead self-check on real data now covers the 5% checkpoint and features 60 s old.
- **Who the job is on the server.** The research container signs in as `ticklock_research`, a role
  that can only read, with a password made for each run and locked afterwards. Its container
  definition comes from the deployed checkout, never from the commit being studied, and each commit's
  code sits in its own folder so a running job's code is never swapped. It uses its own fetch token.
  The nightly re-run inside the research container uses that container's (deployed, reviewed) code.
- **Runs and caches.** One run at a time (a lock in the output folder, shared by the button and the
  nightly re-run). Files are written atomically. A cached day is reused only if the exact feature code
  built it, it covers the period asked for, and the futures candles were fetched. A run that could not
  finish never replaces the last complete report, and says EDGE_RUN_INCOMPLETE rather than OK.
- **Statistics.** Intervals on hit rates, fifths and calibration bands allow for rows that share an
  outcome; coefficient tests use t with the number of clock hours; under three hours no interval is
  claimed. Price + slippage may reach $1. Duplicate indicators count once. A feature with fewer than
  1,000 rows can't "survive". Every share in the report carries an interval, and "best" rules carry a
  warning that they were picked by looking at the final slice.
- **Known, not changed:** the walk-forward model choice reuses settings picked on the middle slice
  (so it leans optimistic; the final slice still judges); a quiet book's last snapshot is treated as
  current; earlier results count as known 2 s after their window closes.

## D37 — The live view rolls into the next window without a gap (2026-11-13, owner's request)

Owner: "the live signal disappears after each market closes and doesn't reappear until 20–45 seconds
into the next market; the next call should roll into the screen automatically". Cause: the Engine
only learned about a window from the open-markets list, polled every 20 s, and the grid dropped a
card 5 s after its close. Edge research shows the cost too: only 604 of 3,346 five-minute markets had
a quote at 5% of the window.

- **Chosen (owner picked the options):** the Engine also lists the windows that open in the next
  3 minutes (the venue lists them hours ahead as `MARKET_STATUS_CLOSED`; live check 2026-11-13) and
  starts their books and calls at the open. A pre-listed window is checked directly every ~2 s once
  its start passes until the venue reports it open, and **nothing is traded until the venue says
  open**. The grid shows one card per coin and window length that switches to the new window at the
  open, with a line saying how the last window ended ("▲ UP · right", "settling…"). The signal-changes
  feed now also shows each new call and each result, and the Engine keeps its newest 40 entries so
  the feed is full after a reload.
- Alternatives offered: hold the last call until the new window has a read; show an "up next" card a
  minute early. Not chosen.
- Not changed: the single-market page (its URL is one market; owner did not pick it).

## D38 — Calls from several algorithms over many indicators (2026-11-25, owner's request)

Owner: "signal calls should be made from algos and indicator data, multiple different indicators,
open to custom indicators, and use multiple custom algos to determine up or down". Flagged once:
on 15.3 days (10,908 markets) none of the 92 indicators added anything beyond the market price, so an
ensemble built on them is not expected to beat the price yet. Built anyway, in a way that can be
measured and can't lose money until it proves itself.

- **Chosen:** seven algorithms, each a ridge-regularised logistic model over one group of indicators
  (no market price among the inputs, so the vote can be compared with the price): trend (EMA,
  MACD, ROC, DI, VWAP, OBV, efficiency ratio), oscillators (RSI, stochastic, CCI, Bollinger, Keltner,
  Donchian, MFI), position in the window, order flow (Polymarket book and trades, spot taker flow),
  momentum and lead-lag (spot vs the settlement index, BTC leading, short returns, jumps), the custom
  scores (price lag, pressure, cross-venue agreement, exhaustion, sibling gap, boundary flow) and
  streaks. A stacker weights them per window length from forward-chained out-of-sample predictions
  (equal weights when there is too little data). Adding an indicator = add a feature to
  `features.py` and name it in an algo in `ensemble.py`; the parity test then proves it is computed
  live exactly as in research.
- **Fitted by the edge research job** on all trusted history and written to
  `/data/edge/ensemble-model.json`; the report's new "algos" section judges every algo and the
  ensemble on the untouched newest 30% (share right with 95% CI, log-loss gain vs the price, EV
  after fee and slippage, and rules "≥ 60…80% sure by half-way").
- **Live:** the Engine keeps the last ~4 hours of recorder rows in memory (`livedata.py`), votes
  every 5 s on every open window, shows the vote on each live card (side, %, how many algos agree,
  one bar per algo, edge after fees) and grades it on the Calls page beside the model (`e_cp10…`,
  `e_lean`, `e_called`). A model file that fails validation is refused and the last good one kept;
  no file means no vote and the card says why.
- **Trading:** a research-stage paper strategy `algo_ensemble` buys the ensemble's side when it is
  ≥ 75% sure, ≥ 2¢ edge after fees, ≥ 5 algos agree, the vote is < 15 s old and less than half the
  window has gone. Every risk block, halt, pause and flip check still applies first. It does **not**
  replace the model's call or the live strategy; that needs backtest → paper → live gates (≥ 300
  holdout trades, FDR, deflated Sharpe).
- **Cost:** one vote round for 12 markets takes ~60 ms (spot composite cached per second; it was
  225 ms uncached). Reported on the heartbeat as `ensemble_ms`.
- Alternatives offered: replace the model's call with the ensemble now (refused: the gate rule);
  a single boosted-tree model over all indicators (already in the research as M2; not readable as
  "which algos agree").
- **Addendum (independent review, 2026-11-25).** Fixed before deploy:
  - A model file applies only if it was fitted by byte-identical feature/vote code (`code` hash of
    features, series, dataset, livedata, ensemble, config) and the same feature version, and only
    while it is under 4 days old; a removed, refused or aged-out file stops the votes (no stale model
    keeps voting). Each vote carries the model id. Sizes and coefficients outside sane bounds are
    refused, and a non-finite vote is refused at apply time and by the strategy.
  - An algo votes only with at least half of its inputs; a vote counts (graded, tradeable) only with
    at least 5 such algos and 90% of the last 3 h of spot data held. Otherwise the card says why.
  - Streak inputs: the Engine reads the last window's result from the settlement index 2 s after the
    close (as research counts it); the venue's settlement replaces it. If the last window is still
    unknown the streak algo has no view rather than a view shifted by one window.
  - Start-up seeding runs off the event loop and feeds rows in batches of 2,000.
  - The composite cache can no longer keep a value for a second that changed while a vote computed
    (lock + per-second version). The first index tick of a second wins, as in the database.
  - The strategy is priced on the spoof-aged book at entry with the fee and 1¢ slippage; after the
    entry jitter the whole decision is re-run; `exit_if_better` never sells an ensemble position on
    the model's view (held to settlement, as researched); checkpoint reads may be at most 10 s late.
  - The research job keeps its report if fitting the ensemble fails; the algos are fitted once, not 7×.
  - Listed, not changed: positions record `state_at_entry = CALLED` for ensemble entries; a row the
    database failed to write exists only live; research loads 15 min of extra spot history before
    each day (early-day composites differ slightly); spot feeds are not in the halting feed set (the
    coverage rule above stops the votes instead).
- **Correction:** an earlier draft of this entry said each algo is offset by the market price. It is
  not: the algos see indicators only, and the report compares them with the price.

## D39 — Do called sides get cheaper before the close? (2026-11-25, owner's request)

Owner: take calls that are right ≥ 75% of the time (e.g. "UP at 50% of the window") and measure how
often the called side's price later moves against the call — a cheaper entry — while it still
settles as called, how cheap it gets, and how often it reaches levels like 50¢.

- **Chosen:** a read-only research mode `dips` (button `Edge research (read-only)`, mode `dips`). For
  every trusted settled market and every call it read (the model's checkpoint reads, first LEAN /
  CALLED, LOCKED, the algorithm ensemble's reads, and "follow the price" at 25/50/75/90% as the
  baseline) it follows the called side's buy price (UP = lowest ask, DOWN = 1 − highest bid in each
  second; crossed books ignored) from the second after the call to 3 s before the close.
- Reported per window × call type × confidence ≥ 75/80/90%: right % (95% CI, clock-hour clusters),
  average entry, EV buying at the call; how often the price later fell ≥ 5/10/20/30¢ — for all calls,
  for right calls, for wrong calls — and **how often the call was right given that it fell**; how
  often it reached 50/60/70¢; the median lowest price and when; and a resting buy 5/10/20¢ under the
  entry: fill rate (touch and 1¢-through), right when filled, EV per fill (maker fee 0, UNVERIFIED;
  taker-fee figure beside it), EV per call, older vs newer half.
- Why the conditional number leads: a resting order fills more often on calls going wrong, so
  "winners dip X% of the time" overstates what a limit order earns.
- Limits: no queue position (fills optimistic); groups were not chosen in advance, so anything that
  looks good goes to a fresh slice and paper before it can become a strategy.

## D40 — Show the live price beside the 60-second average (2026-11-26, owner's report)

The card's distance used the venue's 1 s value, which is the 60 s average that settles, and called it
"Index now"; in a move it trails the live price by ~30 s (owner saw $13 on the card vs > $26 live).
Chosen: show both, each with its distance from the price to beat — "Price now (live)", the Engine's
estimate of the live index from the constituent exchanges, and "60 s avg (settles)" with the model's
σ. Alternative: show only the live price (rejected: the average is what decides the outcome, and the
gap between the two is useful). The live value is an estimate (tracking error reported on Health).

## D41 — Ten algos, readable vote weights, and a flip watch (2026-11-26, owner's request)

Owner: add more algos; show when a call is about to flip; make the vote weights visible ("3 votes could
mean 15% and an opposing one 30% while the card still says 4/7 agree").

- **Three more algos (10):** *Higher timeframes* (spot return over 5 min, 15 min, 1 h, 2 h — new),
  *Crowd drift* (Polymarket mid since the open, its place in the window's range, gap to its 2-minute
  average — new; the live store keeps best bid/ask since the open for these), *Futures* (Kraken
  perpetual premium vs its last hour and its lead over spot — researched before but never live; the
  Engine now fetches the candles every 30 s with the research's own function). Parity tests cover
  all of them. FEATURE_VERSION 5, model version 3: the next research run refits; until then the
  algos say the model file was refused.
- **Weights:** each algo's pull = its combiner weight × its own log-odds; the card shows the share of
  the total pull on each side ("▲ UP 15% of the weight · 3 algos | 2 algos · ▼ DOWN 85%") and the
  biggest pulls; the market page lists every algo with its share. The head count stays in the data,
  not on the card. The paper strategy (v2) now needs ≥ 65% of the pull and ≥ 6 algos on its side.
- **Flip watch:** on every card, chance the call's side is behind the price to beat at some point
  before the close ≈ 2 × (1 − confidence) (reflection principle for a driftless walk), the trend over
  30 s, and seconds to the line at the current pace. Badges: FLIP RISK (≥ 35%, or the line within
  60 s), WATCH (≥ 20% or heading to the line), BEHIND NOW. The edge research `dips` mode prints a
  "flip check" of the estimate against how often the side's price really fell to 50¢ or less.
  Spot check from the 2026-11-25 dips run (5-minute, ≥ 75% sure): model at 25% right 78% → estimate
  ~44%, really reached 50¢ 40%; at 50%, 86% → ~28% vs 25%; at 75%, 93% → ~14% vs 11%.
- Alternatives: a fitted flip model from the signal history (later, once the flip check shows the
  estimate is off); adding hour-of-day as an algo (UNPROVEN until weeks of data).

## D42 — Today's tally of signal calls (2026-11-26, owner's request)

Owner: a daily tally of how many signal calls were right, resetting at 12 am, shown as X/Y and %;
graded from the first called signal; a call that flips is not a win even if it changed to the winner.

- **Chosen:** `GET /api/calls/today` counts settled windows whose window ended since 12:00 am in the
  viewer's own time zone (the browser sends it; default America/Indiana/Indianapolis). A window
  counts when it had a CALLED signal (a LOCKED call counts if it came first); it is right only if that
  first side won and the call never flipped (any FLIPPED state, a reversal, or a final side different
  from the first). LEAN-only and void windows are not counted. Live records only.
- Shown at the top of the Live page and the Calls page: X/Y, the % in a pill (green ≥ 75%, amber ≥ 60%,
  red below; neutral under 10 calls), the 95% range, per-window chips, a right/wrong/flipped bar, one
  mark per call (✓ / ✕ / ↺, oldest first, details on hover) and how many calls are still open. The
  Signal changes feed marks each result the same way (✓ right, ✕ wrong, ↺ flipped) with a coloured edge.
- **Differs from D36** on purpose: D36 (the Calls page statistics) grades a flip that flips back on its
  side; this tally counts any flip as wrong, as asked. The two numbers can differ on such windows.

<!-- D43–D46 were written as D24–D27 on branch claude/wizardly-lamport-fls0fj (another session,
     started from an older copy) and renumbered when it was merged on 2026-11-26. -->

## D43 — Click feedback is global CSS + one listener
- Every `button`, link, tab, switch, `summary` and `select` gets a pointer cursor, hover
  lift, press-down and a keyboard focus ring from `index.css`; `lib/clickFx.ts` adds a short
  pulse ring after a click or Enter/Space. Respects `prefers-reduced-motion`.
- Alternative: a `<Clickable>` wrapper on each element — rejected, easy to miss new buttons.

## D44 — Live gauges and My board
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

## D45 — Threshold sweep is research only
- `ticklock.research.sweep` grid-searches `called`, `min_edge`, `max_spread` and the late
  window fraction on walk-forward development data, picks per strategy the config with the
  best *lower* 95% bound on pooled return per $ staked (≥30 trades, fees + slippage in),
  prefers earlier entries on ties, then scores that config once on the untouched holdout.
- It never changes live or paper config by itself. A winner goes through the normal
  backtest → paper → live gates (CLAUDE.md).
- Data is the venue's 1-minute backfill (no depth): lower fidelity than our own recording.

## D46 — Patient entries (resting limit buy after a call)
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

## D47 — Mobile layout, chart toggles, board graphs, merge of the other session (2026-11-26, owner's requests)

- **Merge:** another session's branch (`claude/wizardly-lamport-fls0fj`), started from a copy older
  than D28, deployed its frontend on 2026-11-26 22:01 and 22:17 UTC and so removed the algos, flip
  watch, live price and tally from the site; its backend deploy failed on a migration-number clash
  and rolled back. Merged here (D43–D46 above); this branch's deploy restores everything. Its taker
  fee claim was checked on docs.polymarket.us/fees (effective 2026-11-25 21:45 ET): API taker trades
  pay a flat Θ = 0.0695 (the app tiers are 0.11/0.10/0.09/0.0695), with a 70% API taker rebate
  2026-11-21 → 2026-12-31; standard maker fills pay no fee (Tier 1 rebate 0). The Engine keeps using
  each market's own `feeCoefficient`, the fallback stays 0.095 and research keeps pricing at 0.095:
  costs are slightly overstated, never understated. The 0.0695 figure is printed beside it already.
- **Mobile jitter:** every part of a live card that can appear, disappear or change length (TRADE
  PAUSED badge, call status text, flip line, gauges, algos panel, reason, last window, tags) has a
  fixed-height slot; long text ends in "…" with the full text on hover. Measured in Chromium at
  390 px: eight states from WATCHING to paused-with-a-long-reason all render 578 px tall. The tally
  panel's side notes have fixed slots too.
- **Review charts:** each chart has a chip per data type (lines, the price to beat, calls, leans,
  marker labels, 50% lines) to show or hide it; the chips are the legend, the choice is remembered on
  the device, and markers and reference lines move to the next visible line when theirs is hidden.
- **Records and performance on phones:** wide tables (`rt`) stack below 640 px — one block per row,
  each cell as "column: value" — so nothing scrolls sideways; page side padding is smaller on phones.
- **Board graphs:** each tile carries 0–4 graphs the member picks (price vs price to beat, model vs
  market P(Up), cost of each side, algos' P(Up)), saved with the layout to the account (server-side
  schema: known types only, at most 4). Each graph covers the window from its open: the recorded
  history is fetched once per window and the live feed extends it. Board tiles now show the live price
  and the 60 s average (D40).

## D48 — Owner's site settings page (2026-11-27, owner's request)

Owner: a switch on the front end to edit everything the site needs updating — Stripe keys, AI API
keys, subscription pricing and so on.

- **Chosen (owner picked "Status + Apply"):** an owner-only page, **Owner** in the menu (admin, 2FA;
  every change asks for a fresh code and is logged):
  - **Keys** — Stripe secret, publishable and webhook keys, the AI (Anthropic) key and the GitHub
    button token: set or missing, Stripe test/live mode from the key's own prefix, warnings (modes
    don't match; webhook secret missing), links to where each key comes from and to its GitHub secret.
    **Apply** re-deploys the commit that is running (not `main`), which copies the GitHub secrets to
    the server and restarts; the code doesn't change. Keys never pass through the site, so the hard
    rule ("secrets never in the frontend") stands. Trading (Polymarket) keys are not listed at all.
  - **Plans and prices** — name, price, monthly/yearly, trial days, features, signal delay, shown or
    hidden, order; new plans. A changed price creates a new Stripe price on the same product and
    archives the old one (members already subscribed keep their price — Stripe's rule). Without
    Stripe a changed paid plan has no price id, so it can't be bought at an outdated price. The free
    plan stays free.
  - **Site switches** — paid plans on/off, AI monthly cap and models, saved as a settings version.
- Alternatives offered: a write-only key box on the page writing to AWS SSM (rejected by the owner:
  it changes the hard rule and lets a stolen admin session swap the Stripe or AI key); no keys on the
  page at all.
- Known: the dashboard's existing Setup & Ops deploy buttons run `main`, which is older than this
  branch; a migration check makes such a deploy roll back by itself, but merging this branch into
  `main` (a PR, owner's call) removes the trap.

## D49 — New names: PolyCracker, CrackerBot, Captain Polly (2026-11-27, owner's request)

- **Renamed (everything people see):** the site is **PolyCracker**, the bot **CrackerBot**, the owner
  **Captain Polly**. Pages, page titles, the home-screen app name, the edge Worker's messages, emails,
  the 2FA app label and passkey name, chat (the bot's posts are signed CrackerBot; default channel
  descriptions are refreshed if they still say TickLock), the Stripe product name for new prices, the
  legal pages ("run by its owner, Captain Polly"), the AI prompts, GitHub Actions step text, README
  and CLAUDE.md. Settings `APP_NAME`, `ENGINE_NAME`, `OWNER_NAME` hold the names (defaults set to the
  new ones). At start-up the owner account's display name follows `OWNER_NAME` (logged).
- **Reserved:** members can't sign up as, or rename themselves to, anything containing the site, bot
  or owner name (old name included), or the staff words. Sign-up didn't check this before; now it does.
- **Kept (internal; renaming would break the running server, its data or its keys):** the Python
  package `ticklock`, `TICKLOCK_*` variables and the `X-TickLock-Origin` header, database and role
  names, server paths (`/opt/ticklock`), SSM parameters (`/ticklock/...`), Redis keys, Docker names,
  AWS tags (backups find snapshots by them) and the Worker name, so the address stays
  `ticklock.<subdomain>.workers.dev`. A new address is better done with a custom domain (button
  4 · Connect domain, `CUSTOM_DOMAIN`), e.g. a polycracker domain the owner registers.
- The health check accepts either name on the app page, so a check during the switch doesn't fail.
- Note: "PolyCracker" contains "Poly"; the terms already say the site isn't affiliated with Polymarket.

## D50 — Logos and colours from the owner's artwork (2026-11-27)

- **Logos** (owner's PolyCracker, CrackerBot and Captain Polly artwork) are served as 256/512 px WebP
  from `frontend/public/brand/`. Where: the header shows the parrot mark and the wordmark in the logo's
  colours (Poly lime, Cracker cyan — the owner's second PolyCracker logo, the cyber parrot, replaced
  the first the same day; the candlestick line from the first logo is blended in under its wordmark); the sign-in pages show the full PolyCracker logo; the
  Bot page the CrackerBot logo; the Owner page the Captain Polly logo; chat shows the CrackerBot and
  Captain Polly logos beside their posts. App icons (favicon, home screen, maskable) are the cyber
  parrot's head with its cracker, cropped from the PolyCracker logo. The home-screen app's cache name changed, so
  phones pick up the new icons on their next update.
- **Colours** sampled from the logos: background near-black with a violet tint (#06050d), lime
  #8fe34c (UP), violet #984ef4 (main accent: buttons, links, charts), cracker gold #f9cb59 (LOCKED),
  CrackerBot cyan #13eef6, Captain Polly gold #f4dc9a. The logos have no red, but DOWN needs one: coral
  #ff4d6d (clearly apart from violet). Warnings became orange #ff9f43 so they don't read as gold
  LOCKED. Light mode uses darker versions of the same hues so text on white stays readable. A faint
  violet and lime glow sits behind the dark page.
- Checked in Chromium (dark and light): header, buttons, logos, a CALLED and a LOCKED card.

## D51 — API watch: slow requests and event-loop stalls (2026-11-27)

The E2E runs after the logo deploy saw `/api/auth/me` not answer for up to a minute while static files
loaded in ~50 ms. The API now records any request over 3 s (method, path, duration; once per path per 10
min) and any event-loop stall over 1 s with the requests in flight (once a minute) as SYSTEM WARN
events; 5 · Health check prints them. Instrumentation first, then the fix (docs/failures.md).
- Finding (same day): `/api/performance/signals` took 36.6 s and stalled the loop. It is now counted in
  the database, cached for 5 minutes and computed once at a time (docs/failures.md, 2026-11-27).

## D52 — Back to the compact algos panel, with the weight as a strip (2026-11-27, owner's request)

Owner: the original algos panel was cleaner; the D41 version (weight text line, "Biggest pulls" line) was
crowded; only the weight of each vote needed to be more visible. Now: the original header line (side and
%, plus "NN% of the weight" for that side instead of the head count, and the edge) and one slim bar with
a segment per algo — width = its share of the combined vote, colour = the side it pulls to, UP segments
first — with the algo's name and share on hover/tap. Models without weights fall back to the original
equal columns. The full per-algo table stays on the market page.

## D53 — Thirteen algos (scalping indicators), "x/y agree", Today as a coin × timeframe table (2026-11-27, owner's requests)

- **Odd number of algos (13)** so a vote can't tie (asserted in code). Three scalping algos, chosen from
  what scalping guides use most on 1- and 5-minute charts (EMA, RSI, Stochastic RSI, Williams %R, VWAP,
  Bollinger, ATR) and from the research evidence (short moving-average trend signals carry information
  in crypto — JFQA CTREND, Glasgow trading-rule tests; order-flow imbalance is the strongest short-term
  signal and is already the Order-flow algo; no study found on opening-range breakouts or squeezes):
  - *Fast trend*: EMA 9/21 on 15-second bars, Hull MA (21) slope, Supertrend (10, 3), Parabolic SAR.
  - *Fast oscillators*: Stochastic RSI (14, 14), Williams %R and RSI (14) on 15-second bars, Fisher (10).
  - *Breakout & squeeze*: first-minute opening-range breakout, Bollinger squeeze × side, 5-minute
    Donchian position, VWAP anchored at the window's open.
  All computed identically live and in research (parity test over all 112 indicators). A vote needs 7
  algos with inputs. FEATURE_VERSION 6, model 4: the algos stop voting until the next research run refits.
- **Card header** says "x/y agree" again; the weight share is in its tooltip and the weight strip stays.
- **Today's calls** is one record per coin and timeframe (right/called · %, coloured), no marks, no
  combined total; flips still count as wrong (D42).

## D54 — Board graphs visible; nothing on a phone resizes as data changes (2026-11-27, owner's report)
- **Board graphs** were drawn but hidden: the tile body was `h-full`, so it filled the tile and the graphs
  sat below it, clipped by `overflow-hidden`. Tiles are now flex columns (body grows, graphs keep their
  height). Each graph's latest values moved into its legend (they were printed over the lines). The
  "Algos' P(Up)" graph now has history from the window's open: the per-second chart series carries the
  vote's P(Up) as a 4th value, only while the vote is fresh and usable (`Engine._series_points`).
- **Mobile jitter**, two causes found by measuring the Live page at 360 px in five states:
  1. The page was 554 px wide on a 360 px screen: the Data feeds table (min 520 px) stretched its grid
     column. Every `card` now has `min-width: 0`, so a wide table scrolls inside its card.
  2. Text that changes length moved what sat beside it. A `Fit` helper reserves the width of the widest
     value a slot can show (drawn by CSS, so it adds no text): card badge (widest state + side), call
     side and %, algos header (side, "13/13 agree", edge in fixed columns), distance and σ slots, bid/ask
     %, flip tag (a "STEADY" tag when risk is low instead of none), last-window side, connection pill.
     Today's calls shows every coin and timeframe on screen from the first paint (a dash until settled),
     so it never grows and pushes the cards down.
  Card height was already constant (538 px in every state); now positions are too.
- Alternatives: `overflow-x: hidden` on the body (hides the symptom, leaves content cut off); monospace
  text everywhere (uglier; ch widths are only exact for digits).
- E2E: a tile's graphs draw inside it; no page is wider than the screen; live card heights don't change
  over 8 s of updates.

## D55 — Engine loop stalls after restarts: found with a stall watch, fixed by seeding in a child process (2026-11-27)
- **Symptom:** the Engine's loop-lag max after each restart grew 199 → 717 → 1,208 → 1,391 ms (the
  stale-feed slack is 500 ms; an `engine:loop` sample over it also makes research drop that minute).
- **Finding it:** `engine/stallwatch.py` re-arms `faulthandler.dump_traceback_later` every 0.1 s; if
  the loop doesn't return within 0.4 s, faulthandler's C watchdog (works even while another thread
  holds the GIL) dumps every thread's stack, repeating every 0.4 s. Each stall is recorded as an
  event with the stacks, each thread's CPU time during the stall (/proc/self/task) and the host's
  busy/steal % (/proc/stat). The health check prints them, plus a 24 h timeline of slow loop samples.
- **Evidence (server, restart at 11:45:54):** 0.59 s stall; the seeding thread (asyncpg decoding three
  hours of recorded rows) used 280 ms of CPU, the loop thread 240 ms, together one core: the GIL.
  The loop's own start-up work (opening feed connections) ran at half speed. The seed grows with the
  recording, hence the growth per restart. Host 87% busy, 0% steal (t3.medium, unlimited credits).
- **Fix:** `engine/seed.py` reads the recording in a short-lived spawned child process (own GIL,
  `nice 10`) and returns compact numpy arrays; the Engine turns them into rows one minute at a time on
  the loop, yielding between slices. Rows are identical to before (test). Hashed research files are
  untouched, so the fitted model stays valid.
- **Second restart (11:57, after the seed fix):** the seed thread was gone from the stalls; one 0.6 s
  stall remained 5 s after start with the host 99% busy: the ensemble's first rounds (300 ms of CPU,
  recomputing the 3 h composite while seeded rows changed it), the futures-candle fetch and the feeds'
  own start-up, all at once on 2 vCPUs. Max lag since start 1,391 → 503 ms. So the start-up is now
  staggered: feeds first; the seed after SEED_DELAY_S = 20 s; ensemble rounds and candle fetches only
  once the seed is in (their votes are "warming up" until then anyway; the card says "loading the last
  3 h of recorded data" for ~25 s). The first five stalls after a start are all recorded.
- **Third restart (12:07, staggered):** loop-lag max since start 95.6 ms (was 1,391). The stall watch
  still saw three 0.3 s blips in the first 8 s, with the loop thread alone on the CPU: start-up SQL
  compile and Gemini parsing. The Gemini adapter scanned its whole book (thousands of levels) with
  max()/min() on every update: 248 µs a message locally, a burst when the connect-time backlog
  arrives. Now the best bid / ask is kept per change and rescanned only when the best level leaves:
  3 µs a message (test: equals a full scan after each of 5,000 random messages). The book is also
  cleared on each (re)subscribe: levels removed while disconnected used to stay forever.
- **Fourth restart (12:15):** max 295 ms; the remaining blips were the loop thread compiling SQL. The
  recorder inserted with `pg_insert(model).values(rows)`: a new statement with one bind per value on
  every 1 s flush (233–235 ms of CPU for 2,000 rows; ~33 ms every second at the normal ~300 rows/s), and
  over 32,767 values (~3,300 spot rows, e.g. a backlog after a stall) Postgres refused the batch and
  those rows were lost (test reproduces it). Now `execute(stmt, rows)`: one cached statement, rows in
  pages; 25–37 ms for 2,000 rows; at most 2,000 rows per table per flush.
- **Verified (restart 12:32 UTC):** loop-lag max since start 25.2 ms, no stall recorded, recorder
  errors 0 (before: 1,391 ms at 11:39).
- **Measured locally** (3 h × 4 coins × 5 exchanges in Postgres, loop doing feed-like work): loop lag
  max 206–226 ms → 8–20 ms; ticks over 100 ms 3–4 → 0; seeding time unchanged (3.1–4.0 s).
- Alternatives: `sys.setswitchinterval` (shrinks each wait, not the contention); a worker thread
  with smaller batches (the GIL is still shared); seeding nothing (algos warm up for 3 h).
- Not this: the 5–15 s stalls of 11-26 22:58 – 11-27 06:33 (minutes after start, alongside the API's
  25–37 s Performance query, fixed by D51). None since; the health check timeline keeps watch.

## D56 — A window the Engine joined late is graded from its real first call (2026-11-27, owner's report)
- **Report:** "BTC 15 min says 22/28 but it called DOWN first from 7–7:15 and the market went up."
- **Cause (server data):** cpc-btc-updown-15m-2026-11-27-1200z was CALLED DOWN at 12:01:34 UTC (78.6%);
  the Engine restarted at 12:14:48 (a deploy) and saw the window from 98.8%: its first read was a
  LOCKED UP, the call ledger lives only in memory, so the record held no CALLED DOWN, and today's
  tally counted a win. 99 of the day's 495 live records (from 05:00 UTC) came from an Engine that
  joined late (restarts during today's deploys).
- **Fix:** (1) when the Engine picks up a window already under way it rebuilds the ledger's first
  lean / called / locked, flips and first side from `signal_events` (the call logged under a risk
  pause counts too). Grading memory only: the live signal logic is unchanged. (2) At start it repairs
  the last two days of records with `observed_from > 2%` from the same log, marks the D36 reversal
  (final call graded wrong when it ended on the other side) and sets result LOSS then. Idempotent.
- Alternatives: dropping late-joined windows from the tally (hides real calls); persisting the ledger
  on every tick (more writes for the same information the signal log already holds).

## D57 — Algos bar: every algo shown; combiner weights never negative (2026-11-27, owner's questions)
- "Only 10 slots on the algos bar, shouldn't there be 13": the bar hid algos with under 0.5% of the
  weight. Now every algo has a segment; near-zero weight is a thin grey sliver (E2E: 13 per live bar).
- "If it says 13/13 agree DOWN, why is there green on the bar": "agree" counts each algo's own call;
  the colour is the direction it pushes the combined vote (combiner weight × its call). The live model
  had negative weights (5 min: fast trend −0.19, breakout −0.15, higher timeframes −0.05, order flow
  −0.05, momentum −0.03; "position in the window" +1.01): the 13 algos read overlapping price data, so
  the free fit cancelled double counting with negative weights and an algo calling DOWN pushed UP.
- Fix: the combiner is fitted with non-negative weights (stacking with non-negative weights, Breiman
  1996): the most negative algo is dropped and the rest refitted until none is negative; a dropped
  algo weighs 0. MODEL_VERSION 5; a model with any negative weight is refused. Research stage, paper
  only; the refit's "algos" section judges it like any change.
- Alternative not taken: colour the bar by each algo's own call (hides how the vote is really made).

## D58 — Redesign: the "hairline" look (2026-11-27, owner's references)
- Owner sent three screen recordings to follow: a dark Framer product site (near-black, 1 px hairlines,
  large light type, small uppercase nav, a section index, one thin line chart with a red crosshair and
  a monospace tooltip, "FIG" captions, status dots), Shopify Editions (monospace numbered lists, panel
  grids) and a dark agency site (green-black glow, faint perspective lines, one bright rising curve with
  glowing points, big numbers, white pill buttons, a pill "Menu").
- Applied at the design-system level so every page changes: tokens (ink #09090b, hairline #222228,
  muted grey; colour kept for meaning: lime UP, red DOWN, violet a call, gold LOCKED), Geist and Geist
  Mono (self-hosted, OFL, pinned 5.3.0; the CSP allows only own fonts), pill buttons (primary = white),
  monospace labels/captions/numbers, dot state badges, numbered page heads with a two-tone title,
  thin gauges, hairline progress, charts with horizontal gridlines only, red time crosshair and a
  "Fig ·" caption, a full-screen phone menu behind a pill "Menu", staff pages under one "Staff" menu,
  a sign-in page with the rising curve. Light mode has its own matching tokens.
- Kept: every fixed-size slot from D54 (no jitter; E2E checks card heights and page width), the
  chart library's attribution logo (its licence asks for it).
- Alternatives: a component library (Radix/shadcn) — more dependencies for the same look; a full
  monochrome palette — loses the meaning of colour on calls.

## D59 — GitHub Actions minutes: CI split so a dashboard change runs only the dashboard's tests (2026-11-27)
- The repository is private, so Actions is billed: GitHub Free includes $12 of compute a month
  (≈ 2,000 minutes at $0.006/min on the standard Linux runner; docs.github.com "GitHub Actions
  billing", read 2026-11-27). Nov 1–27 used 2,045 billable minutes (≈ $12.27): CI 1,420, edge research
  204, health checks 137, deploys 112, E2E 59, others ~110. GitHub then stopped starting jobs
  ("recent account payments have failed or your spending limit needs to be increased").
- A CI run averaged ~11.4 billable minutes (backend 4.4, compose smoke 2.9, infra 2.1, frontend 1.0,
  gitleaks 1.0), for every push that wasn't docs/ops-only, including dashboard-only pushes.
- Now: `CI` skips pushes that only change frontend/; `CI · frontend` (frontend tests + gitleaks) runs
  when frontend/ changes. Pull requests run both. A dashboard-only push: ~11 → ~2 minutes. Ask Claude
  also watches the new workflow's failures.
- Not done: making the repository public (Actions would be free, but the code, research and
  infrastructure would be public) — the owner's call.
- 2026-11-30: the infra job moved to `CI · infra` (runs when infra/ or workflows change). Estimated
  month: ~1,600 billable minutes (~$9.60), inside the free $12. Self-hosted runners are free per the
  same page; not on the trading server (jobs would share a machine with the bot and its keys).

## D60 — Optional self-hosted runner on the owner's PC (2026-11-30)
- Self-hosted runners don't use the account's Actions minutes (GitHub billing docs, read 2026-11-30).
  Every job now runs on `${{ vars.RUNNER || 'ubuntu-24.04' }}`: with no repository variable nothing
  changes; `RUNNER=self-hosted` sends all jobs to the owner's PC.
- The PC runs Ubuntu 24.04 in WSL 2, prepared by infra/runner/setup-wsl-runner.sh (what the jobs use
  from GitHub's image: git, jq, Python 3.12, Docker + Compose, Node 22 and Go from checksum-verified
  official downloads, AWS CLI v2, GitHub CLI). /etc/wsl.conf turns off Windows drive mounts and
  interop, so jobs can't reach the owner's Windows files. Guide: docs/self-hosted-runner.md.
- Not on the trading server: jobs would share a machine with the bot and its keys.
- Not a second free GitHub account: the Terms allow one free account per person.

## D61 — Repository made public (owner, 2026-11-30): what changed for safety
- Owner made the repository public so GitHub Actions minutes are free.
- Owner's email was in config/deploy.env (public file and history) and printed in run logs (each
  step's env). Removed from the file; the setup buttons read the repository secret OWNER_EMAIL
  (or the variable); settings.sh masks it in logs. It stays in git history and in old run logs
  until the owner deletes those runs / rewrites history (owner's call).
- Pull requests (anyone can open one now) always run CI on GitHub's machines, never on a
  self-hosted runner. Buttons still run only for the owner (D18); Fix with Claude answers only
  OWNER comments.

## D62 — Anti-flip settings and a flip study (2026-12-01, owner: "can we reduce the flips")
- A call reversed the moment the other side reached CALLED (75%). Nov 30: first side right vs tally
  win (flip = wrong) was 74.9 vs 69.3% (5 min), 65.1 vs 52.6% (15 min), 71.6 vs 54.5% (1 h): many flips
  were wobbles on calls that ended right.
- New thresholds (defaults = original behaviour, tested): `flip_confidence` (bar to reverse; the higher
  of it and `called`), `flip_hold_s` (the other side must hold that bar this long), `call_hold_s` (the
  first call must hold `called` this long). While waiting, the card shows LEAN on the new side.
- `python -m ticklock.research.edge flips` (button mode `flips`) replays the real calling logic
  over recorded markets at the backtester's decision points (every ≥ 5 s), six hours at a
  time (1.4 GB container), for 13 variants; per window: called %, tally win % (95% CI), first side
  right %, flipped %, call timing, price, EV of buying the first call (fee + 1¢, held to settlement).
- Settings change only after the study, then backtest → paper → live gates. Live trading stays off.
- Correction (first server run, 2026-12-01): it timed out at 100 min with no output. Replay is cheap
  (~0.15 s a market); loading was not: the ORM loader parsed every recorded book second of a week.
  Decisions are actually every ≥ 5 s (as the backtester), so holds resolve to ~5 s. Now a lean
  raw-SQL loader (one index query per coin per chunk, only decision rows parsed), each 6 h chunk's
  rows saved under `flips-cache/<settings+code hash>/`, and an 80-min budget: a run that hits it
  reports what it covered as PARTIAL and the next run resumes. Alternative (raise the SSM timeout
  to hours) rejected: no output until the end, and a kill loses everything.
- Result (run 46579101938, backtest, 7 days, 570 trusted recorded markets: 473 × 5 min, 95 × 15 min,
  2 × 1 h; 56 s). Tally win % (95% CI), current → `call_hold_s` 30 + `flip_confidence` 0.85 +
  `flip_hold_s` 30: 5 min 77.4 (73.4–80.9) → 86.0 (82.5–88.8), flipped 22.0 → 12.8%, first call at
  29 → 44% of the window, price 79 → 83¢, EV −2.5 ± 3.6 → −0.8 ± 3.2¢; 15 min 64.2 (54.2–73.1) →
  74.7 (65.2–82.4), flipped 35.8 → 21.1%; 1 h: 2 markets, no conclusion. Flip-only settings can't
  beat the first-side-right ceiling and leave EV unchanged; the 30 s first-call hold is what makes the
  first call more often right (later and dearer). Best of 13 variants chosen on the same data, so the
  gain is optimistic; no variant shows a trading edge (every EV interval includes zero or is below it).
  Recommended for the calls (paper first): call hold 30 s, flip needs 85%, flip must hold 30 s.

## D63 — The algos' model file name carries its version (2026-12-01)
- Found in the health check after the D62 deploy: Engine `ensemble: model file refused: unknown model
  version`. The daily scheduled edge job (cron 08:23 UTC, plus a run on 2026-11-30 21:30 UTC) runs
  from the default branch `main`, still at 889c29d (2026-11-27, before D57). It refitted with that old
  code and overwrote `ensemble-model.json` with a version-4 model; the Engine (version 5) correctly
  refused it, so the 13 algos stopped voting from 2026-11-30 ~21:30 UTC.
- Fix: the file is `ensemble-model-v{MODEL_VERSION}.json`; the research job writes and the Engine reads
  only that name, so older code writes a file nobody reads. (The code-hash check already refused it;
  now it can't replace a good model.) Then a refit on the deployed commit restores the algos.
- Still needed: a model is valid 4 days, and the only daily refit runs from `main`. Until `main` has
  the current code (owner's call: merge the branch), refits are by the research button on the
  deployed commit. Alternative (a server timer running the refit) needs the setup button; not done.
- Stricter calls (owner: "looking for 80% or greater"; run 46715965071, backtest, 14 days, 2,947
  trusted recorded markets: 2,245 × 5 min, 619 × 15 min, 83 × 1 h). Tally win % (95% CI) / called % /
  first call at % of window / EV ¢: current 73.7 / 60.7 / 50.6. Called 90% + hold 30 s + flip 95% 30 s:
  5 min 97.0 (96.2–97.6) / 97.7 / 69 / −1.2 ± 1.3; 15 min 90.4 (87.8–92.5) / 99.4 / 61 / −3.6 ± 2.6;
  1 h 84.3 (75.0–90.6) / 100 / 51 / +0.1 ± 7.4. Called 85% + hold 30 s: 94.9 / 85.9 / 74.7 (1 h).
  Recommended to the owner (one setting for every window): called 0.90, called_exit 0.85,
  call_hold_s 30, flip_confidence 0.95, flip_hold_s 30. A higher record comes from calling later at
  a higher price; buying the first call stays at or below break-even after fees in every variant.
  Best of 9 chosen on the same data. Raising `called` also changes when the paper strategies that
  enter on CALLED trade (paper only; live is off).
- Lowest price after the call (run 46758862389, same 14 days; decision points every ≥ 5 s). Called
  90% + hold 30 s: price at call → average lowest later: 5 min 94.0 → 84.3¢ (right calls 94.4 → 89.2),
  15 min 90.7 → 73.0 (91.2 → 81.8), 1 h 84.1 → 60.2 (84.3 → 68.3). Resting buys 5/10/20¢ under the
  call price fill less often on calls that turn out right (adverse selection): every 5 and 15 min
  dip buy loses −6 to −22¢ per fill after fees; 1 h ranges straddle zero (≤ 71 fills). Not a strategy.
- Fixed-price buys after the call (run 46763561083, same 14 days). 5 min, current rule: of calls made
  above the price, reached 70¢ 48.6% / 65¢ 46.3% / 60¢ 42.5%; fills won 63.1 / 57.9 / 51.9%; EV per
  fill −9.2 ± 3.2 / −9.6 ± 3.2 / −10.8 ± 3.3¢. Losing for every rule and level on 5 and 15 min. 1 h,
  current rule: +2 to +11¢ per fill but ± 12–18¢ on ≤ 60 fills: unproven, a paper candidate only.

## D64 — Paper-fill audit before trusting any paper profit (2026-12-01)
- Owner: "find an approach that makes money … don't stop looking". The only large positive sample is
  the `called_edge` paper record (1,223 trades, +4.2 ± 0.9¢ per contract), and most of it comes from
  early exits. The paper exit sells the whole position at the best bid with no size check, and paper
  entries fill on the book the Engine saw with no latency. So before any search: `python -m
  ticklock.research.edge audit` (button mode `audit`) re-prices every closed paper trade from the
  recorded book 0.5 s after each decision, only the size on the book (top 10 levels), taker fee on
  each fill; unsold exit size is held to settlement. It reports recorded vs re-priced vs held P&L.
- A strategy counts as an edge only if its re-priced P&L interval is above zero, then on a later
  holdout, then in paper, with the D-gates (≥ 300 holdout trades, FDR, deflated Sharpe). Live stays off.
- Audit result (run 46766540688, 30 days, 2,931 closed paper trades, re-priced 0.5 s late, book size
  only, taker fee): `called_edge` recorded +4.3 ± 1.0¢ → re-priced +1.3 ± 1.0¢ per contract (n 1,185;
  held to settlement −0.2 ± 2.3); with 2 s orders +1.0 ± 1.0; BTC +1.7 ± 1.1 (807). No exit was too
  thin for the paper size. `favorite` 1 h +5.0 ± 4.5 (103). Every other strategy's interval includes
  zero or is below it. Almost all paper trades are from the first half of the 30 days.
- Exit study (run 46768005283, 14 days, 2,947 recorded markets, decisions every ≥ 5 s, 1¢ slippage
  each way, taker fee both ways): buying at the call and selling early loses −6 to −10¢ per contract
  on 5 and 15 min in train AND test for every (min_edge, exit_margin); held to settlement −2 to −4¢.
  1 h: train positive when held (+10 to +16¢, n ≈ 40), test negative (−6 to −10¢, n ≈ 39) — noise.
  So the paper early-exit profit did not persist in the last 14 days. Not an edge.
- Edge rules (pre-registered before the run): the research model (M1 logistic) beats the price on
  5 min out of sample (gain +31.8, CI +7.9…+55.8, n 7,063; walk-forward +7.0, +2.0…+12.1), but the
  rule grid only had confidence bars. Added 24 rules: buy the model's side the first time its
  probability beats the cost + 1¢ slippage + taker fee (Θ 0.095) by 2/4/6/10¢, by 10/25/50% of the
  window, skip none/all. They join the same Benjamini–Hochberg family and gates as the other rules.
  Kept out of config.py so the live algos' model hash doesn't change.
- Edge-rule result (run 46769821550, research model on the newest slice, never used for fitting or
  choosing): every edge rule is positive; on 5 min the model beats the price, on 15 min it is worse
  than the price (models table), so 15 min is excluded. `edge ≥ 4¢ by 25%, skip none`: 129 calls,
  72% right at 58.7¢, +10.2¢ per contract (CI +1.4…+19.0); 5 min alone 118 calls, 73%, +11.0¢.
  `edge ≥ 2¢ by 10%`: 204 calls, +7.3¢ (+0.1…+14.5). None passes the gate: under 300 calls and not
  significant after Benjamini–Hochberg across ~480 rules. A candidate, not an edge.
- So it goes to paper as strategy `research_edge` (stage "research", paper only): the research job
  exports M1 (`research-m1-v1.json`, code-hashed, 4-day max age; `predict` equals the research M1
  exactly, tested); the Engine reads it at 5/10/25% of each window (within 4% after the checkpoint),
  with the ensemble's live inputs and coverage gate; the strategy buys the model's side on 5-minute
  windows when P(side) − (aged-book price + 1¢) − taker fee ≥ 4¢, holds to settlement. Every risk
  block, the spoof filter, sizing, jitter and re-check apply as for the algo strategy. Live stays off;
  promotion needs its own ≥ 300 paper trades with the D-gates.
- Clean review of `research_edge` (adversarial subagent, 2026-12-01). Fixed:
  the probability is read once at its checkpoint, so it is priced at that moment (`read_price`,
  `read_edge`) and an entry needs the bar cleared then and the price within 1¢ of it now (a falling
  price would make a stale probability look like a bigger edge); the mid comes from the
  spoof-filtered book and only from a quote research could have used (0 < bid < ask < 1, < 120 s
  old), else the checkpoint is retried within its 2% slack; reads only on 5-minute windows and the
  5/10/25% checkpoints; no resting (patient) entries for it; the model's code hash also covers
  analysis.py and stats.py; the file is exported only when the research chose M1, and removed when
  the newest run doesn't back it or fails; a bad file of any kind is refused, the old model dropped
  and open reads cleared; `scale` and a future `trained_through` are validated; the ensemble's
  status is no longer set by M1-only rounds; status heartbeat shows `research_model` and read
  counts. Not changed (noted): the calibration map is stored rounded to 3 decimals (≤ 1e-3 in logit);
  features are taken at the read second, up to 6 s after the checkpoint; the strategy has no
  automated promotion path (the nightly backtest gate can't evaluate it; it stays in paper, stage
  "research", until a dedicated gate on its own paper record is written); the daily schedule on
  `main` writes a file this Engine refuses (safe; shown as "model file refused").

## D65 — Model files named by their code; a second sample for the edge rules (2026-12-02)
- PR #47 merged (owner: "merge the pr"): `main` = the deployed code, so the daily refit fits models the
  Engine accepts. But any later change to the hashed research code would make the next daily run
  (from `main`) write a refused file over the good one under the same name (the D63 failure again).
  Now both files carry the code fingerprint in their name (`ensemble-model-v5-<code>.json`,
  `research-m1-v1-<code>.json`): the Engine only reads the file fitted by its own code, and a run of
  any other code writes a different file. Old files are left in place (a few hundred KB each).
- M1's design (base columns) now lives in m1live itself instead of being imported from analysis.py,
  and analysis.py left the fingerprint; the exact-equality test against analysis' M1 guards it.
- Owner: "keep looking for more edges". The edge rules are re-scored on the walk-forward period
  (earlier weeks, each block predicted by M1 fitted only on earlier blocks): report section
  `edges_wf`. The feature screen and M1's penalty used that period, so it is a second sample, not a
  clean holdout, and it is its own multiple-testing family.
- Walk-forward result (run 46782914015): `edge ≥ 4¢ by 25%, skip none` 46 calls, 82.6% right at 61.3¢,
  +18.2¢ (+1.0…+35.4), 5 min 45 calls +17.7¢; `edge ≥ 2¢ by 25%` 129 calls, +10.1¢ (+2.5…+17.7, passes
  BH in its family), 5 min 99 calls 81% +14.2¢; 15 min and 1 h are again weak. Both samples agree on
  5-minute windows; all four coins positive. With the risk filters on (`skip all`) the samples are
  small (12–22 calls) and the intervals wide. Added paper strategy `research_edge_2c` (2¢ bar, else
  identical) to collect forward trades about twice as fast; both stay paper.

## D66 — SquawkBot is built on the deployed branch; its decisions are D66–D73, migration 0009 (2026-11-30, renumbered twice on 2026-12-02)
- The build prompt said "new DECISIONS start at D53". On the branch the server ran when this build started
  (`claude/ticklock-project-setup-58oowt`, deploy of 2026-11-30 17:44 UTC) D53–D61 already existed; `main`
  then stopped at D52 and was 48 commits behind. Building on `main` would have rolled back D53–D61 on the next
  deploy (the D47 trap). **Chosen:** start from the deployed branch.
- While this build ran, another session deployed D62–D64 (anti-flip settings, versioned algos model, paper-fill
  audit) and brought `main` up to it (PR #47, 2026-12-01), then D65 (model files named by their code,
  a4dfa03, deployed 2026-12-02 00:55 UTC). This branch first numbered its entries D62–D69; they are now
  D66–D73, and the other session's commits are merged in, so none of D62–D65 is lost. Migration **0009** is
  the next free number (no branch has one).
- Alternative: renumber the other session's D62–D64 — rejected; its commits and run summaries cite them.

## D67 — SquawkBot: a second bot that enters on price and time left and exits with a stop (2026-11-30, owner's request)
- Two strategies under bot family `squawk` (`StrategySpec.bot`): `squawk_cross` ("SquawkBot · threshold") and
  `squawk_dip` ("SquawkBot · dip"). Each has its own PaperBook, stage and P&L; the UI also shows a SquawkBot total.
- All rules are pure code in `backend/ticklock/squawk.py` (no I/O): the entry state machine (threshold
  confirm, per-(strategy, slug) dip arming) and the exit state machine (stop trigger with confirmation,
  floor, IOC then resting floor sell, take-profit). The Engine and the simulator (`research/squawk_sim.py`)
  call the same functions; a parity test feeds both the same book stream.
- "The risk filters and halts in NO_ENTRY" are read as the two non-model members of NO_ENTRY: a halt
  (`Conditions.halt_reasons`, incl. the kill switch) and a risk filter (`Conditions.risk_reasons`: spread,
  thin/spoof-like book, chop, volatility spike, macro event). Model states (WATCHING, FLIPPED,
  LOCKED_AT_RISK) don't gate SquawkBot because it doesn't trade on the model — except with the optional
  `require_model_agree` filter (CALLED/LOCKED on the same side). A blocked trigger is still recorded and
  graded at settlement (D29), in table `squawk_triggers`.
- Prices: UP buys at the best ask, DOWN at 1 − best bid; the held position is valued at its sell price
  (UP best bid, DOWN 1 − best ask). Only aged, unflagged levels count (D30). Sizes are capped by the
  usual 20% depth rule, the 3%-of-balance risk cap, exposure caps and loss breakers.
- Positions stay keyed (strategy_id, slug); one entry per market by default; no re-entry after a stop by default.

## D68 — Live exits stay off until selling early is verified; fee coefficient is now 0.11 (2026-11-30)
- docs.polymarket.us (read 2026-11-30, `docs/market-mechanics.md` "Selling before resolution"): UP can be
  sold with `ORDER_INTENT_SELL_LONG`, but how a NO position is closed is contradictory (SELL_SHORT in the
  API enum vs "buy YES back" on the Orders page), SELL_SHORT's price terms are the open NO-side question,
  and an oversized sell can open a short. Selling pays the taker fee; settlement pays none.
- **Chosen:** hard rule `LIVE_EXITS_ENABLED = False`. While False: `validate_order` refuses every sell intent,
  `LiveBroker.submit_exit` refuses, the Engine runs SquawkBot in paper whatever its stage, the API refuses a
  promotion to live and the nightly gate never auto-promotes it. Tests in `test_hard_rules.py` and
  `tests/api/test_api.py`.
- **Fee finding:** the live market list shows `feeCoefficient: 0.11` on 16/16 open Up/Down markets (the
  app Tier 1 taker rate since 2026-11-25), above the 0.095 fallback D35 called the highest tier. API
  orders pay 0.0695 per the docs. The SquawkBot simulator reports P&L at the market's own Θ and at 0.095
  ("conservative", as asked) — and the headline uses whichever of the two costs more, so the headline can't
  understate fees. Flagged: 0.095 is no longer the worst case; the Engine's fallback is unchanged.
- Alternative: implement live exits with SELL_LONG only for UP — rejected until one real order proves a sell
  closes without flipping.

## D69 — A resting exit sell may outlive a fast move only if it can't hurt (2026-11-30)
- The hard rule "cancel resting orders on fast moves" stays exactly as D46 implements it for entries.
- A resting exit sell (the floor sell after a stop) is exempt, because cancelling it on a fast move —
  usually the move that triggered the stop — would leave the position unprotected. It is exempt only when
  all three hold, checked by `squawk.exit_order_problem` before every placement and every tick:
  (1) its quantity never exceeds the held quantity; (2) its price is never below the floor
  (entry − max loss per share); (3) it can never open or flip a position (sell side = held side, reduce-only).
  Any failure cancels it at once. Hard-rule tests cover each condition.

## D70 — Halts, the dead-man switch and the kill switch cancel exit sells too (2026-11-30)
- On a halt, a lost heartbeat or the kill switch, resting exit sells are cancelled like every other order
  and the position rides to resolution (the dead-man cancel-all already covers live orders; paper follows
  the same rule). Risk filters (spread, thin book, chop…) never block an exit: they only stop entries.
- On restart the Engine re-places paper floor sells for SquawkBot positions still open (live has none).
- While a market is halted no exit order is sent (a halt stops all new orders); a position that was only
  holding keeps its stop and may fire after the halt clears. A position whose floor sell was cancelled by
  the halt stays RIDING to resolution, as asked: no second floor sell after a halt.

## D71 — How the SquawkBot simulator fills, splits and sweeps (2026-11-30)
- **What it replays:** trusted settled markets only (the backtests' degraded-recording test), data from
  2026-11-09 and from the first `engine:loop` sample on. For each market it rebuilds the Engine's 250 ms
  tick: the latest recorded book replayed through the same `SpoofFilter`, the same halts and risk filters
  (shared code: `risk.engine.market_risk_reasons`), CrackerBot's logged call as of that moment
  (`signal_events`), the index second already published (t − 1 s). Same `SquawkMarket` as the Engine.
- **Fills:** IOC entries decide on the book at t and fill on the aged book at t + 300 ms latency + the
  50–400 ms entry jitter (seeded), after the Engine's re-check; IOC exits at t + 300 ms. Taker fee per fill,
  banker's-rounded, capped by the rounded total. Resting dip buys and floor sells fill only when the price
  trades ≥ 1¢ through the limit, at the limit, maker fee 0. A resting buy sits below the market, so its
  size is capped at 20% of the whole rested side (an IOC: 20% of the depth at ≤ its limit).
- **Fees reported three ways:** each market's own Θ, Θ 0.095 (D35) and the higher of the two. The headline
  is the higher ("conservative") unless the dashboard's switch is off (then the market's Θ).
- **Split:** oldest 70% of markets (by window end) in-sample, newest 30% holdout, a one-hour gap between
  (D34). Headlines are holdout. The sweep (research only, D45) runs on the in-sample slice alone; per
  strategy it picks the best *lower* 95% bound of EV per trade with ≥ 30 trades, reports BH-FDR (q = 0.10)
  across the whole grid and deflated Sharpe, then judges each pick once on the holdout.
- **Sweep shortcut:** an entry setting is simulated once (stop off), then each stop setting is replayed on
  that position with the same exit driver. Exact when one entry per market and no re-entry (the defaults
  and the grid); a test proves it equals a full run.
- **Nightly:** the gates are unchanged; SquawkBot's holdout figure (last 21 days) joins the same BH-FDR
  pool and deflated-Sharpe check as CrackerBot's candidates.
- **Not simulated (printed on every report):** caps that span markets (open positions, exposure, loss
  breakers) and the global order-rate limit; chop is counted from the 1 s index crossing the price to beat
  (the Engine uses its model's z); books are recorded at most every 250 ms.
- **1-minute backfill:** entries only, held to resolution, labelled "BACKFILL — stops not simulated", in
  its own report; never merged with recorded results.
- Alternatives: a second, event-time simulator (faster, but its decisions could drift from the Engine's);
  re-running every (entry × stop) pair in full (≈ 5× slower on the server's single research CPU).

## D72 — SquawkBot in the Engine: paper only, one desk, restart and halt rules (2026-11-30)
- `engine/squawk_desk.py` runs both SquawkBot strategies on every open 5m/15m/1h market whose profile is
  on (independent of CrackerBot's `windows`). It builds the observation with `squawk.observe` from the
  Engine's own Conditions (halts, risk filters), the aged book and CrackerBot's call — the same function the
  simulator uses; a parity test feeds both one book stream and requires identical decision lists.
- Entries: market must read OPEN; breakers, the open-position cap, exposure caps (per strategy, as
  CrackerBot's paper books) and SquawkBot's own order-rate limiter (sells count too) apply. IOC buys wait
  the 50–400 ms jitter and re-check the condition on the book as it is then. Paper fills use the aged book.
- Sells are never blocked by a risk filter. If the rate limit is reached a due sell waits one tick (the
  self-imposed limit is ~300× under the venue's, so this can't threaten the venue limit either way).
- Exit state is saved on the trade (`bot_trades.details`, migration 0009); the counterfactual held P&L and
  the exit price are written at settlement (`held_pnl`, `exit_price`). Blocked triggers and unfilled dip
  armings go to `squawk_triggers` and are graded at settlement with the conservative fee.
- Restart: open SquawkBot paper positions are rebuilt from their saved state and a resting floor sell is
  re-placed (as the build asked). The dead-man switch acts on live venue orders, of which SquawkBot has none
  while live exits are off; the kill switch cancels SquawkBot's paper floor sells (position rides) and its
  resting dip buys.
- `exit_policy = exit_if_better` never touches SquawkBot positions (they have their own exits).

## D73 — SquawkBot on the dashboard (2026-11-30)
- New page `/squawk` (nav "SquawkBot", all signed-in members; the backtest form is admin-only). Tabs Paper /
  Live / Backtest, never mixed. Every P&L card is the rule-8 figure from `research/pnl.py`: net P&L after
  fees and slippage with its label (PAPER / LIVE / BACKTEST, and in-sample / holdout), n and win rate with a
  Wilson 95% CI, EV per trade and per $1 contract with 95% CIs clustered by clock hour, fees, slippage, max
  drawdown, profit factor, the break-even win rate at the average entry, the stop count and the stops' net
  effect against holding (saved on losers / cost on winners); settings hash, date range and data source
  underneath. Fewer than 100 trades shows a warning instead of letting the number stand alone.
- Trades list with exit types and a link to the market; each row opens the side's buy/sell price path with
  the entry, stop trigger and floor drawn on it (from the existing `/api/markets/{slug}/series`).
- `/api/performance` takes `?bot=crackerbot|squawk`; Strategies and Bot group by `bot`; a SquawkBot strategy
  shows "Live is blocked by a hard rule" and no promote button.
- Settings: group "SquawkBot" laid out per window (15 min open) and per part (window, threshold entry, dip
  entry, threshold stop, dip stop); prices shown in ¢, times as min:sec (stored in seconds), confirmation
  times in ms. Checked at 390 px and 1280 px in Chromium against a local API with throwaway data: no page
  wider than the screen.

## D74 — Settlement can't be held up by one odd window; grade from the side the venue paid (2026-12-08)
- Owner: "Why are the final market positions not being recorded and the record not displaying on the
  signal page". Cause (docs/failures.md 2026-12-08): the venue resolved 151 Up/Down windows (window ends
  2026-12-06 22:50 → 12-07 01:00 UTC) with a `settlementPrice` but `priceToBeat: null`. The Engine graded
  only when both were stamped and gave up (VOID) only on windows it could not find, so these waited for
  ever and pinned the start of its settlement scan at 22:49. The scan lists by market id and stopped
  after 10 pages; the venue's new range / above-below crypto markets (since 2026-12-06, ~100 per coin
  and hour) grow that listing ~450 rows an hour, so from ~07:00 UTC on 12-07 every new 5 m / 15 m
  window (and from ~21:00 every 1 h window) fell past page 10 and was voided 2 h after its end.
- Outcome: `outcome()` is the side the venue paid (`outcomes` ["Yes","No"], `outcomePrices` exactly 1/0,
  status RESOLVED; Yes = Up), else settlement ≥ price to beat as before. Checked on every Up/Down window
  listed 2026-12-06 12:00 → 12-08 12:00: the two agree on all 3,157 that have both, and on the 151 the
  payout agrees with settlement vs the previous window's settlement (= the price to beat, 3,141/3,141).
  The payout decides P&L, so it wins a disagreement; the Engine emits a WARN when they differ.
  Alternative rejected: grading the 151 from the price to beat seen while open — it is not the record
  of what paid, and wasn't always seen.
- Scan: looks back at most 15 min (from the oldest ungraded window) and only at resolved markets
  (`endDateMax` = now + 2 min leaves out the thousands of pre-listed ones); a window it hasn't settled
  90 s after its end is looked up by slug (8 a pass, each at most once a minute); seen or not, no result
  2 h after the end → VOID. `last_list_truncated` logs a scan that hit its page cap. The upcoming-window
  query's cap went from 5 to 20 pages (from :30 each hour its range holds the ~400 hourly markets that
  expire then). Alternatives: more pages (only moves the cliff), a type filter on the listing (not
  documented, UNVERIFIED).
- Positions restored at start-up whose window the Engine no longer tracks were never closed (120 open
  paper trades on 12-08). The settlement pass now closes them from the venue's result, a few a pass.
- Repair (signals/resettle.py), once in the background 90 s after start, last 3 days: live records
  with no outcome get outcome, result (D36 rules) and right/wrong; tracked windows with no record get
  one rebuilt from the signal log (source `history`: their checkpoint reads were only in memory) and a
  RESOLVED event; paper trades closed VOID at resolution get WIN/LOSS and P&L, and the Engine's paper
  books are updated; market rows get status, settlement and outcome. Live trades are never touched.
  Windows the venue hasn't resolved stay VOID. Idempotent.
- Heartbeat shows `unsettled` (ended > 90 s, no result) and `orphan_positions`; the health check prints
  void records per day so a repeat is seen within hours.
- Tests: `tests/test_settlement_scan.py` (recorded payloads of a resolved window without a price to beat
  and a normal Up window, the scan, look-ups, VOID, orphans, the disagreement warning, the books),
  `tests/api/test_resettle_db.py` (repair against Postgres, a second run changes nothing).

## D75 — A person's deliberate action is not a hard-rule breach (2026-12-18)
- The live gate's `no_hard_rule_breaches` counted every RISK/CRITICAL event since a strategy entered
  paper. The 16 kill-switch drills of 2026-11-30 (32 events, actor `admin:6`) therefore failed it for
  every paper strategy, for good (health check 48070879299). The Live switch would have done the same:
  turning it on would have sent an eligible strategy back to paper at the next nightly run.
- Now a breach is a RISK/CRITICAL event raised automatically (actor not `admin:`/`user:`): dead-man
  switch with live on, a changed venue rule, a strategy dropped back to paper. That last one names its
  strategy and counts against it only. The Engine's own kill-switch event is a RECORD, not a FAULT,
  when a person pressed the switch.
- Alternatives: count only events labelled FAULT (the Engine's echo of a dashboard kill was a FAULT, so
  the 16 drills would still block); reset `paper_since` after drills (loses two weeks of paper record
  and needs doing after every drill); exclude only test accounts (a drill from the owner's own account
  would still block). A person who stops trading because a strategy misbehaved moves it back to paper
  on the Strategies page; that is the record of it.

## D76 — A holdout for the four strategies the nightly replay couldn't judge (2026-12-18)
- The nightly backtest gave `feed_lag`, `algo_ensemble`, `research_edge` and `research_edge_2c` no
  holdout trades (n = 0 since they existed): its replay rebuilds the Engine's signal from the index
  alone and passes no spot fair value, book age, ensemble vote or research-model read. None of them
  could ever pass the backtest gate, so none could reach live (owner: "do 2").
- **Research model and ensemble** (`research/edge/holdout.py`): the Edge research job already fits
  both on its older 70% and predicts its newest 30% once. It now applies each strategy's live entry rule
  to those predictions and writes `holdout-trades.json` next to the model files. Research model: a
  5-minute window, the first checkpoint ≤ 25% whose read beats the side's ask + 1¢ + the market's own
  taker fee by the bar (4¢ / 2¢). Ensemble: the first checkpoint ≤ 50% with ≥ 7 algos voting, ≥ 6 on
  its side, ≥ 65% of the pull, ≥ 75% sure and a 2¢ edge (the vote vectorised and tested equal to
  `ensemble.apply`). Held to settlement. Only windows that opened after the rule was frozen count:
  research rules 2026-12-02 02:00 UTC (chosen on the slice up to then, D64/D65), ensemble 2026-11-28
  (D41 bars, D53 algos, D57 combiner). A rule change fails a test until its freeze date moves.
- The nightly gate reads the file (`nightly.edge_holdout`) and sizes each trade as its replay does
  ($5 × the CALLED size fraction, contracts = $ / (price + 1¢ + fee)). Missing, older than 3 days, of
  another version, written for different parameters, or malformed → n = 0 with the reason: never a pass.
- The ensemble is refitted for this (about a minute) instead of taken from `ensemble.evaluate`:
  `ensemble.py` is part of the live model file's fingerprint (D65), and changing it would make the
  Engine refuse the daily refit from `main`.
- **feed_lag** (`research/spotpath.py`): the nightly replay now rebuilds the Engine's raw-index
  estimate for recorded markets — per second the median mid of spot quotes under 3 s old from ≥ 2
  exchanges (from `spot_ticks`, in SQL, one asset-day at a time), the basis EWMA (half-life 120 s) on
  each index print, its tracking error — tested equal to `RawIndexEstimator` second for second. Each
  decision gets the spot and index-only fair values as `_fair` computes them, and book age = time since
  best bid/ask last changed in the recorded snapshots.
- What the replays can't copy, and which way it leans:
  - the edge-research holdout doesn't apply the risk filter or the main signal's state (the paper
    record does): it can include trades paper would have blocked, either way for P&L;
  - the ensemble votes only at the 5/10/25/50% checkpoints (the Engine re-votes every few seconds), and
    `feed_lag` is decided on recorded book events with an index-based signal (the Engine's signal uses
    the spot estimate): both see fewer entries than the Engine, so they reach 300 trades later, never
    sooner;
  - book changes were recorded at most every 250 ms, so book age is ±250 ms against the 400 ms bar.
- The Edge research job writes the file from the commit it runs. The scheduled run uses `main`: until
  this is merged there, press **Edge research (read-only)** on this branch after deploying.
- Alternatives: give the nightly replay the ensemble and research model directly (needs every feature
  at every decision second: hours per night on the server, and the same models refitted twice); skip
  the freeze date (judges a rule on the slice it was picked on — the selection bias the gate exists to
  stop); judge these strategies on their paper record alone (the backtest gate is a hard rule).
