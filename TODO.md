# TODO.md — TickLock build checklist

Legend: [x] done and verified · [ ] open. Each milestone ends with tests + commit + push.

## 0. Intake
- [x] Tools, repo, domain (skipped), Cloudflare ✅, AWS ✅, Polymarket US ✅,
      Anthropic (skipped), SMTP (skipped), Stripe (skipped), owner email, name

## 1. Repo skeleton
- [x] CLAUDE.md, DECISIONS.md, docs/failures.md, config/deploy.env
- [ ] Monorepo layout, pinned + hashed dependencies, CI (ruff, mypy, pytest, vitest,
      frontend build, actionlint, gitleaks, compose smoke, install.sh twice)

## 2. Market mechanics
- [ ] docs/market-mechanics.md from docs + live API (rules, fees, tick, min order,
      order types, rate limits, WS channels, price-to-beat, discovery, settlement,
      cancel-all, incentives)
- [ ] Rule parser: rules text → RuleSpec; unknown text → NO-TRADE + alert
- [ ] Fee model from per-market `feeCoefficient`

## 3. Venue client
- [ ] Ed25519 signing; public gateway + authenticated REST; markets/private WS
- [ ] Dry-run client; fixtures recorded from real responses
- [ ] Only place/cancel/read — no withdraw/transfer calls exist

## 4. Data recorder
- [ ] Market discovery loop (Up/Down, all coins, 5m/15m/1h/1d)
- [ ] Books, trades, price to beat, outcomes; BRTI-family index 1 Hz
- [ ] Spot feeds (Coinbase, Kraken, Bitstamp, Gemini, Binance.US)
- [ ] ms timestamps (exchange + local), NTP drift, per-feed latency/gap logs
- [ ] Settlement convention self-check vs stamped priceToBeat

## 5. Research engine
- [ ] Fair value (averaging-window aware, fat tails) + calibration
- [ ] Backtester (no lookahead; latency, queue, partial fills, fees, slippage)
- [ ] Candidate strategies; purged walk-forward + holdout; Wilson CI; Brier;
      reliability chart; FDR / deflated Sharpe; gates to paper and live
- [ ] Nightly job + Parquet export

## 6. Signal engine
- [ ] All 11 call states with logged transitions and inputs; hit rates per state

## 7. Risk engine
- [ ] Trade gate, presets, Kelly, depth cap, correlation buckets, caps, breakers
- [ ] One test per hard safety rule

## 8. Execution
- [ ] Paper broker (simulated fills vs live book) on the same path as live
- [ ] Live broker behind Live switch (admin + 2FA); dead-man; kill switch; jitter

## 9. Backend API
- [ ] Auth (Argon2, sessions, CSRF, TOTP, passkeys, invites, lockout, rate limits)
- [ ] Roles, markets/signals/strategies/performance/settings (versioned) APIs
- [ ] WebSocket hub; chat + moderation + anti-scam; structured logs + redaction
- [ ] AI endpoints (spend cap; copy-prompt fallback); Stripe (off) + test double

## 10. Frontend
- [ ] Live grid, market detail (charts, ladder, depth, trades, timeline), bot,
      strategies, settings, performance, chat, admin, Setup & Ops, plans, legal
- [ ] PWA, dark mode, phone layout; Worker proxy for /api and /ws

## 11. Deploy
- [ ] CloudFormation stack, install.sh (idempotent), compose, backups, health
- [ ] Buttons 1–5, Update everything, Roll back, Backup now, Ask Claude, Fix with Claude
- [ ] Live at the temporary Cloudflare URL; latency + feed reachability measured

## 12. Verification + docs
- [ ] README (beginner), docs/ARCHITECTURE.md, TEST-MATRIX.md, TEST-REPORT.md
- [ ] Playwright E2E on the live URL (desktop + phone), API/WS tests, workflow runs
- [ ] Safety rules proven on the live system (paper only)
- [ ] Final report
