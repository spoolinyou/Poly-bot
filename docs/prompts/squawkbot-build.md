# SquawkBot build prompt

Paste everything below the line into a new Claude Code session on this repo. Written 2026-11-29 from the owner's answers (gap rule: rest a sell at the floor; X, dip timing and stop basis all user settings; bot inside the engine; name SquawkBot).

---

Build SquawkBot: PolyCracker's second bot. It enters on price and time left, exits with a stop-loss,
and ships with its own event-driven backtester and an honest P&L figure.

Follow CLAUDE.md exactly. Live trading stays OFF, and no real order is placed during this build. Use
the installed skills (prove-it, live-preflight, failure-ledger, clean-review, handoff). Start from
the branch that is deployed now. Check TODO.md and D47 to make sure you are not building on a stale
copy, and use the next free migration number (D47 had a clash). New DECISIONS start at D53.

## 0. Read first
- CLAUDE.md, TODO.md, DECISIONS.md (D12, D14, D26–D31, D33, D35, D39, D46, D47), docs/market-mechanics.md
- backend/ticklock/strategies.py: StrategySpec, CANDIDATES, decide(), specs_for(), may_enter()
- backend/ticklock/engine/runner.py: _tick, _maybe_trade, _enter (re-check after jitter, its
  special cases), _maybe_exit, _place_resting/_manage_resting, _close_positions, _mode_for
- backend/ticklock/risk/sizing.py (size_trade, walk), hard_rules.py, execution/brokers.py,
  execution/patient.py, venue/client.py (INTENTS, validate_order), venue/fees.py
- backend/ticklock/config_schema.py (RuntimeSettings, StrategyParams), settings_help.py,
  api/routes/settings_routes.py
- backend/ticklock/research/: backtest.py (_fill), dataset.py (load_markets, degraded_slugs),
  edge/loader.py, edge/series.py, edge/dips.py, stats.py, edge/stats.py, nightly.py, jobs.py
- frontend/src/pages/: Performance.tsx, Backtest.tsx, Strategies.tsx, Bot.tsx; components/Chart.tsx, ui.tsx
- backend/tests/test_hard_rules.py, ops/README.md

## 1. Verify before building (rule 2)
On docs.polymarket.us, and from live read-only API responses where possible, find:
(a) how to sell a held position before resolution, i.e. SELL_LONG / SELL_SHORT, and how to exit a
DOWN (NO) position on the one-book venue;
(b) any fee on selling or on settlement;
(c) whether a resting GTD sell is allowed.
Record each answer in market-mechanics.md with a link and today's date. Anything you can't verify is
marked UNVERIFIED. Until (a) is verified, add a hard-rule constant LIVE_EXITS_ENABLED = False. While
it is False, no squawk strategy can be promoted to live; enforce that and test it.

## 2. What SquawkBot does
Two strategy ids under one bot family "squawk". Each gets its own PaperBook, stage and P&L, plus a
combined SquawkBot total. Add `bot: str = "crackerbot"` to StrategySpec so the UI can group them.

- squawk_cross ("SquawkBot · threshold"): buy the side whose buy price is ≥ entry_min_price
  (UP = best ask, DOWN = 1 − best bid) when seconds_left ≤ entry_max_seconds_left and
  ≥ min_seconds_left, and the price is ≤ entry_max_price. The condition must hold for confirm_ms,
  counting only aged depth (spoof gate D30).
- squawk_dip ("SquawkBot · dip"): ARM when a side's price touches touch_price inside the touch
  window. Then BUY that same side when its price is ≤ dip_price inside the buy window.
  - DISARM if the price trades below dip_disarm_price before the fill, at the market close, or
    after arm_timeout_s.
  - entry_order is "take" (IOC limit at ≤ dip_price) or "rest" (post-only GTD at dip_price, reusing
    the D46 patient machinery).
- Exits apply to both modes and are a pure state machine:
  - STOP fires when the position's sell price (UP = best bid, DOWN = 1 − best ask, once confirmed in
    step 1) is strictly below the stop trigger for stop_confirm_ms, counting aged depth only. That
    confirmation is the guard against stop-hunting.
  - stop_basis: "offset" (trigger = entry − stop_offset) or "absolute" (trigger = stop_price).
  - floor = entry − max_loss_per_share (X). Never sell below the floor.
  - On a stop: if the sell price is ≥ floor, send an IOC sell limited to max(floor, price − 2 ticks),
    taking ≤ 20% of visible depth. Rest any remainder as a limit sell at the floor.
  - If the price has already gapped below the floor, rest a limit sell at the floor until close −
    stop_rest_until_s. If it never fills, the position rides to resolution.
  - Optional take-profit (off by default): sell when the price is ≥ take_profit_price.
  - Everything else holds to resolution (tie settles Up).
- Optional filter require_model_agree (default off): CrackerBot's signal must be CALLED or LOCKED on
  the same side.
- Hard rules still apply in full:
  - The risk filters and halts in NO_ENTRY block every squawk entry. Blocked triggers are still
    recorded and graded (D29).
  - Entry jitter, rate limits (sells count too), exposure caps, loss limits, limit-only orders and
    prices from 0.01 to 0.99.
  - Risk filters never block an exit.
  - "Cancel resting orders on fast moves" stays as D46 implements it, for entries. A resting exit
    sell is exempt only if it can never exceed the held quantity, never be priced below the floor,
    and never open or flip a position. Record this as a DECISION and add hard-rule tests for all
    three conditions.
  - On a halt, the dead-man switch or the kill switch, resting exit sells are cancelled like
    everything else, and the position rides to resolution. Record that too.
- Positions stay keyed (strategy_id, slug).
  - max_entries_per_market defaults to 1; reenter_after_stop defaults to off.
  - Exits are never treated as unexpected fills.
  - On restart, re-place paper floor sells for squawk positions that are still open.
- Write the logic as pure functions/classes in backend/ticklock/squawk.py with no I/O. That covers
  the entry state machine (including the per-(strategy, slug) dip arming state) and the exit state
  machine. The engine and the simulator both call this same code, with a parity test.

## 3. Settings (every value editable on the dashboard, versioned, admin + 2FA + reason)
Add SquawkParams to RuntimeSettings with Field bounds tied to hard_rules. Add help entries in a new
"squawkbot" group in settings_help.HELP, and add the overlay in specs_for(). Show times in min:sec in
the UI and store them in seconds. Profiles are per window (5m, 15m, 1h), each with enabled + coins
(BTC/ETH/SOL/XRP).
Defaults: the 15m profile is on; 5m and 1h are off and scale the time settings to 1/3 of the window.

| setting | default (15m) | notes |
|---|---|---|
| entry_min_price | 0.80 | threshold |
| entry_max_price | 0.90 | never pay more; ≤ 0.99 |
| entry_max_seconds_left | 300 | "5 min or less left" |
| min_seconds_left | 15 | ≥ 10 (hard floor) |
| confirm_ms | 1500 | price must hold |
| touch_price | 0.80 | dip mode |
| touch_max_seconds_left | 300 | = window length means "any time" |
| dip_price | 0.70 | dip buy limit |
| buy_max_seconds_left | 300 | dip buy window |
| dip_disarm_price | 0.60 | don't catch a falling knife |
| arm_timeout_s | 0 (off) | |
| entry_order | take | take / rest |
| stop_enabled | true | |
| stop_basis | offset | offset / absolute |
| stop_offset / stop_price | 0.15 / 0.65 | 80¢ entry → stop below 65¢ |
| max_loss_per_share (X) | 0.20 | floor = entry − X; owner tunes |
| stop_confirm_ms | 1500 | anti stop-hunt |
| stop_rest_until_s | 10 | stop resting the floor sell this many seconds before the close |
| take_profit_enabled / price | false / 0.97 | |
| require_model_agree | false | |
| size_mode | fixed_usd | fixed_usd / pct_bankroll / contracts |
| size_value | 5 | $5 matches the backtester stake |
| max_open_positions | 4 | |
| max_entries_per_market | 1 | |
| reenter_after_stop | false | |

The threshold and dip modes keep separate copies of the stop settings. A test proves that settings
can never loosen a hard limit.

## 4. Backtester (backend/ticklock/research/squawk_sim.py + CLI + dashboard job)
- Event-driven replay of recorded book_snapshots and venue_trades for every trusted settled market.
  Exclude degraded_slugs() markets and use data from 2026-11-09 on, following the edge/loader.py
  "no future data" views. It calls squawk.py, so decisions match the engine.
- Fills:
  - Decisions use the book at t; fills use the book at t + latency_ms (default 300) plus the entry
    jitter.
  - IOC orders walk the AGED, spoof-filtered levels with partial fills, the 2-tick cap and the 20%
    depth cap.
  - Taker fee is Θ·C·p·(1−p), banker's-rounded to the cent per fill. Θ comes from the market's
    fee_coefficient, and a "conservative" switch prices at 0.095 (D35). Report both.
  - Resting orders fill only when the price trades ≥1¢ through the limit, at the limit, with maker
    fee 0 (queue haircut). For a resting sell that means the best bid is ≥ limit + 1¢.
  - Settlement uses markets.outcome.
- Per trade, record: market, coin, window, mode, side, seconds_left at entry, entry price, qty, fee,
  slippage, the exit type (RESOLVED_WIN / RESOLVED_LOSS / STOP_FILLED / STOP_FLOOR_FILLED /
  STOP_FLOOR_UNFILLED / TAKE_PROFIT), exit price and net P&L, plus the COUNTERFACTUAL held-to-
  resolution P&L. With that, the report can show what the stop saved and what it cost on trades that
  would have won.
- Dip mode also reports markets that armed but never filled, and how they resolved (adverse
  selection, D39/D46). Triggers blocked by risk filters are reported separately and graded.
- Sweeps (research only, D45) cover entry_min_price, entry_max_seconds_left, the stop trigger, X,
  dip_price and touch window.
  - Choose on the older 70%. Report once on the newest 30% holdout (D34).
  - Use BH-FDR across the grid, and deflated Sharpe from stats.py.
  - The nightly gates apply unchanged (≥300 holdout trades → paper; ≥14 days and ≥200 paper trades
    → eligible).
- Optional 1-minute backfill mode for longer history: entries only, labelled "backfill — stops not
  simulated". Never merge it with recorded results.
- The backtest runs on the server through the research/backtest button workflow (ops/README.md),
  because the data lives only in the server DB.

## 5. The P&L figure (rule 8, on every surface)
Headline: Net P&L in $ after fees and slippage, labelled BACKTEST / PAPER / LIVE (never mixed) and
in-sample / holdout. Beside it:
- n trades and win rate with a Wilson 95% CI
- EV per trade and per $1 contract with a 95% CI clustered by clock hour (edge/stats.py)
- fees paid, slippage, max drawdown, profit factor
- the break-even win rate at the average entry price
- stop count and the stops' net effect against holding
The settings hash, date range and data source sit under it. Reuse summarize()/trade_stats() and the
Performance tabs. Add `?bot=squawk` and `?strategy=` filters.

## 6. Dashboard
A new /squawk page:
- headline P&L card (Honest/Stat), equity curve (LineChart), and a breakdown by mode × window × coin
- trade list with exit reasons and a link to /market/:slug, with entry and stop/floor lines drawn on
  the price path
- open positions, with resting floor sells
- admin "Run backtest" form (settings or a candidate, date range, conservative-fee switch), results
  view, and a side-by-side against CrackerBot strategies on the same markets
Add a settings group "SquawkBot" on Settings.tsx, and group SquawkBot on Strategies.tsx and Bot.tsx
by `bot`. Mobile layout as in D47.

## 7. Tests (all must pass before each push)
- Entry: boundaries (79¢ no / 80¢ yes; 300 s vs 301 s; max price; min_seconds_left), confirm_ms,
  aged depth, require_model_agree, risk filter blocks but still records.
- Dip: touch → dip → buy; no touch, no buy; touch outside its window; disarm below
  dip_disarm_price; take vs rest.
- Exit:
  - offset vs absolute trigger; strictly below; stop_confirm_ms ignores a brief spoof dip
  - IOC partial fill plus remainder resting at the floor; gap below floor rests at floor; unfilled
    floor rides to resolution
  - never sells more than held; never below floor; never flips; take-profit
- Simulator: hand-computed fixtures (fees to the cent). Engine paper path and simulator give the same
  decisions on the same fixture stream.
- Hard-rule tests in test_hard_rules.py: LIVE_EXITS_ENABLED gate, resting-exit limits, settings
  can't loosen limits.
- Frontend: typecheck and build. E2E through the E2E button with throwaway accounts only.

## 8. Milestones (commit and push after each; update TODO.md)
1. Verification (section 1) and the DECISIONS entries.
2. squawk.py with its tests.
3. Settings, help and API.
4. Simulator, CLI and stats, tested on fixtures.
5. Engine integration in paper.
6. Dashboard.
7. Deploy through the ops/requests buttons and verify with the run result plus "5 · Health check" and
   E2E. Run the server backtest and the default sweep.
8. Write docs/research/squawkbot-<date>.md: rule-8 figures, holdout only, caveats; then handoff.

Done means:
- SquawkBot is paper-trading on the server with both modes.
- The backtest and the P&L card show real numbers with n, CI, fees and slippage.
- Live exits stay blocked until sells are verified.

## 9. Be honest about the prior evidence
- D33: paper buys at 65–85¢, held, won 219/298 at −2.4¢ per contract.
- D31: early exits lost money; D39/D46: dip buys fill more often on calls going wrong.
- Break-even at 80¢ is about 81.1% (Θ 0.0695) or 81.5% (Θ 0.095).
Report whatever the holdout says, including "no edge", and never tune on the holdout.
