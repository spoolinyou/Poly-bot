# TODO.md — TickLock build checklist

Legend: [x] done and verified · [ ] open. Each milestone ends with tests + commit + push.

## 0. Intake
- [x] Tools, repo, domain (skipped), Cloudflare ✅, AWS ✅, Polymarket US ✅,
      Anthropic (skipped), SMTP (skipped), Stripe (skipped), owner email, name

## 1. Repo skeleton
- [x] CLAUDE.md, DECISIONS.md, docs/failures.md, config/deploy.env
- [x] Monorepo layout, pinned + hashed dependencies, CI (ruff, mypy, pytest, vitest,
      frontend build, actionlint, gitleaks, compose smoke, install.sh twice)

## 2. Market mechanics
- [x] docs/market-mechanics.md from docs + live API (rules, fees, tick, min order,
      order types, rate limits, WS channels, price-to-beat, discovery, settlement,
      cancel-all, incentives)
- [x] Rule parser: rules text → RuleSpec; unknown text → NO-TRADE + alert
- [x] Fee model from per-market `feeCoefficient`

## 3. Venue client
- [x] Ed25519 signing; public gateway + authenticated REST; markets/private WS
- [x] Dry-run client; fixtures recorded from real responses
- [x] Only place/cancel/read — no withdraw/transfer calls exist

## 4. Data recorder
- [x] Market discovery loop (Up/Down, all coins, 5m/15m/1h/1d)
- [x] Books, trades, price to beat, outcomes; BRTI-family index 1 Hz
- [x] Spot feeds (Coinbase, Kraken, Bitstamp, Gemini, Binance.US)
- [x] ms timestamps (exchange + local), NTP drift, per-feed latency/gap logs
- [x] Settlement convention self-check vs stamped priceToBeat

## 5. Research engine
- [x] Fair value (averaging-window aware, fat tails) + calibration
- [x] Backtester (no lookahead; latency, queue, partial fills, fees, slippage)
- [x] Candidate strategies; purged walk-forward + holdout; Wilson CI; Brier;
      reliability chart; FDR / deflated Sharpe; gates to paper and live
- [x] Nightly job + Parquet export

## 6. Signal engine
- [x] All 11 call states with logged transitions and inputs; hit rates per state

## 7. Risk engine
- [x] Trade gate, presets, Kelly, depth cap, correlation buckets, caps, breakers
- [x] One test per hard safety rule

## 8. Execution
- [x] Paper broker (simulated fills vs live book) on the same path as live
- [x] Live broker behind Live switch (admin + 2FA); dead-man; kill switch; jitter

## 9. Backend API
- [x] Auth (Argon2, sessions, CSRF, TOTP, passkeys, invites, lockout, rate limits)
- [x] Roles, markets/signals/strategies/performance/settings (versioned) APIs
- [x] WebSocket hub; chat + moderation + anti-scam; structured logs + redaction
- [x] AI endpoints (spend cap; copy-prompt fallback); Stripe (off) + test double

## 10. Frontend
- [x] Live grid, market detail (charts, ladder, depth, trades, timeline), bot,
      strategies, settings, performance, chat, admin, Setup & Ops, plans, legal
- [x] PWA, dark mode, phone layout; Worker proxy for /api and /ws

## 11. Deploy
- [x] CloudFormation stack, install.sh (idempotent), compose, backups, health
- [x] Buttons 1–5, Update everything, Roll back, Backup now, Ask Claude, Fix with Claude
- [x] Live at the temporary Cloudflare URL; latency + feed reachability measured

## 12. Verification + docs
- [x] README (beginner), docs/ARCHITECTURE.md, TEST-MATRIX.md, TEST-REPORT.md
- [x] Playwright E2E on the live URL (desktop + phone), API/WS tests, workflow runs
- [x] Safety rules proven on the live system (paper only)
- [ ] Final report

## 13. Open (honest status)
- [x] Live E2E run green on the deployed fixes (WebSocket, chat) (run 41667481824, 20/20)
- [ ] NO-side order convention — the 2026-11-03 "YES terms" was not conclusive (withdrawn 2026-11-09); post-only probe deployed, waiting for two matching answers
- [ ] Any strategy passing its backtest gate (needs ≥ 300 holdout trades; data is still accumulating)
- [x] Model that starts from the market price (D34): built as the edge research job — see §14 and `docs/edge-research-results.md` for what it found
- [ ] Watch 1h markets at 50–75% of the window (only cell with EV ≥ 0; n≈100, CI spans zero) once ≥ 300 more are graded
- [ ] 5m markets are first seen 8% into the window (median): find out whether the venue lists them before the open, then shorten discovery if it does (D32)
- [ ] Paper fills use the raw book (size is capped by the rested book); `_enter`'s post-jitter re-check sees the same signal — re-evaluate after the sleep (review 2026-11-12)
- [ ] Called favourite (D33): after ≥ 300 paper trades, compare with break-even; until then no claim
- [ ] Read the spoof-gate counters after a day of data (`flicker3_markets` vs `blocked_spoof` in the health check) and confirm D30 on live books
- [ ] Owner account created (needs you: the one-time link in the '2 · Deploy backend' run summary)
- [x] Merge to main so the buttons appear under Actions → Run workflow (PR #2)
- [x] Compose smoke test on recorded fixtures (`VENUE_MODE=fixtures`, CI job `compose-smoke`)
- [ ] Engine CPU fix holds over hours (deploys 42561827149, 42563286221; follow-up check scheduled 2026-11-09 10:51 UTC)
- [ ] PR from `claude/new-session-j7j0a7` to main (waiting for the owner's go-ahead)

## 14. Edge research (D34, D35) — `docs/edge-research.md`
- [x] Phase 0 reading with sources (`docs/edge-research-notes.md`); fee schedule change of 2026-11-11 recorded
- [x] Dataset: one row per market per checkpoint (5/10/25/50%), 96 features, look-ahead test, real-data self-check
- [x] Baselines, one-feature screening beyond the price, models chosen on a middle slice, 600 rules judged once
- [x] Button `Edge research (read-only)`; nightly re-run in the research container
- [ ] Re-read the report once ≥ 14 days are recorded (1h windows need ~1,000 markets; today's results are thin there)
- [ ] Recorder: keep spot bid/ask sizes and 5 levels (needed for spot order-flow imbalance, book imbalance, microprice)
- [ ] Recorder: Kraken Futures ticker once per second (funding, open interest, mark) if the 1-minute perpetual features show anything
- [ ] Hour-of-day / day-of-week / US-session effects: UNPROVEN until ≥ 28–56 days are recorded
- [ ] Find which taker fee tier the account is on from the signed API (UNVERIFIED; research assumes 0.095)

## 15. Reversed calls are losses (D36)
- [x] Grading rule, ledger final read, history rebuild, migration 0007 (reversible), dashboard wording, tests
- [ ] Deployed and verified on the live server (backend + frontend), ledger counts before/after recorded

## 16. Live view rolls into the next window (D37)
- [x] Engine pre-lists the next windows, checks them at the open, never trades before the venue says open
- [x] Grid: one card per coin and window length with the last window's result; signal feed keeps 40 entries
- [ ] Deployed and verified on the live server (cards roll over at a boundary; 5% checkpoint coverage rises)

## 17. Calls from several algorithms (D38)
- [x] Seven algos over indicator groups + stacker, fitted and judged by the edge research job (report section "algos")
- [x] Engine votes live every 5 s from its own in-memory copy of the recorder rows; parity test with research
- [x] Live cards show the vote; Calls page grades it; paper strategy `algo_ensemble` (research stage)
- [x] Deployed and verified (commit 68d0b27; heartbeat `ensemble: ok`, 80 ms; model from run 45701236487)
- [ ] Re-read the "algos" section after each run; the ensemble moves toward live only through the gates

## 18. Cheaper entries after a call (D39)
- [x] Research mode `dips`: lowest later price of the called side, right-given-dip, resting-limit EV; tests incl. Postgres
- [x] Run on the server and write the findings into `docs/edge-research-results.md` (run 45685994482)
- [ ] 1-hour resting-buy pattern (UNPROVEN, < 300 fills): re-run in 2–3 weeks; paper strategy only if it holds

## 19. Ten algos, weights, flip watch (D41)
- [x] Higher timeframes, crowd drift, futures algos; pull shares; flip watch; flip check in research
- [x] Deployed, model refitted (run 45901622693: 10 algos, none beats the price), heartbeat ensemble ok; [ ] flip check run

## 20. Today's tally (D42)
- [x] API, Live and Calls pages, feed marks, tests
- [x] Deployed (ff8e9ab, HEALTH_OK)

## Research follow-ups (sweep 2026-11-13, docs/research/)
- [ ] Re-run `ticklock.research.sweep` weekly; target ≥300 holdout trades per strategy.
- [ ] Run the sweep on recorded tick + book data once ≥2 weeks exist (higher fidelity than backfill).
- [ ] Watch locked_only paper results against its ~97% break-even win rate.

## 21. Mobile, charts, board graphs, merge (D47)
- [x] Merged the other session's branch; fixed card heights; chart chips; stacked tables; board graphs
- [x] Deployed (ff8e9ab: HEALTH_OK, Engine ensemble ok, migration 0008 applied); [ ] owner checks the site on a phone
- [ ] Ask the owner to stop deploying from `claude/wizardly-lamport-fls0fj` (it would replace the site again)

## 22. Owner's site settings (D48)
- [x] Keys status + Apply, plans and prices with Stripe sync, site switches; tests
- [x] Deployed (c6b3230, HEALTH_OK); [ ] owner opens Owner and checks keys/plans
- [ ] Engine loop lag max after each restart keeps rising: 199, 269, 386, 559, 717 ms (limit 500): find the spike (start-up seeding? first vote round?)
- [ ] Owner: merge this branch into main by PR when ready (removes the stale-main deploy trap)

## 23. New names (D49)
- [x] PolyCracker / CrackerBot / Captain Polly everywhere people see them; reserved names; tests
- [x] Deployed (4a5beca): HEALTH_OK; E2E 20/20 on desktop and phone (home-screen name PolyCracker, Bot page heading CrackerBot, Performance page loads)
- [ ] Optional: a polycracker custom domain (owner registers it; button 4 · Connect domain)

## 24. Logos and colours (D50)
- [x] Logos in header, sign-in, Bot, Owner, chat; app icons; palette from the logos (dark + light)
- [x] Deployed (frontend); health check OK; E2E passed (desktop + phone)

## 25. API stalls (D51) and the algos panel (D52)
- [x] API watch; Performance signal accuracy in SQL + cache + background warm; Calls counting off the loop
- [x] Deployed (0a68cea): E2E 20/20; no slow request or stall recorded after the deploy
- [x] Compact algos panel with a weight strip; logo with candles (deployed, E2E passed)
- [x] Engine loop-lag max after restarts (199 → 717 → 1,208 ms): found (GIL shared with the start-up seed) and fixed, D55

## 26. Thirteen algos (D53)
- [x] Scalping algos, "x/y agree", Today per coin and timeframe; deployed (1e3d028)
- [x] Refit (run 45985048078, 13 algos): ensemble 70.1% vs price 69.7%, gain −0.1 (CI ±48): none beats the price
- [x] Heartbeat `ensemble: ok` (80.8 ms) on the 13-algo model after the D54 backend deploy

## 27. Board graphs and phone jitter (D54)
- [x] Graphs were drawn but clipped under the tile body: tiles are flex columns; values in the legend; algos history in the series
- [x] Page was 554 px wide on a 360 px phone (feeds table): cards min-width 0; fixed-width slots (`Fit`) for every changing text
- [x] Frontend deployed; E2E 22 passed (page width + card size checks on phone and desktop)
- [x] Backend deployed (algos history); E2E 24/24 incl. board graphs on desktop and phone; HEALTH_OK

## 28. Engine loop stalls (D55)
- [x] Stall watch (stacks, CPU per thread, host CPU) in events + health check; 24 h timeline of slow loop samples
- [x] Seed in a child process, rows a minute at a time: local loop lag max 206–226 → 8–20 ms
- [x] Restarts 12:07 / 12:15: loop_lag_max 95.6 / 295 ms (was 1,391); Gemini parsing and recorder inserts fixed
- [x] Recorder fix deployed: restart 12:32 → loop_lag_max 25.2 ms, 0 stalls, recorder errors 0 (was 1,391 ms at 11:39)

## 29. Today's tally after restarts (D56)
- [x] Engine restores a late-joined window's first call from the signal log; start-up repair of 2 days of records
- [x] Deployed: BTC 15 min 12:00 now first CALLED DOWN (10%) → counted wrong; 163 records repaired
- [ ] Check `called_edge` paper result (+4.22 ± 0.89 ¢/contract/trade, n = 1,223, 866 closed before settlement): verify paper exit fills before trusting it

## 30. Algos bar and combiner (D57)
- [x] Every algo has a segment (E2E: 13 per live bar, desktop + phone)
- [x] Non-negative combiner; refit 46006596459: ensemble 70.0% vs price 69.7% (no gain); Engine ensemble ok, all weights ≥ 0

## 31. Redesign (D58)
- [x] Design system, header and phone menu, Live cards, charts, page heads, sign-in; tests and build pass
- [x] Deployed (repo public, Actions free); E2E 28/28; screenshot tour reviewed on real data (desktop + phone)
  BLOCKED 2026-11-27 18:49 UTC: GitHub refused to start Actions jobs (account payment failed / spending limit). Owner: GitHub → Settings → Billing and plans. Then re-press deploy (ops/requests/deploy-frontend.json).

## 32. Actions minutes (D59)
- [x] CI split (backend / frontend); estimated −8 to −9 billable minutes per dashboard-only push
- [x] Owner made the repository public (D61): Actions minutes free; jobs run again

- [ ] Owner: GitHub → Settings → Billing and plans (payment method or budget), then re-press deploy-frontend for D58

## 33. SquawkBot — second bot: price + time-left entries, stop-loss exits (D66–D70+)
- [x] M1 Verification: sells before resolution (market-mechanics 2026-11-30); hard rule LIVE_EXITS_ENABLED = False with tests; D66–D70
- [x] M2 `squawk.py` pure entry/exit state machines + tests (41 tests incl. a property test: never oversell, never below the floor, never flip)
- [x] M3 Settings (SquawkParams, per-window profiles), help group "squawkbot", API hard limits, Strategies overlay; bounds tests
- [x] M4 Simulator `research/squawk_sim.py`, CLI (`python -m ticklock.research.edge squawk`), honest P&L (`research/pnl.py`), sweeps, backfill, nightly gate, dashboard job; fixtures with hand-computed fees (D71)
- [x] M5 Engine paper integration (`engine/squawk_desk.py`: both modes, floor sells, restart, kill switch, triggers graded), migration 0009, Engine ↔ simulator parity test (D72)
- [x] M6 Dashboard `/squawk` (rule-8 P&L cards, equity, breakdown, trades with price-path chart, open positions, triggers, backtest form + side-by-side), Settings group, Strategies/Bot grouping, `?bot=` on Performance (D73)
- [ ] M7 Deploy (backend, frontend), health check, E2E; server backtest + default sweep
- [ ] M8 `docs/research/squawkbot-2026-11-30.md` (holdout only) and handoff
- [ ] Live exits: verify SELL_LONG closes an UP position and how a DOWN position closes (one small live order each, owner present), then a DECISION to lift LIVE_EXITS_ENABLED

## 34. Settlement stuck → calls VOID, positions left open (D74)
- [x] Cause proven from the live API: the closed-markets scan pinned at a window resolved with no price to beat (151 such); new market types filled its 5 pages
- [x] Grade from the side the venue paid (`outcomePrices`); bounded scan + per-window look-ups; VOID after 2 h for every window; restored positions (SquawkBot via its desk) settle
- [x] One-off re-settle of the last 3 days (records, missing records, paper trades); heartbeat `unsettled` / `orphan_positions`; health-check lines
- [x] Tests: 469 passed (unit + Postgres/Redis), ruff, mypy
- [x] Deployed 26882c3 (DEPLOY_OK 13:16 UTC); health check 48070879299: `unsettled` 0, `orphan_positions` 0, VOID records 0 per day 4–8 Dec, "Re-settled 1876 voided call record(s), rebuilt 283, re-paid 852 paper trade(s); 0 still have no result", open paper trades 120 → 8

## 35. What still blocks live trading (health check 2026-12-08 13:30 UTC)
- [x] Live gate counts kill-switch drills as hard-rule breaches: 16 dashboard drills up to 2026-11-30 (32 RISK/CRITICAL events) fail `no_hard_rule_breaches` for every paper strategy, for good — D75 (not deployed: server down, §36)
- [x] Backtest gate can't judge feed_lag, algo_ensemble, research_edge, research_edge_2c: holdout n = 0 (the nightly backtest has no spot / ensemble / research-model inputs) — D76 (not deployed: server down, §36)
- [ ] After deploying D76: press Edge research on this branch, then check the next nightly's `edge_holdout` n per strategy and feed_lag's holdout n
- [ ] No strategy passes the backtest gate (EV after costs, FDR, deflated Sharpe); locked_only needs 300 holdout trades (138)
- [ ] NO-side order format still `unknown` (probe inconclusive every day: test, control and resting orders all accepted) — blocks the Live switch

## 36. Server down since 2026-12-10: AWS Free-plan account closed (owner moving to a new AWS account)
- [x] Diagnosed: `/api/health` 530 (CloudFront origin has no DNS); every AWS call from the buttons fails with `UnrecognizedClientException` since 2026-12-10 03:01 UTC (docs/failures.md)
- [ ] Owner: new AWS account → root MFA, Paid plan, $40 budget alert, `TickLockDeploy` policy + `ticklock-deploy` user, access key → GitHub secrets `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`
- [ ] Then: 0 · Check my setup → 1 · Set up server → Update everything (the Worker must point at the new CloudFront address) → owner account link from 2 · Deploy backend → 5 · Health check
- [ ] Fresh database in the new account: paper clocks (14 days / 200 trades) and the research recording start again. Old data stays in the closed account (restorable by upgrading it until about early March 2027)
