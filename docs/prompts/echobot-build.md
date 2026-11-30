# EchoBot build prompt

Paste everything below the line into a new Claude Code session on this repo. Written 2026-11-30 from
the owner's answers: a no-code "if this, then that" rule bot; visual blocks plus AI drafting; members
may trade their own accounts (phase 2, ships switched off behind verification); name EchoBot.
Build it after SquawkBot (docs/prompts/squawkbot-build.md).

---

Build EchoBot: PolyCracker's third bot. It is a no-code "if this, then that" rule builder. A user
chains steps: when something happens and conditions hold, do an action, then wait for the next step.
That lets owners and members automate a strategy they found, test it honestly, and run it.

Follow CLAUDE.md exactly. Live trading stays OFF, and no real order is placed during this build. Use
the installed skills (prove-it, live-preflight, failure-ledger, clean-review, handoff). Start from
the branch that is deployed now (check TODO.md and D47), use the next free migration number, and
continue the DECISIONS numbering.

EchoBot depends on SquawkBot, because it reuses three of SquawkBot's parts: the exit and sell state
machine, the LIVE_EXITS_ENABLED gate, and the event-driven simulator. If SquawkBot is not merged,
build those shared parts first as docs/prompts/squawkbot-build.md describes, then continue.

## 0. Read first
- CLAUDE.md, TODO.md, DECISIONS.md (D29, D30, D33, D34, D38, D41, D45, D46, D47 and the SquawkBot
  entries), docs/market-mechanics.md, docs/prompts/squawkbot-build.md
- backend/ticklock/squawk.py, research/squawk_sim.py, strategies.py, engine/runner.py (_tick,
  _publish and the bus channels, _maybe_trade, _enter, _mode_for)
- signals/engine.py (State, Signal, Quote, MarketCall), signals/flipwatch.py, signals/ledger.py
  (algos), model/fairvalue.py
- hard_rules.py, risk/sizing.py, execution/brokers.py, execution/deadman.py, venue/client.py,
  venue/fees.py, redact.py
- api/deps.py and api/security.py (the roles member < moderator < admin < owner, MFA, CSRF),
  api/routes/ai.py, chat_safety.py, api/routes/notifications.py, api/routes/plans.py (paid plans,
  built but off)
- research/jobs.py, stats.py, edge/stats.py, nightly.py
- frontend/src/pages/ (Performance, Backtest, Strategies, Bot, Settings), components/Chart.tsx,
  ui.tsx

## 1. Verify before building (rule 2)
Check docs.polymarket.us, the venue's API terms and live read-only responses. Record each answer in
docs/market-mechanics.md with a link and the date; anything you can't verify is UNVERIFIED.
(a) Do the API terms allow a third-party service to trade a member's account with that member's own
    API key, or is there a delegated or OAuth-style access option?
(b) Can a key be scoped to trading only (no withdraw or transfer)? Can the member revoke it?
(c) Are rate limits per key or per account?
(d) Are accounts individual-KYC only?
If (a) says no, or keys can't be limited to trading, phase 2 (section 6) is NO-GO. Record that in
DECISIONS, build phase 1 only, and tell the owner.

Also tell the owner plainly, once, in DECISIONS and in the handoff: running automated trading on
other people's accounts, especially for a fee, may need a regulatory review (CFTC/NFA rules on
commodity trading advisors). Claude can't make that call. Phase 2 needs an owner switch
MEMBER_LIVE_LEGAL_REVIEWED = false, set in the server environment and not from the dashboard.

## 2. The rule model (rules are data, never code)
A Rule has a name, a scope, a list of Steps, guardrails, a version and a hash. It is stored as JSON
and validated by pydantic in backend/ticklock/echo/schema.py, which carries a schema_version.
- **Scope:** coins (BTC/ETH/SOL/XRP), windows (5m/15m/1h), and optional time-of-day and day-of-week
  limits in UTC or the owner's zone, America/Indiana/Indianapolis.
- **Instances:** each rule runs one state-machine instance per matching market (rule × slug). The
  instance starts at step 1 and resets when the market closes.
- **Step:** WHEN (an event or "every tick") + IF (a condition tree) → THEN (actions) → NEXT. NEXT is
  go to step k, stay, restart, or end for this market. A step can have a timeout: "if step k isn't
  satisfied within N s, go to step j or end."
- **Condition tree:** AND/OR/NOT groups, nested up to depth 4, at most 30 conditions per rule.
- **Variables:** a small set of named variables per instance (numbers or sides), set by actions and
  read by conditions. Examples: touched_price, entry_price, a counter.
- **Operators:** > ≥ < ≤ = between; crosses above / crosses below; "for at least N ms" (the value
  must persist); "within the last N s"; "since step start" and "since market open". Values can be
  constants or variables, and offsets like "entry_price − 0.15" are allowed.

Operands, all read through no-future-data views (the same views the backtest uses):
- **Market:** buy or sell price of UP, DOWN, the leading side, the trailing side, or "the side
  matched earlier". Also mid, spread, aged depth at or near a price (spoof gate D30), book
  imbalance, seconds left, % of the window elapsed, phase, coin and window.
- **Price path:** touched X; change over the last N s; high or low since step start or market open;
  drawdown from the high.
- **Underlying:** the settlement index against price_to_beat (in $ and in σ), live spot against
  price_to_beat, spot move over the last N s, realized volatility.
- **CrackerBot:** signal state (WATCHING…LOCKED), side, confidence, edge, p_up; the algos and
  ensemble votes (D38/D41); flip-watch flags; the active risk and halt reasons.
- **Flow:** taker buy or sell volume over the last N s. Label it in the UI with the hard rule's
  warning: "volume isn't a clean signal".
- **History:** the previous N outcomes for this coin and window (streaks); this rule's last result
  and its P&L today.
- **Position:** has position, entry price, unrealized P&L per share, time held, any resting orders.

Actions, from an allowlist only:
- **BUY:** side = UP / DOWN / leading / matched side. Price: limit ≤ X, or "ask but no more than
  cap", or rest post-only at X (D46 patient machinery). Size: fixed $, % of the rule's bankroll, or
  contracts.
- **SELL / CLOSE:** a limit with a floor, using SquawkBot's exit state machine. Includes stop-loss
  (offset or absolute trigger, max loss X, rest at the floor on a gap) and take-profit. Live use is
  blocked while LIVE_EXITS_ENABLED is False.
- **Control:** cancel this rule's resting orders; set variable; wait N s; go to step; end for this
  market; pause rule.
- **NOTIFY:** an in-app bell notification (notifications.py) with a template message. A rule made
  only of NOTIFY actions is an "alert rule": it never trades, and anyone can run it.

Rule guardrails (user-set, never looser than the hard rules):
- max entries per market
- max open positions
- max trades per day
- cooldown after a loss
- daily loss stop
- a bankroll for the rule's paper book

Safety, enforced in code with tests:
- No eval or exec, no user code, no templates that run code.
- Unknown operands or actions are rejected, and size and depth are bounded.
- Each rule has an evaluation-cost budget.
- A rule can never change settings, hard rules or another user's rules.
- Every action passes the full hard-rule stack after the rule decides:
  - risk filters and halts block entries (D29: still recorded and graded)
  - limit orders only, at 0.01–0.99, with max slippage and the 20% depth cap
  - entry jitter, rate limits, exposure caps, loss limits, kill switch and dead-man switch
- Rules can add stricter limits, never looser ones.

Templates, shipped as ready-made rules:
- SquawkBot · threshold
- SquawkBot · dip
- Called favourite
- "alert me when a side hits X¢ with N min left"
The SquawkBot templates must reproduce squawk.py's decisions exactly on the same fixtures. That
parity test is the proof that the rule engine is right.

## 3. Engine and architecture
- Write the logic as pure modules with no I/O in backend/ticklock/echo/: schema.py, catalog.py
  (operands, operators, units, bounds, help text: one source for the validator, the UI and the AI),
  compile.py (JSON to a bounded evaluation tree), evaluate.py and instance.py (the per-market state
  machine). The live evaluator and the simulator call the same code.
- Run the evaluation in a separate `echo` service (its own container in the Compose file), not
  inside the engine's 250 ms loop. TODO notes the loop lag is already rising.
  - The engine publishes a compact per-tick snapshot on a new bus channel for echo. Measure its lag.
  - If echo's view is more than 500 ms stale, echo halts its entries (hard rule: stale feed).
- Owner rules send intents back to the engine's order path, so the hard rules, rate limiter,
  exposure, kill switch and dead-man switch stay in one place.
  - Strategy id = `echo:<rule_id>:v<version>`, with `bot="echo"` on StrategySpec (added by SquawkBot).
- Every rule paper trades on its own PaperBook, using SquawkBot's fill model: aged book, partial
  fills, exact fees, 300 ms latency, and the queue haircut on resting orders.
- Scale limits, set by settings and plan:
  - rules per user and active instances per user
  - backtest jobs per day
  - a global evaluation budget; when it's exceeded, the oldest paper rules pause and an alert goes out
- Admins can pause any rule.

## 4. Lifecycle and gates (same as everything else: backtest → paper → live)
- Rule versions are immutable. Editing makes a new version, which starts again at draft.
- Stages are draft → backtest → paper → live. Live needs the existing gates: ≥300 holdout trades,
  BH-FDR, deflated Sharpe, then ≥14 days and ≥200 paper trades.
- **Trial counter:** every backtest a user runs on a rule family counts as a trial. Deflated Sharpe
  uses that count.
- The newest 30% of data is the holdout. It is shown once per version (D34); after that the result is
  marked "holdout already seen".
- The UI tells users plainly that tweaking a rule until the backtest looks good is how strategies that
  don't work get found.
- Owner rules can go live on the owner's account once they pass the gates, the Live switch is on and
  2FA is done.
- Member rules can go live only through phase 2.

## 5. Builder UI (/echo)
- **Rule list:** stage, mode label, and a rule-8 P&L card per rule. Members see only their own rules;
  admins see all.
- **Visual builder:**
  - a Scope card, then Step cards with WHEN / IF / THEN / NEXT
  - drag to reorder; AND/OR groups
  - dropdowns and units fed by GET /api/echo/catalog
  - inline validation errors, and a live plain-English readback of the whole rule
  - an Advanced JSON view
  - a templates gallery
  - works at phone width (D47)
- **"Replay on a past market":** pick a settled market and see each step's transitions and the orders
  drawn on the /market/:slug price chart.
- **Backtest:** a form (date range, conservative-fee switch) that queues a job through research/jobs.py,
  within the user's quota. Results show rule-8 figures, per-step stats and a trade list showing which
  step and condition fired.
- **AI draft:** a box for "describe your strategy in plain English".
  - The backend calls the Claude API and asks for output in the rule schema (tool or structured
    output, using the catalog). The model name is a setting, not hardcoded.
  - The output is validated and shown as blocks, with the plain-English readback. Any assumption the
    AI made is highlighted for the user to confirm.
  - The user edits and saves it as a draft. The AI never saves, backtests, promotes, trades or sees
    keys.
  - The user's text is untrusted input; follow the ai.py and chat_safety.py patterns.
  - Spend is capped per user and per month (ai_monthly_cap_usd).

## 6. Phase 2: members trade their own accounts (built switched OFF; only if section 1 allows)
Member live trading needs ALL of the following:
- section 1 (a) and (b) verified
- MEMBER_LIVE_LEGAL_REVIEWED = true in the server environment
- an owner dashboard switch "Member live trading" (admin + 2FA)
- the member's own Live switch (2FA)
- a stored, versioned acknowledgement of the risk disclosure
- the member's rule passing the gates

The member's API keys:
- They are entered on a form that posts straight to the backend.
- They are encrypted at rest with AWS KMS envelope encryption (one data key per user) and stored only
  as ciphertext.
- They are decrypted only in memory inside the member execution worker.
- They are never returned to the frontend and never logged (extend redact.py). They never go in an AI
  prompt.
- The member can revoke or delete them at any time, which cancels all their orders.
- Adding keys needs re-authentication and 2FA.

Member execution:
- It runs in a per-member execution worker that uses the same hard-rule library, the member's own
  signer and the member's own rate limits.
- The client exposes place and cancel only; there are no withdraw or transfer calls.
- Each member has their own kill switch, dead-man switch, loss limits and caps. A member's caps can
  never be looser than the hard rules.
- The owner's global kill switch stops every member too.
- Member P&L, positions and orders are visible to that member and to admins only.

Update CLAUDE.md's hard rules (rule 9) with the member-key rules, and add tests to
test_hard_rules.py. Those tests cover four things:
- keys never appear in logs, API responses or AI prompts (scan the bodies)
- member live is refused unless every gate is open
- the global kill switch stops members
- revoking keys cancels all orders

## 7. Tests (all must pass before each push)
- **Schema:** bounds, depth and size limits, unknown operand or action rejected, schema_version
  migration.
- **Evaluator:** every operator, including crosses, persistence and within-N-s; step transitions and
  timeouts; variables; reset per market; one instance per rule × market.
- **No lookahead:** a property test proves the evaluator can't read data after t. Feed it truncated
  views and compare.
- **Parity:** the SquawkBot templates match squawk.py; the live evaluator matches the simulator on
  the same fixture stream.
- **Hard rules:** a rule can't exceed any limit; risk filters block entries but the trigger is still
  recorded; the kill switch stops all echo rules; stale snapshots halt echo; sells are blocked live
  while LIVE_EXITS_ENABLED is False.
- **Permissions:** a member can't read or edit others' rules; a member can't go live without phase 2;
  alert rules never place orders.
- **AI:** drafts are schema-validated, never saved on their own, and prompt injection in the user's
  text can't add actions outside the allowlist.
- **Load:** N rules × all markets stay inside the evaluation budget, and the engine loop lag doesn't
  get worse.
- **Frontend:** typecheck and build; E2E through the E2E button with throwaway accounts only.

## 8. P&L figure (rule 8, every surface)
Per rule and per user total, labelled BACKTEST / PAPER / LIVE (never mixed) and in-sample / holdout,
show:
- net P&L in $ after fees and slippage
- n trades and win rate with a Wilson 95% CI
- EV per trade and per $1 contract with a 95% CI clustered by clock hour
- fees, slippage, max drawdown and profit factor
- the break-even win rate at the average entry
- the stop and exit effect against holding
- the trial count
The settings hash and rule hash, date range and data source sit under it. Don't add a public
leaderboard; it rewards overfitting.

## 9. Milestones (commit and push after each; update TODO.md)
1. Verification (section 1) and DECISIONS.
2. echo/schema + catalog + compile + evaluate + instance, with tests and the template parity test.
3. Simulator integration, backtest jobs and the trial counter.
4. The echo service, the engine snapshot channel, paper trading, and owner live wiring (still behind
   the Live switch and the gates).
5. Builder UI, replay and backtest views.
6. AI draft.
7. Phase 2, switched off, or a NO-GO record.
8. Deploy through the ops/requests buttons; verify with the run result, "5 · Health check" and E2E.
9. Handoff.

Done means:
- Owners and members can build, replay, backtest and paper trade rules from the dashboard.
- The SquawkBot templates match SquawkBot exactly.
- Every P&L figure meets rule 8.
- Live stays off, and phase 2 is either switched off and fully tested or recorded as NO-GO.
