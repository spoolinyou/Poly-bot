# Handoff — 2026-11-03

=== HANDOFF ===

DONE:
- **Server on AWS**: CloudFormation stack `ticklock`, instance `i-02ea801d5089560da`
  (c7i-flex.large — the account is on AWS's Free plan), EIP 100.27.155.1, CloudFront
  `d27lcoms2px15w.cloudfront.net`. Evidence: run 41626522847 (created), 41628599083
  (TICKLOCK_INSTALL_OK, DEPLOY_OK, BACKUP_OK, HEALTH_OK).
- **Live site**: https://ticklock.z2jc2n7trs.workers.dev (Worker → CloudFront → EC2:8080).
  Backend `1a7682b` deployed (run 41667166162), frontend deployed (run 41667166349).
- **Live E2E 20/20** (desktop + Pixel 7): sign-in for every role, kill-switch drill with fresh
  2FA codes, live switch refusal, chat anti-scam, role restrictions, WebSocket connected,
  security headers. Run 41667481824.
- **Lockdown verified from GitHub's runners**: IP:8080 no answer, port 22 closed, CloudFront
  alone → 404. Health checks 41633333853, 41667481987 (all services, heartbeat, clock, backup).
- **Dead-man drill on the live server**: Engine stopped 20 s → watchdog reported → recovered
  (run 41668195400).
- **Tests**: backend 93 unit + 17 API/WebSocket (TimescaleDB + Redis in CI), frontend 6 vitest,
  7 deploy-script tests; CI green on PR #2 (runs 41667491529, 41668511663 and later).
- **Docs**: README (beginner), docs/ARCHITECTURE.md, TEST-MATRIX.md, TEST-REPORT.md,
  DECISIONS D1–D23, docs/failures.md (16 entries, root causes).

IN PROGRESS:
- **Merging PR #2 into main** (merge commit) — approved at intake. Waiting for CI on the head
  commit, then merge. Check https://github.com/spoolinyou/Poly-bot/pull/2: if still open and
  CI is green, merge it.
- **NO-side order-format probe** (`backend/ticklock/engine/runner.py: Engine._probe_convention`,
  calls `LiveBroker.probe_no_side_convention` — preview only). Wired in and deployed with this
  handoff's commit (request file `ops/requests/deploy-backend.json`). Its first result
  (`yes_terms` / `no_terms`) appears in Admin → Logs ("NO-side order format …") and on the Bot
  page. Not yet observed on the live system.

NEXT STEP:
- Confirm PR #2 is merged and the probe logged a conclusive result (Admin → Logs, or the E2E
  admin account), then build `VENUE_MODE=fixtures` (`backend/ticklock/venue/client.py` +
  Engine discovery) so `docker compose up` runs offline on `backend/tests/fixtures/venue/`,
  and add that compose smoke test to `.github/workflows/ci.yml`.

DECISIONS (not visible in code):
- Live trading stays off until the owner asks; `auto_promote` stays false.
- E2E and the safety drill run on demand only (no schedule) so the owner doesn't get surprise
  CRITICAL notifications; run them after big changes.
- The AWS plan is the owner's call: stay on the Free plan (c7i-flex.large, ~$62/month of
  credit) or upgrade and run "1 · Set up server" with `aws_plan: paid` (t3.medium, ~$30).
- After PR #2 merges, follow-up work restarts `claude/new-session-j7j0a7` from main (session
  rule for merged PRs) and goes through a new PR.

BLOCKED ON:
- **Owner account**: nobody can sign in as owner until the owner opens the one-time link in
  the latest "2 · Deploy backend" run summary (valid 7 days; any later deploy re-shows it while
  no owner exists).
- **Strategies past their gates**: need ≥ 300 holdout trades; the recorder has run < 1 day.
  Nightly research (07:00 UTC) re-checks by itself. No win rate/edge can be claimed yet.
- Optional secrets skipped at intake: ANTHROPIC_API_KEY (AI buttons fall back to Copy prompt),
  SMTP_* (no emails; admins create reset links), STRIPE_* (paid plans off),
  TICKLOCK_GH_TOKEN (dashboard can't press buttons). Cloudflare secrets are saved as
  `CLOUDFARE_*` (typo) — workflows read both names.

DO NOT:
- Don't call `workflow_dispatch` through the GitHub MCP (403); change a file in
  `ops/requests/` on the `claude/*` branch instead (D2). Only owner pushes press buttons (D18).
- Don't install actionlint/gitleaks locally (the auto-mode classifier blocks it); CI builds them.
- Don't use `.invalid` emails for test accounts (EmailStr rejects them) — use
  `@e2e.ticklock.example.com`.
- Don't sign test accounts in per test (rate limits: 10/15 min per email, 20/5 min per IP) —
  use the Playwright `setup` project's saved sessions.
- Don't put `umask 077` around whole SSM scripts (it made the checkout unreadable) and don't
  assume AWS-RunShellScript is bash (it's dash) — use `infra/scripts/ssm_run.sh`.
- Don't run the backend API tests against a database another process is using: the API test
  session drops and recreates the `public` schema.
- Don't `pkill -f` with a pattern that appears in your own command line (it kills your shell).
- Don't delete a stack in DELETE_FAILED/UPDATE_ROLLBACK_FAILED or its volumes automatically —
  it may hold data (the deploy script refuses on purpose).

FILES TOUCHED (this session, main areas):
- `.github/workflows/` — 0–5 buttons, update-everything, rollback, backup-now, ask-claude,
  fix-with-claude, e2e, safety-drill, ci; `.github/dependabot.yml`
- `infra/` — aws/ticklock.yaml, scripts/cfn_deploy.sh, scripts/ssm_run.sh, bin/deploy.sh,
  tests/cfn_deploy_test.sh + fake-aws, ci/requirements-lint.*
- `backend/ticklock/` — api/routes/{bot,strategies,settings_routes,performance,markets,chat,
  admin,logs,ai,plans,notifications}.py, api/{guards,state,ws}.py, routes/auth.py,
  chat_safety.py, data/bip39_english.txt, eventsink.py, engine/{runner,live}.py, redact.py,
  research/nightly.py, tools/e2e_users.py, db/models.py, migrations/versions/0004_*.py, Dockerfile
- `backend/tests/` — test_hard_rules.py, test_chat_safety.py, test_redaction.py,
  api/{conftest,test_api,test_ws}.py
- `frontend/` — src/pages/* (all), src/components/{Chart,ui,Layout}.tsx, src/lib/types.ts,
  src/index.css, tests/*, e2e/*, playwright.config.ts
- Docs — README.md, CLAUDE.md, DECISIONS.md, TODO.md, docs/{ARCHITECTURE,TEST-MATRIX,
  TEST-REPORT,failures,handoff}.md; `ops/README.md`, `ops/requests/*`, `.gitignore`,
  `.gitleaks.toml`, `.gitleaksignore`, `config/deploy.env`
