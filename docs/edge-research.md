# Edge research — method and how to read the report

**Question.** Which information, available early in a window, predicts the final UP/DOWN result
better than the market price does at that moment — and is there a call rule that is right as often
as possible while the called side is still cheap, and does it make money?

**Where the answer lives.** The newest report is printed by the `Edge research (read-only)` button
(Actions → that workflow → the run's summary page). Results recorded so far are in
[`edge-research-results.md`](edge-research-results.md). Reading before building:
[`edge-research-notes.md`](edge-research-notes.md). Decisions: `DECISIONS.md` D34, D35.

Every number in the report is a **backtest on recorded live data**. Numbers marked "final slice" are
out of sample. Fees (taker Θ = 0.095) and 1¢ slippage are included. Nothing is a paper or live result.

## Words used

- **Edge** — how often a call is right minus its break-even (price paid + fee + slippage), in points;
  one point is about one cent per $1 contract.
- **Expected value (EV)** — average profit per contract bought, after fee and slippage.
- **95% CI** — the range the true value plausibly lies in. If an EV interval includes zero, the data
  cannot tell that rule from break-even.
- **Order-flow imbalance (OFI)** — net size added at the bid minus net size added at the ask.
- **Out of sample** — measured on data the model and the settings never saw.

## The dataset (Phase 1)

One row per market per checkpoint — 5%, 10%, 25% and 50% of the window — for BTC, ETH, SOL, XRP on
5m, 15m and 1h windows. A row holds 96 features, the cost of each side at that second (ask for UP,
1 − bid for DOWN), and the result.

- Only **trusted recordings**: the Engine's loop was sampled every minute and every required feed was
  healthy from 40 minutes before the window to its end (the same test the backtests use, D26/D27).
  That excludes everything before 2026-11-09, when the Engine was overloaded and stamped books late.
- **No look-ahead.** A feature is computed from a *view* cut at the decision second: index ticks by
  the time they reached us, books and trades by local receive time, a futures candle only after it
  closed, the previous window's result two seconds after it closed. A test rewrites everything after
  that second, flips the result, and requires every feature to stay identical; it also proves it
  catches a planted leak. Every run repeats the check on real markets and prints the outcome.
- Finished days are cached on the server, so a re-run only builds the newest day.

## Baselines (Phase 2) — everything must beat (a)

a. **Follow the price**: call the side priced above 50¢.
b. **The existing model's side** (its recorded read at 10/25/50%).
c. **Distance**: the side the settlement index is on, relative to the price to beat.

## Features (Phase 3)

Nine groups, in the order of the brief: order flow and book (Polymarket book and trades, spot signed
volume), lead-lag (spot vs the 60-second settlement average, BTC leading the others), position in the
window, time structure, volatility state, derivatives (Kraken perpetual, 1-minute candles), classic
indicators, streaks and regimes, and seven custom scores. The report's "gaps" section lists what
could not be computed and why (the recorder keeps no spot sizes; funding, open interest and
liquidations are not recorded; there is no macro calendar).

A **directional** feature points UP when positive. A **state** feature (spread, volatility, time
left) has no direction; it is tested as "does the favourite win more or less often than priced when
this is high?"

## Measuring one feature (Phase 4)

On the oldest 70% only:

1. Fit the price first (the mid on a log-odds scale, a curvature term, checkpoint and window).
2. Add the feature. **gain** is how much the out-of-fold log-loss improves (×1e-4; positive = the
   feature knows something the price does not). **z** is the strength of that, allowing for rows
   that move together.
3. Does the sign hold in the older 60% and the newer 40%?
4. **Decay**: does the feature still add anything when it is 5, 15 or 60 seconds old?
5. Fifths of the feature: how often UP happened against what the price said.

A feature "ADDS" only if it passes false-discovery control across all features × windows tried
(Benjamini–Hochberg, q = 0.10), its gain is positive and its sign holds in both halves. Features that
need weeks of history (hour of day, day of week, US session) are UNPROVEN whatever they show.

## Combining (Phase 5)

1. `M0` price only — the calibrated market price.
2. `M1` regularised logistic regression on the price plus the surviving features.
3. `M2` boosted trees that start from `M0` and may use every feature (monotone in the price and the
   distance features).
4. `M3` the average of 1 and 2.

Oldest 55% to fit, next 15% to choose settings, newest 30% untouched; an hour's gap between
slices. The model is chosen walk-forward on the first 70% (fit on everything before a block,
predict the block): a more complex model is chosen only if its improvement over the simpler one has
a 95% interval above zero — otherwise the answer is "the price". Probabilities are calibrated from walk-forward
predictions on the first 70%, so "70%" should be right about 70% of the time; the report prints the
check on the final slice.

## Algorithm ensemble (D38)

Seven algorithms, each a ridge logistic model over one group of indicators with the market price's
logit as an offset (so each says only what it adds to the price): trend, oscillators, position,
order flow, momentum/lead-lag, custom scores, streaks (`ensemble.py` lists the features of each). A
stacker weights them per window length from forward-chained out-of-sample predictions. The report
section "algos" fits on the oldest 70% and judges each algo and the ensemble on the newest 30%: share
right (95% CI), log-loss gain over the price (95% CI), and EV per contract after fee and slippage for
"≥ 60…80% sure by half-way". The job then refits on everything and writes `ensemble-model.json`, which
the Engine votes from live (shown on the cards, graded on the Calls page, paper strategy only).

## Call rules (Phases 6–7)

A rule calls a side at the first checkpoint, no later than a latest time, where the calibrated
probability is at least a bar **and** the side costs at most a maximum price **and** a skip filter is
off. One call per market. Swept: bar 60/65/70/75/80% × maximum price 55¢/65¢/75¢/none × latest
10/25/50% × skip {none, chop, volatility spike, thin book, all} = 300 rules, plus the same 300 using
the raw market price as the "model" for comparison.

For each rule, on the final slice: calls per day, share right with 95% CI, average price paid, EV per
contract with 95% CI after fee and 1¢ slippage (and at Θ = 0.0695, and if filled at the quote one
second later), worst losing streak, by coin and by window. The verdict is **profitable** (interval
above zero and it survives false-discovery control over all 600 rules), **loses money** (interval
below zero) or **break-even**. A rule **passes the gate** only with ≥ 300 final-slice calls, an EV
interval above zero, false-discovery control and deflated Sharpe ≥ 0.95. Under 300 calls it is
UNPROVEN. Picking the best rule from 600 is itself a choice made on that slice, so a rule that passes
goes to paper as a research-stage strategy — it is not proof.

## Running it

- `ops/requests/edge-research.json`: `{"mode": "run" | "show" | "dips", "days": 45, "rebuild": false}`.
  `run` rebuilds the report (finished days come from the cache); `show` prints the last report;
  `dips` answers "after a call, how often does the called side get cheaper before the close, how
  cheap, and is it still right when it does?" (`dips.py`, D39) and prints only that.
- The research container re-runs it after each nightly job; the workflow's daily schedule does the
  same once it is on `main`.
- It reads the database through a read-only session in a throwaway container with no venue keys.
  It never restarts the Engine and never touches trading.
- Locally, without any data: `python -m ticklock.research.edge selftest` runs the whole pipeline on
  simulated markets (an efficient one, and one with a planted 20-second lag that it must find).
