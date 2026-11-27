# Handoff — 2026-11-12 (session 2, continued)

SESSION 3 CLOSE (2026-11-25)
- D36 (reversed calls are losses, migration 0007), D37 (live view rolls into the next window) and
  the edge research review fixes are merged (PR #18) and deployed by the owner from main 6cc7c7b on
  2026-11-15 (runs 43700592739, 43700675894). Health checks HEALTH_OK daily since.
- Verified: D37 works — five-minute markets quoted at 5% of the window rose from 18% to 52% over the
  whole period (edge research run 45471479199). NOT verified: that migration 0007 regraded old rows
  (press Research snapshot, "flips" table: final wrong when flipped should now be the large number).
- Watch: index-feed stale halts are 150–600/day since 2026-11-19 (were a handful). On 2026-11-20 the
  server's direct probe saw the venue publish the index 350–860 ms late, so most are venue-side; the
  halts are the safety rule working. They also cut research coverage (10,908 of 24,920 markets
  trusted). Engine CPU 30–48% (was ~20% before D37's extra pre-listed markets); not growing.
- Research (15.3 days): no edge, no rule passed (docs/edge-research-results.md).

SESSION 3 START (2026-11-12, ~21:00 UTC):
- Work continues on `claude/ticklock-project-setup-58oowt`, fast-forwarded from
  `claude/new-session-j7j0a7` (PR #15, still open — merging is the owner's). No code changed.
- That first push was made with `[skip ci]` so it did not re-press the deploy buttons with the
  same code (the request files differ from main). Later pushes diff from here as usual.
- Read: research snapshot run 43297466994 (20:09 UTC) and scheduled health check 43294890518
  (19:54 UTC, HEALTH_OK). No health check has run since deploys 43298836947 and 43301229188.
- Proposed next: a read-only snapshot query for how often the market price itself is right
  (by price band, time in window, coin) before building the market-price model (D32).

=== HANDOFF ===

DONE (2026-11-12):
- Owner's question: early reads are right but markets show "no call". Cause: a risk filter was on
  ~99% of those windows and NO-TRADE: RISK erased the call (2,843 of 3,764 markets). Fixed: the call
  is recorded, shown and graded while trading is paused (D29); spoof gate blocks on rested size, not
  flicker (D30); paper holds to settlement, migration 0006 → settings v3 (D31); what the live reads
  say about confidence bar and call time (D32: 75% bar is calibrated; no bar or time has positive EV).
- New button `Research snapshot (read-only)` (`ops/requests/research-report.json`, SQL in
  `infra/research/`). Read results with `mcp__github__get_job_logs` (tail 75–125 lines).
- Deployed 290e988 and verified 09:05 UTC (TEST-REPORT, 2026-11-12 block): 28 markets since deploy,
  0 "no call"; heartbeat gate counters live; settings v3 `hold`.

NEXT STEP:
- After ≥ 24 h: press the research snapshot and the health check; read accuracy of calls made while
  paused vs tradeable, the spoof-gate counters (`blocked_spoof` vs `flicker3_markets`), and paper
  trades held to settlement. Then TODO §13: a model that starts from the market price (D32).
- Review leftovers in TODO: paper fills use the raw book; `_enter`'s post-jitter re-check is a no-op.

EARLIER — 2026-11-09:
DONE (2026-11-09):
- 6-day check found the Engine at **100% CPU**, index feed "stale" ~3,100×/day, venue WS dropping
  every minute. Measured from the server: the venue publishes each 1 s candle ~0.1–0.6 s into its
  second and never revises it, so the lateness was ours.
- Root cause: `SpoofFilter` scanned every market ever seen on each book message (12.8 µs → 2,319 µs
  per message after 6 days). Fixed: per-market state, pruned with the market (`_forget_market`).
  Heartbeat now carries `loop_lag_ms`, `loop_lag_max_ms`, `spoof_state`.
- Spoof flag never expired (20% of markets blocked for the rest of their window). Now 60 s
  (`hard_rules.SPOOF_RECENT_MS`). Research ignores our recording of a market whose feeds were
  degraded during its window (D26). Paper trades from 11-04 → 11-09 04:27 UTC count toward no gate.
- `5 · Health check` gained index-feed diagnostics, a direct venue-timing probe, engine resources,
  engine status from Redis, signal-state and paper-trade counts per day (all read-only).
- Tests: 110 unit + 17 API pass; CI green (runs 42561464454, 42562971824). Deploys 42561827149,
  42563286221; post-deploy health check 42563819632: CPU 17.7%, 156 MB, lag 2.9 ms, spoof_state 816.
- Failures ledger +2, DECISIONS D26, market mechanics (index timing), TEST-MATRIX, TEST-REPORT.

REVIEW FIXES (2026-11-09, later):
- Independent review found the stored NO-side "yes_terms" rested on an echo that fits both
  readings. Withdrawn; the probe now uses post-only previews with resting + crossing controls.
  Live result: previews accept even a crossing post-only order, so previews can't settle it —
  NO-side format is UNVERIFIED, live NO entries stay blocked, probe retries daily. Settling it
  needs another method (e.g. a 1-contract live post-only order): the owner's decision.
- Health check output bounded (marker repeated last); research needs an `engine:loop` sample in
  every minute; fixtures mode refused in prod; spoof-window hard-rule test; smoke-test fixes.
- One `_publish` "dictionary changed size" at 10:05 UTC on the build with the 11-03 fix; cause not
  proven. Failure events now carry `data.where` (last 4 frames) — read it on the next one.
- Deploys 42599708823, 42601103669; CI 42599193698, 42600658919 green; 137 backend tests.

IN PROGRESS:
- PR `claude/new-session-j7j0a7` → main opened at the owner's request (2026-11-09); review and
  merge are the owner's. A scheduled check fires 10:51 UTC ("Re-check Engine CPU fix after 6 h").

NEXT STEP:
- CPU fix proven over 14.5 h of uptime (2026-11-10 00:57 check, TEST-REPORT §3): 0.38%/market,
  lag 4 ms, 2 FEED errors in 6 h. If a `_publish` failure recurs, use its `data.where`.
- The owner account exists (health check 2026-11-10: 1 real owner) — the setup link is retired.
- Owner: create the account from the newest "2 · Deploy backend" run summary (link valid until
  2026-11-10 11:36 UTC; a deploy after that issues a new one while no owner exists).

EARLIER (2026-11-03):
- **PR #2 merged** into main (14c99b1). Work continues on `claude/new-session-j7j0a7`, restarted
  from main (no PR open for it yet).
- **`5 · Health check` reads engine state** (read-only psql over SSM): NO-side probe result and
  its last events with the venue's error text, 24 h ERROR/CRITICAL counts and the latest 12.
  This is how a session verifies the live Engine without a dashboard login (D25).
- ~~NO-side order format = YES terms~~ (withdrawn 2026-11-09: the echo fits both readings — see failures.md) — live preview at 16:44 UTC:
  BUY_SHORT @ 0.57 echoed `ORDER_SIDE_SELL @ 0.57` on the YES book. Health check 41677893328.
  Getting there fixed two bugs: preview body needs `{"request": …}` (HTTP 400 before), and the
  classifier read a zero `avgPx` as a fill (now decides on the SELL-at-X echo).
- **Engine `_publish` crash** ("dictionary changed size", 8× in 24 h) fixed with a snapshot loop
  and a regression test that reproduces the exact error.
- **`VENUE_MODE=fixtures`** (`backend/ticklock/venue/fixtures.py`, `make_client`): recorded public
  responses, signed host refused, keys ignored (hard-rule test), spot feeds off (D24).
- **Compose smoke test** `infra/tests/compose_smoke.sh` + `infra/docker-compose.fixtures.yml`,
  CI job `compose-smoke` (green, run 41676002303): internal-only network, services up,
  heartbeat after a 35 s soak, 16 markets discovered, stale-feed halt, zero orders, no internet.
- Tests: backend 105 unit (was 93) + 17 API, all passing locally and in CI; failures ledger
  +3 entries; DECISIONS D24–D25; market mechanics updated.
- Deploys: backend 41676963142 (probe body + publish fix), 41680011131 (classifier fix).
- CI pulls retry on registry rate limits (ECR Public 'toomanyrequests' failed run 41678693695).

EARLIER STATUS (2026-11-03):
- Nothing mid-flight then. Last deploy: backend run 41680011131 (probe classifier fix), verified by
  health check 41680342186 — HEALTH_OK, `no_side_convention = yes_terms`, no `_publish` crash
  since 16:10 UTC. CI green on run 41679316085.

EARLIER NEXT STEP (done 2026-11-09):
- Run `5 · Health check` (edit `ops/requests/health-check.json`) a few hours after the last
  deploy and confirm there are no new "Engine task _publish failed" events since 16:43 UTC.
- Then open a PR from `claude/new-session-j7j0a7` to main (owner asked for merges via PR).
- After that: TODO.md §12 "Final report", and anything in TODO §13 still open (owner account,
  strategy gates — both wait on the owner/time).

DECISIONS (not visible in code):
- Live trading stays off until the owner asks; `auto_promote` stays false.
- E2E and the safety drill run on demand only (no schedule).
- AWS plan is the owner's call (Free plan c7i-flex.large vs paid t3.medium).
- Fixtures mode does not time-shift recordings to "now" (would fabricate live-looking prices).

BLOCKED ON:
- **Owner account**: owner must open the one-time link in the latest "2 · Deploy backend" run
  summary (valid 7 days; a later deploy re-shows it while no owner exists).
- **Strategies past their gates**: need ≥ 300 holdout trades; no win rate/edge can be claimed.
- Optional secrets skipped at intake: ANTHROPIC_API_KEY, SMTP_*, STRIPE_*, TICKLOCK_GH_TOKEN.
  Cloudflare secrets are saved as `CLOUDFARE_*` (typo) — workflows read both names.

DO NOT:
- Don't call `workflow_dispatch` through the GitHub MCP (403); change a file in `ops/requests/`
  on the `claude/*` branch (D2). Only owner pushes press buttons (D18).
- Don't install actionlint/gitleaks locally; CI builds them.
- Don't use `.invalid` emails for test accounts — use `@e2e.ticklock.example.com`.
- Don't sign test accounts in per test (rate limits) — use the Playwright `setup` project.
- Don't put `umask 077` around whole SSM scripts; AWS-RunShellScript is dash — use `ssm_run.sh`.
- Don't run the backend API tests against a database another process uses (drops `public`).
- Don't `pkill -f` with a pattern from your own command line.
- Don't delete a stack in DELETE_FAILED/UPDATE_ROLLBACK_FAILED automatically.
- Don't do multi-line source edits with `str.replace` scripts where the search text may be empty
  — it corrupted brokers.py once this session (restored from git); use the Edit tool.
- Don't judge Engine performance from a local run without venue keys: it uses the 2 s REST book
  poll, while the server streams books over the WebSocket (the CPU bug only showed there).
- Local Docker: start `dockerd` yourself; build with
  `--secret id=extra_ca,src=/root/.ccr/ca-bundle.crt`; Docker Hub may answer 429 — retry.

FILES TOUCHED (this session):
- `.github/workflows/{5-health-check,ci}.yml`, `ops/requests/{health-check,deploy-backend}.json`
- `backend/ticklock/venue/{fixtures,client}.py`, `settings.py`, `engine/runner.py`,
  `execution/{brokers,deadman}.py`, `api/routes/bot.py`, `research/backfill.py`
- `backend/tests/{test_venue_fixtures,test_engine_publish,test_hard_rules}.py`
- `infra/docker-compose.fixtures.yml`, `infra/tests/compose_smoke.sh`
- `DECISIONS.md`, `TODO.md`, `docs/{market-mechanics,failures,TEST-MATRIX,TEST-REPORT,handoff}.md`
