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
- [ ] NO-side order convention probe (needs venue keys on the server; preview only, never an order)
- [ ] Any strategy passing its backtest gate (needs ≥ 300 holdout trades; data is still accumulating)
- [ ] Owner account created (needs you: the one-time link in the '2 · Deploy backend' run summary)
- [ ] Merge to main so the buttons appear under Actions → Run workflow
- [ ] Compose smoke test on recorded fixtures (`VENUE_MODE=fixtures` is a setting but not built yet)


## Research follow-ups (sweep 2026-11-13, docs/research/)
- [ ] Re-run `ticklock.research.sweep` weekly; target ≥300 holdout trades per strategy.
- [ ] Run the sweep on recorded tick + book data once ≥2 weeks exist (higher fidelity than backfill).
- [ ] Watch locked_only paper results against its ~97% break-even win rate.
