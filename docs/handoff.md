# Handoff — 2026-11-03 (session 2)

=== HANDOFF ===

DONE (this session):
- **PR #2 merged** into main (14c99b1). Work continues on `claude/new-session-j7j0a7`, restarted
  from main (no PR open for it yet).
- **`5 · Health check` reads engine state** (read-only psql over SSM): NO-side probe result and
  its last events with the venue's error text, 24 h ERROR/CRITICAL counts and the latest 12.
  This is how a session verifies the live Engine without a dashboard login (D25).
- **NO-side order format = YES terms**, confirmed by a live preview (never placed) at 16:44 UTC:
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

IN PROGRESS:
- Nothing mid-flight. Last deploy: backend run 41680011131 (probe classifier fix), verified by
  health check 41680342186 — HEALTH_OK, `no_side_convention = yes_terms`, no `_publish` crash
  since 16:10 UTC. CI green on run 41679316085.

NEXT STEP:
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
- Local Docker: start `dockerd` yourself; build with
  `--secret id=extra_ca,src=/root/.ccr/ca-bundle.crt`; Docker Hub may answer 429 — retry.

FILES TOUCHED (this session):
- `.github/workflows/{5-health-check,ci}.yml`, `ops/requests/{health-check,deploy-backend}.json`
- `backend/ticklock/venue/{fixtures,client}.py`, `settings.py`, `engine/runner.py`,
  `execution/{brokers,deadman}.py`, `api/routes/bot.py`, `research/backfill.py`
- `backend/tests/{test_venue_fixtures,test_engine_publish,test_hard_rules}.py`
- `infra/docker-compose.fixtures.yml`, `infra/tests/compose_smoke.sh`
- `DECISIONS.md`, `TODO.md`, `docs/{market-mechanics,failures,TEST-MATRIX,TEST-REPORT,handoff}.md`
