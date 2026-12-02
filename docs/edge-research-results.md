# Edge research — results so far

**Status: no edge found. No rule passed. The best available "model" is the market price itself.**

**Update 2026-11-25 (scheduled run of 2026-11-24, 15.3 days, 10,908 markets):** the answer holds and
is firmer. 0 of 92 features add information beyond the price after correcting for the number tried
(the nine trend indicators that passed on 3.6 days no longer pass). The model chosen is the price.
0 of 600 rules passed the gate. Best rule for being right: "at least 80% likely by half-way, skip thin
books" — 641 calls, right 91.0% (95% CI 88.5–93.1%) at 90.1¢ + 1¢, EV −0.9¢ (CI −3.1…+1.3):
break-even, does not make money. Following the price on 5-minute markets at 10%: right 63.9%
(CI 61.2–66.5%) at 64.1¢, EV −3.2¢ (CI −5.7…−0.8): loses money. The one positive-looking cell, 1-hour
markets at half-way (n = 113, EV +5.0¢, CI −2.8…+12.9), includes zero. Backtest on recorded live data,
fees and slippage included. Coverage after D37: 4,147 of 7,987 five-minute markets have a quote at 5%
of the window (was 604 of 3,346).

**Cheaper entries after a call (D39, run 2026-11-25 19:33 UTC, Actions run 45685994482):** 11,011
trusted markets, 115,991 calls, 2026-11-09 → 11-25. Backtest on recorded live data; a resting buy is
counted as filled when the called side's price touched it (no queue position, so optimistic), maker
fee 0 (UNVERIFIED; the taker-fee figure is printed beside it).

- **Dips are common, but a dip is mostly a call going wrong.** 5-minute, model's read at 50%, ≥ 75%
  sure: 5,966 calls, right 86% (85–87) at 86¢. 42% later got ≥ 10¢ cheaper, but those were right only
  67%; 25% reached 50¢ or less, and those were right only 45%. A resting buy 10¢ under: EV −3.9¢ per
  fill (−6.3…−1.6). At 75% of a 5-minute window (≥ 75% sure, 6,766 calls, right 93% at 93¢): 20% got
  ≥ 10¢ cheaper (right 64% then), 11% reached 50¢ (right 37% then); 10¢-under buy EV −8.3¢ (−11.2…−5.3).
- **5-minute and 15-minute windows: waiting never paid.** 0 of 96 (5m) and 0 of 86 (15m) resting-buy
  tests had an EV interval above zero; most were clearly below.
- **1-hour windows: possible, not proven.** 9 of 71 tests had an EV interval above zero (about 2
  expected by chance). Best: follow the price at 75%, ≥ 90% sure — 200 calls, right 100% (97–100) at
  97¢; a buy 10¢ under filled 16% (32 fills), right 97%, EV +10.8¢ per fill (+4.3…+17.2; taker fee
  +9.6¢), +1.8¢ per call (+0.5…+3.0), positive in both halves. Model at 75%, ≥ 90% sure: 265 calls,
  27% filled, right 90%, +9.1¢ (+0.4…+17.7). Both are under 300 fills and were picked from many
  groups: UNPROVEN. Next step would be a paper strategy, not live.

**Algorithm ensemble (D38, first run 2026-11-25 21:25 UTC, Actions run 45701236487, 16.4 days):**
fitted on 31,864 older rows, judged on the newest 11,744. Ensemble right 70.1% (68.4–71.8) vs the
price 69.8% (68.2–71.4); log-loss gain over the price +5.6 ×1e-4 (−39.6…+50.8): cannot be told from
the price. Following its side: EV −1.5¢ (−3.0…−0.1), loses money. Its call rules ≥ 60…80% sure by
half-way (1,816–2,913 calls): all break-even, e.g. ≥ 75% → right 83.5% at 81.9¢, EV −0.7¢ (−2.6…+1.3).
Each algo alone is worse than the price except "position in the window" (+20.2, CI −30…+70), and the
ensemble is essentially that algo. Backtest on recorded live data, fee Θ = 0.095 and 1¢ slippage.
The Engine loaded the model (heartbeat `ensemble: ok`, 80 ms a vote round; CPU 31%).

**Non-negative combiner (D57, run 2026-11-27 13:23 UTC, Actions run 46006596459):** same data split
(33,080 older rows, 11,168 newest). Ensemble right 70.0% (68.3–71.6) vs the price 69.7% (68.1–71.3);
log-loss gain −8.7 ×1e-4 (−52.6…+35.2): still the same as the price. Following its side: EV −1.9¢
(−3.4…−0.5). Call rules ≥ 60…80% (1,830–2,748 calls): all break-even, e.g. ≥ 70% → right 79.1% at
77.3¢, EV −0.6¢ (−2.4…+1.1). Weights (5 min): position 0.91, futures 0.33, streak 0.30, custom 0.14,
crowd drift 0.11, the other 8 algos 0. Backtest on recorded live data, fee Θ = 0.095, 1¢ slippage.

**Thirteen algos (D53, run 2026-11-27 11:11 UTC, Actions run 45985048078, report code 6-5f606da7):**
the three scalping algos (fast trend: EMA 9/21, Hull slope, Supertrend, Parabolic SAR; fast
oscillators: Stoch RSI, Williams %R, RSI-15s, Fisher; breakout: opening range, squeeze, Donchian,
anchored VWAP) changed nothing. Fitted on 33,080 older rows, judged on the newest 11,058: ensemble
right 70.1% (68.5–71.7) vs the price 69.7% (68.1–71.3); log-loss gain over the price −0.1 ×1e-4
(−48.0…+47.8): the same as the price. Following its side: EV −1.7¢ (−3.1…−0.3), loses money. Call
rules ≥ 60…80% sure by half-way (1,823–2,750 calls): all break-even, e.g. ≥ 75% → right 82.7%
(80.6–84.6) at 81.4¢, EV −1.0¢ (−3.0…+0.9). Each new algo alone is worse than the price (right
64.9–66.1%); only "position in the window" ties it (+9.8, −38…+58). Backtest on recorded live data,
fee Θ = 0.095 (the API taker fee is 0.0695 since 2026-11-25, which would lift every EV by about
0.6¢ at these prices: still inside zero) and 1¢ slippage.

Everything here is a **backtest on recorded live data** (not paper, not live). "Final slice" numbers
are out of sample. Profit figures include the taker fee at Θ = 0.095 and 1¢ slippage, held to
settlement. Method: [`edge-research.md`](edge-research.md). Full tables: the run pages of the
`Edge research (read-only)` button.

| Run | When (UTC) | Data | Final slice | Run page |
|---|---|---|---|---|
| 1 | 2026-11-12 21:50 | 4,455 markets, 3.44 days | 11-11 20:20 → 11-12 21:40 | Actions run 43312993783 |
| 2 | 2026-11-13 02:31 | 4,640 markets, 3.62 days | 11-11 22:20 → 11-13 02:00 | Actions run 43351940883 |

Run 2 is the one quoted below. It differs from run 1 in two ways that make it stricter: rows are
grouped by clock hour for every interval, and the model is chosen walk-forward on the first 70%.
Honest caveat: because the method changed after run 1 printed its results, and every re-run draws a
new "newest 30%", the final slice has been looked at more than once. Nothing was tuned to it, but it
is not a single sealed test. A rule would have to pass here **and** then in paper.

## 1. The data

- Clean recordings start 2026-11-09 10:17 UTC. 5,951 markets settled since; 4,640 had a trusted
  recording (5m 3,346 · 15m 1,071 · 1h 223).
- A two-sided quote existed at the 5% checkpoint for only 604 of 3,346 five-minute markets, and at
  10% for 1,741 — the bot learned about each market 20–45 s after it opened (see D37 for the fix).
- Look-ahead self-check on real markets: no feature changed when the future was scrambled.
- Kraken perpetual candles: all fetches succeeded from the server.

## 2. Baselines — "just follow the price" (all clean data)

| Window | At | n | Right (95% CI) | Paid | EV per contract (95% CI) |
|---|---|---|---|---|---|
| 5m | 5% | 604 | 61.3% (56.4–65.9) | 64.2¢ | −6.1¢ (−10.6…−1.5) |
| 5m | 10% | 1,741 | 65.0% (61.7–68.3) | 67.3¢ | −5.2¢ (−8.3…−2.1) |
| 5m | 25% | 3,345 | 71.4% (69.3–73.5) | 72.9¢ | −4.1¢ (−6.2…−2.0) |
| 5m | 50% | 3,264 | 80.4% (78.5–82.2) | 81.8¢ | −3.5¢ (−5.1…−1.9) |
| 15m | 10% | 1,071 | 66.0% (61.8–70.1) | 65.5¢ | −2.5¢ (−6.6…+1.7) |
| 15m | 50% | 1,057 | 78.4% (74.9–81.6) | 80.7¢ | −4.5¢ (−7.5…−1.4) |
| 1h | 10% | 223 | 58.7% (49.0–67.4) | 68.9¢ | −13.1¢ (−22.2…−3.9) |
| 1h | 50% | 221 | 81.4% (73.5–88.1) | 80.2¢ | −1.0¢ (−8.1…+6.1) |

Reading: the favourite wins about as often as it costs, so buying it loses roughly the fee plus
slippage (2.5–3.5¢). The existing model's side and the pure "distance" side do the same or slightly
worse at every checkpoint (run pages, "baselines"). Early 1h prices are quoted with a wide spread,
which is why following them costs so much.

## 3. How fast Polymarket follows spot

Correlation of one-second changes, all clean data: on 5m and 15m markets 93% of the response happens
within 1 second and 97% within 2; on 1h markets 71% within 1 second and 94% within 10. At this
resolution there is no lag to trade. (Published figure for Polymarket vs Binance: a median 347 ms.)

## 4. Features — what adds information beyond the price

92 features measured on the oldest 70% (9,672 rows). After correcting for the number tried:

- **Passed the screen (9):** `ci_ema_dist50`, `ci_ema9_21`, `ci_vwap_dist`, `ci_di_diff`, `ci_rsi14`,
  `ci_obv_slope`, `ci_mfi14`, `ci_roc15`, `ci_ema_dist21`. They are nine views of one thing — the
  trend over the last 15–60 minutes — and all point the same way: **after a rally, UP was priced
  higher than it happened** (top fifth of each feature, about 1,935 rows: UP happened 6–9 points
  less often than the price said, e.g. 57% against 64% for `ci_ema_dist50`; the bottom fifth was
  priced correctly; the printed ±2-point intervals are too narrow because rows share outcomes).
  This is one effect, measured over two days in which BTC fell from about $75.7k to $71.4k.
- **It did not hold up.** Out of sample on the newest day the logistic model built on them was worse
  than the price (log-loss gain −34 ×1e-4, CI −144…+76). Verdict: **UNPROVEN** — plausibly "rallies
  failed in a falling week", not a rule.
- **Added nothing:** every order-flow and book feature on Polymarket and on spot, every lead-lag
  feature (spot vs the settlement average, BTC leading the others, perpetual futures), position in
  the window, volatility state, streaks, the custom scores (price lag, pressure, cross-venue
  agreement, exhaustion, sibling gap, boundary flow). The full ranked list of all 92 is on the run page.
- **UNPROVEN whatever they show:** hour of day, day of week, US session (need 4–8 weeks), and
  everything on 1h windows (223 markets).

## 5. Combined models (final slice, 4,000 rows)

Chosen walk-forward: **price only**. No model's walk-forward gain was clearly above zero.

| Model | Log-loss gain vs price-only ×1e-4 (95% CI) |
|---|---|
| Price only (calibrated) | 0 |
| Logistic on the 9 survivors | −34.2 (−144.4…+75.9) |
| Boosted trees, all features | +20.5 (−23.9…+65.0) |
| Average of the two | +3.1 (−67.4…+73.6) |

Every interval includes zero: no model can be told apart from the price. (Log-loss is the honest
score for a probability; lower is better. The models' hit rates differ by less than one point.)

## 6. Call rules (final slice, 1.15 days, 600 rules)

269 rules made at least 30 calls. **0 passed the gate. 0 profitable, 264 cannot be told from
break-even, 5 lose money.**

- **Best for win rate (≥ 300 calls):** call when the side is at least 80% likely, by half-way:
  751 calls (651 a day), **right 90.7%** (95% CI 87.7–93.0), paid 90.6¢, break-even 92.3%,
  **EV −1.6¢ per contract** (CI −4.3…+1.2) → break-even at best. Right nine times in ten at 91¢
  does not make money.
- **Calling while cheap (≤ 65¢):** at least 60% likely and no more than 65¢: 266 calls, right 66.2%
  (CI 59–72), paid 63.0¢, EV −0.1¢ (CI −6.9…+6.8) → break-even, UNPROVEN (under 300 calls). Using
  the raw price as the model gives the same picture (316 calls, 67.1% at 63.5¢, EV +0.4¢, CI −5.9…+6.7).
- **Cheap and confident (≥ 65% likely at ≤ 65¢, or anything at ≤ 55¢):** 0 to 34 calls. The model
  almost never disagrees with a cheap price, because it is the price.
- The "best" rows above were picked from 600 by looking at this slice, so their intervals are
  optimistic. They are descriptions, not candidates.

Nothing goes to paper from this run.

## 7. What would change the answer

1. **More days.** 3.6 days cannot separate a 1–2¢ effect from zero; the trend effect in §4 needs
   several weeks covering rising and falling markets. The job re-runs nightly.
2. **Seeing the first 30 seconds.** Most 5-minute markets had no quote in the dataset before 10% of
   the window (D37 loads each market before it opens).
3. **Spot order-book depth.** The recorder keeps no sizes, so spot order-flow imbalance — the feature
   with the strongest published evidence — could not be tested. That is a recorder change, not a purchase.
4. **Paid data: not recommended.** No measured gap points at data we could buy. The one public study
   of this exact trade, with millisecond Binance data, also found no edge over Polymarket's own price.

## 8. Known limits of these numbers

- The price to beat is taken as known at the checkpoint. UNVERIFIED how many seconds after the open
  the venue publishes it; this matters only for the 5% checkpoint on 5-minute windows (15 s in).
- Spot samples are assumed complete at their second; an error here could be up to one second.
- Fills are assumed at the quote the features saw plus 1¢; the "filled one second later" column on the
  run page is the stricter view and changes no verdict.
- Fee tier: priced at Θ = 0.095. UNVERIFIED which tier the account is on.
