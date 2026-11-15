# Test report

Date: 2026-11-03 · Live system: https://ticklock.z2jc2n7trs.workers.dev · Server
`i-02ea801d5089560da` (c7i-flex.large, us-east-1) · Mode: **paper only** (Live switch off).
Your Polymarket US keys are on the server (saved and checked at intake, synced on every deploy); they're
used only for read-only balance checks and the preview-only NO-side probe.

Everything below was run, not assumed. Where a check could not be run, it says so.

## 1. Automated tests

| Suite | Result | Where |
|---|---|---|
| Backend unit (incl. one test per hard rule, chat safety, redaction, fees, fair value, settlement convention) | 90 passed | local, and CI job "Backend" |
| Backend API against real TimescaleDB + Redis (auth, roles, 2FA re-confirm, CSRF, kill switch, settings bounds, chat, logs, AI prompt fencing) | 17 passed (16 HTTP + 1 WebSocket) | local, and CI with service containers |
| Frontend unit (format honesty, chat renders text not HTML, link safety) | 6 passed | local, CI, and the deploy-frontend button |
| Deploy-script control flow (fake AWS CLI: Free-plan fallback, rollback cleanup, never deletes a stack that held data) | 7 passed | local, CI |
| E2E local (desktop + Pixel 7, against a local API with test accounts) | 20 passed, 2 skipped (security headers come from Cloudflare, so they're checked on the live site) | local |
| **E2E on the live site** (desktop + Pixel 7) | **20 passed, 0 failed, 0 flaky** in 44 s | run 41667481824 |
| CI run 41633173221 | backend ✅ frontend ✅ secret scan ✅; workflow lint found shellcheck notes → fixed in d43263e | GitHub Actions |

### Live E2E run 41667481824 — what it proved on the deployed system

| Area | Tests |
|---|---|
| Sign-in through the real page: member, moderator, admin with 2FA | 3 setup tests |
| **Kill switch drill** (paper mode): stop all trading, then restart, each confirmed with a fresh 2FA code; both actions logged | desktop |
| Live switch can't be turned on while its checks fail | desktop |
| Admin pages load (settings history, Setup & Ops health, logs digest) | desktop |
| Member: live grid with the **live connection open** (after the WebSocket fix), honest performance page, account security | desktop + phone |
| Member can't open Bot, Settings or Admin | desktop + phone |
| Chat: post, seed phrase blocked, delete own message (tap on phone) | desktop + phone |
| Moderator reaches moderation but not admin-only sections | desktop + phone |
| Signed-out redirect, legal pages, manifest, security headers, anonymous API refused | desktop + phone |

Test accounts were disabled and their sessions revoked after the run (`E2E_USERS_RETIRED n=6`).

## 2. Live deployment checks

| Check | Result | Evidence |
|---|---|---|
| Server created by CloudFormation (Free-plan fallback) | ✅ | run 41626522847 |
| Install from scratch (idempotent installer, 6 services, migrations, first encrypted backup) | ✅ TICKLOCK_INSTALL_OK, DEPLOY_OK, BACKUP_OK, HEALTH_OK | run 41628599083 |
| Backend deploys with migrations (0004) | ✅ DEPLOY_OK `8fc4e0f`, `0fc81b0` | runs 41631454010, 41633173715 |
| Dashboard published; site + API answer through Worker → CloudFront → server | ✅ | run 41631454037 |
| API port closed to the internet (`100.27.155.1:8080` no answer) | ✅ | health check 41633333853 |
| No SSH (port 22 closed) | ✅ | health check 41633333853 |
| CloudFront alone can't reach the API (404 without the Worker's secret) | ✅ | health check 41633333853; also verified from this build machine |
| Security headers (CSP with frame-ancestors 'none', X-Frame-Options DENY, HSTS) | ✅ | E2E public spec against the live site |
| Anonymous access refused (`/api/auth/me`, `/api/bot` → 401) | ✅ | E2E public spec against the live site |
| Engine running, heartbeat fresh, database OK | ✅ heartbeat 20 ms | `/api/health/details` |
| **Dead-man switch drill**: Engine stopped 20 s → watchdog reported the lost heartbeat → Engine restarted, heartbeat back, watchdog reset | ✅ DRILL_DEADMAN_OK, DRILL_RECOVERED_OK, DRILL_RESET_OK (paper mode; would cancel all orders if live) | Safety drill run 41668195400 |
| **Kill switch drill** through the dashboard with fresh 2FA codes | ✅ | E2E run 41667481824 |
| Clock offset (chrony, AWS Time Sync) | ✅ 0.000001 ms | health check |
| Free memory / disk | ✅ 2.5 GB free / 21% used | health check |

### Latency from the server (us-east-1), first byte

| Endpoint | HTTP | Connect | First byte |
|---|---|---|---|
| gateway.polymarket.us (public markets) | 200 | 2.4 ms | 42 ms |
| api.polymarket.us (signed API; 401 without a key, expected) | 401 | 2.6 ms | 42 ms |
| Coinbase | 200 | 1.9 ms | 49 ms |
| Kraken | 200 | 8.7 ms | 137 ms |
| Bitstamp | 200 | 7.1 ms | 32 ms |
| Gemini | 200 | 2.6 ms | 35 ms |
| Crypto.com | 200 | 7.0 ms | 218 ms |
| Binance.US REST / stream | 200 / reachable | 3.6 ms / 151 ms | 177 ms / 465 ms |
| api.binance.com | 451 (US blocked; TickLock never uses it) | — | — |

### 2026-11-12 — calls graded while trading is paused, spoof gate, paper holds (D29–D31)

Commit 290e988 · CI 43185080240 green (169 backend, 14 frontend, compose smoke) · deploys 43185079966
(backend, migration 0006) and 43185079969 (frontend) · health check 43188238859 HEALTH_OK · research
snapshot 43188238903. Independent review before deploy: 2 correctness findings fixed and tested.

| Check on the live server, 09:05 UTC (23 min after the deploy) | Result |
|---|---|
| Markets settled since the deploy | 28 (5m 16, 15m 8, 1h 4): **0 "no call"**, 28 graded, 26 of them called while trading was paused. Before: 2,843 of 3,764 "no call". |
| Final call right | 28 of 28 — n is far too small to mean anything (95% CI 87.9–100%); live calls, not trades |
| First CALLED while paused, 5m | 8 of 14 right at 27% of the window on average, avg confidence 82.7%, avg price 75.1¢ — early calls stay unprofitable-looking; n small |
| Spoof gate, one heartbeat | 16 open markets: 6 blocked, 1 of them for spoof-like liquidity; the old rule would have blocked 10 |
| Saved settings | version 3 by `system:D31` at 08:42:40 UTC, exit policy `hold`; trades since: 8, all closed at settlement, none sold early |
| Engine | 20.5% CPU, 177 MB, loop lag 2.4 ms, commit 290e988 |

Not verified yet: the spoof gate's block rate over a full day (one heartbeat is one moment); accuracy of
calls made while paused over a meaningful sample (wait for ≥ 300 per window).

## 3. Bugs found by testing (all fixed and re-tested)

See [failures.md](failures.md) for root causes. Found during this verification:
lockout never triggered (counter rolled back); truncated PEM keys not redacted; **every
WebSocket connection crashed** (no live updates); own chat messages didn't show while the live
connection was down; chat actions unreachable on phones; E2E accounts on a domain the email
validator rejects; rollback needed network access to re-fetch old commits.

Found after the merge (health check reading engine state, 2026-11-03): the NO-side probe's
preview body was missing its `request` wrapper (HTTP 400 every 10 min); the probe's classifier
read a zero average price as a fill; the Engine's publish loop crashed when discovery added
markets mid-loop. All fixed with regression tests. ~~NO-side order format: YES terms~~ —
**withdrawn 2026-11-09**: that preview echo can't tell the two readings apart (review finding). The
NO-side format is UNVERIFIED again; a post-only probe now decides it, and live NO orders stay
blocked until it confirms twice.

Offline compose smoke test (CI job `compose-smoke`, first green in run 41676002303): the whole
stack on recorded venue data with no internet — services up, heartbeat after a soak, 16 markets
discovered, stale recorded index data halts trading, zero orders.

Found on 2026-11-09 by the health check's new engine-state section: the Engine's CPU grew with
uptime (spoof filter scanned every market ever seen on each book message) until it hit 100% and
the index feed went "stale" ~3,100 times a day; and the spoof flag never expired, so 20% of
markets were blocked for the rest of their window. Both fixed with regression tests that fail on
the old code; Engine CPU 100% → ~18%, memory 448 → 156 MB, loop lag ~3 ms right after deploy
(health check 42563819632). Paper data from ≈ 2026-11-04 → 2026-11-09 04:27 UTC was taken under
the degraded Engine: those trades count toward no gate, and research no longer uses our own
recording of any market whose feeds were degraded (DECISIONS D26).

Follow-up check 2026-11-09 10:53 UTC (health check 42604403300; Engine up 24 min after the 10:29
redeploy): CPU 20.8% at 44 markets ≈ 0.47%/market (07:53: 40% at 84 ≈ 0.48%) — scales with markets,
not uptime; spoof state ≈ 28 per market; loop lag 6 ms; 6 FEED stale errors in 6 h (≈ 130/h before);
no venue WS ping-timeout drops; no `_publish` failure since 10:05. Index arrival p99 4.9 s in that
hour comes from the two restarts' backfill (past seconds re-recorded), not live lag. Not yet shown:
flat CPU over many hours of uninterrupted uptime (the redeploy reset it) — re-checked 2026-11-10.

Long-uptime check 2026-11-10 00:57 UTC (health check 42732128483; Engine up 14.5 h, no restart since
10:29): CPU 32% at 84 markets ≈ 0.38%/market (10:53: 0.47%) — **not growing with uptime**; spoof state
≈ 22 per market; loop lag 4.2 ms; 2 FEED stale errors in 6 h; no venue WS ping timeouts (only the
venue's hourly "max connection age"); no new `_publish` failure; index arrival p99 148 ms. Pass.

## 4. Not verified yet (and why)

| Item | Why | What unblocks it |
|---|---|---|
| Any strategy past its backtest gate | Needs ≥ 300 holdout trades; the recorder has run for under a day | Time — nightly research checks automatically |
| Live trading | Off by design until a strategy is eligible and you switch it on | Gates + your decision |
| Email delivery, Stripe, AI buttons with a key | Those secrets were skipped at intake | Add the secrets (README to-do list) |

No win rate, P&L or edge is quoted anywhere in this report: there are not yet enough settled
trades to compute one honestly.
