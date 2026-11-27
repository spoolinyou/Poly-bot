# CLAUDE.md — rules for every session on PolyCracker

PolyCracker (formerly TickLock) is Captain Polly's edge-research system, trading bot (CrackerBot,
formerly the TickLock Engine) and members dashboard for Polymarket US crypto Up/Down markets.
Captain Polly (the owner) is a solo developer and trader in Indiana, USA, who wants hands-off
automation that is honest about results. Names people see are PolyCracker / CrackerBot / Captain
Polly (settings APP_NAME, ENGINE_NAME, OWNER_NAME); internal identifiers keep `ticklock` (Python
package, TICKLOCK_* variables, database, server paths, SSM `/ticklock/`, Redis keys, Worker name)
— renaming those would break the running server (DECISIONS D49).

## Working rules

1. Never stop to ask once a build is underway. When something is unclear, pick the
   safest sensible default, record it in `DECISIONS.md` with the reason, and keep going.
2. Assume nothing. Verify every fact about Polymarket, its APIs, fees and resolution
   rules from official docs (docs.polymarket.us) or live API responses. If it can't be
   verified, mark it UNVERIFIED, make it a setting, and design so a wrong guess can't
   lose money. Record findings in `docs/market-mechanics.md` with links and dates.
3. Work from `TODO.md`. Commit and push after each milestone; run tests as you go and
   fix failures before moving on.
4. For design choices, pick the recommended option, note alternatives in `DECISIONS.md`.
5. Build from scratch in this repo. Never invent or hardcode credentials.
6. If an external service can't be reached, build against its documented API with
   recorded fixtures and mocks, add a post-deploy check, and keep going.
7. **Never place a real order during a build.** Live trading ships switched off.
8. Never quote a win rate, P&L or edge without sample size, a 95% confidence interval,
   fees and slippage included, and whether it's backtest, paper or live.
9. Keep this file current with the working rules and the hard safety rules below.
10. Use the installed skills: prove-it before claiming a result, live-preflight before
    anything goes live, failure-ledger (`docs/failures.md`) when something breaks,
    clean-review on changes, handoff at the end.
11. A change is done only when its tests pass and it is deployed and verified. Anything
    broken is diagnosed, fixed and re-tested — never shipped as a known issue.

### How Claude sessions press the buttons

The Claude GitHub App can't call `workflow_dispatch` (no Actions *write* permission).
Each button workflow therefore also runs when its request file in `ops/requests/`
changes on a `claude/*` branch. See `ops/README.md`. A request-file push presses a button
only when the repository owner is the actor (DECISIONS D18), so bots such as Fix with
Claude can never deploy. Verify a deploy with the run's result *and* `5 · Health check`;
browser checks run through the `E2E tests` button with throwaway test accounts only.

## Hard safety rules (live in code; the dashboard can't change them)

Changing any of these takes a code change, passing tests and a redeploy. Every rule
has a unit test proving it blocks (`backend/tests/test_hard_rules.py`).

### Keys and funds
- Private keys and API secrets never go in the repo, logs, frontend, chat or any AI
  prompt. Load them only from the server's protected environment (SSM Parameter Store
  → root-only env file) or GitHub secrets.
- Use a dedicated trading account holding only the trading bankroll.
- The bot can place and cancel orders only. It can't withdraw, transfer, or change
  account settings (the venue client exposes no such calls).
- On-chain approvals, if any: only to allowlisted contracts pinned in code; capped,
  never unlimited; alert on change. (Polymarket US is a cash/KYC venue: none today.)
- Never sign anything except orders for the venue's allowlisted API host.

### Trading
- Limit orders only, each with a max price; no market orders; max slippage per order.
- Trade only markets discovered from the official API that match the expected series
  and a recognized resolution rule. Unknown or changed rule text → NO-TRADE + alert.
- A risk filter (wide spread, thin or spoof-like book, chop, volatility spike, macro event)
  blocks every entry, LOCKED calls included. It never silences the call: the call is still
  recorded, shown and graded (DECISIONS D29).
- Halt on: a required feed stale more than 500 ms past its expected cadence, clock
  drift over 100 ms, a crossed or abnormal book, an API error spike, a position
  mismatch with the venue, or an unexpected fill.
- Max orders per minute and per market, well under venue limits (25 req/s).
- Dead-man switch: if the heartbeat is lost, cancel all open orders.
- Kill switch: one button (admin + 2FA) plus automatic triggers; restart is manual only.

### Other bots and manipulation
- Ignore spoof-like liquidity (size that appears and vanishes fast): only size that has
  rested 1.5 s at a price not flagged in the last 60 s is ever counted, and if what is left
  is below the minimum depth, don't trade (DECISIONS D30).
- Don't chase sudden moves in thin books; take at most 20% of visible depth.
- Cancel resting orders on fast moves.
- Add small random jitter to entry timing.
- Don't treat volume as a clean signal.

### Software supply chain
- Official SDKs only, from the venue's verified GitHub org; pin every dependency
  with hashes. Never run third-party "Polymarket bot" code.
- Dependency updates arrive as PRs, never auto-merged. Secret scanning (gitleaks) in CI.

### Change control and server
- Strategy and config changes go backtest → paper → live; nothing reaches live
  without passing its gates.
- AI buttons never deploy and never touch the live bot.
- Server: no inbound SSH (SSM only), only the API port open to the edge, automatic
  security updates, non-root service users, encrypted disks, daily encrypted backups.

## Repo map

- `backend/` — Python 3.12 package `ticklock` (FastAPI API, engine, research)
- `frontend/` — Vite + React + TS + Tailwind dashboard and the Cloudflare Worker
- `infra/` — CloudFormation, install.sh, Docker Compose, server scripts
- `research/` — research jobs and notebooks
- `docs/` — architecture, market mechanics, test matrix/report, failures ledger
- `.github/workflows/` — CI and the one-click buttons
