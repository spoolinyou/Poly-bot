# Entry study — buy now vs. wait for a better price (BACKTEST, 2026-11-26)

Tool: `python -m ticklock.research.sweep --cache markets.pkl --entry-study` · raw: `entry-study-2026-11-26.json`

**Data:** 5,982 settled BTC/ETH/SOL/XRP Up/Down windows (5m, 15m, 1h), 2026-11-23 04:00 → 2026-11-26
21:40 UTC, from the venue's 1-minute price backfill (no depth). Purged walk-forward: 4,756 development,
1,188 untouched holdout. 20 entry policies were tried on development data: buy now; wait 1–8¢ below the ask
for 1, 3 or 10 minutes; buy only at or under a 75–90¢ cap. Each strategy's best policy was scored once on
the holdout. A resting buy fills only when the ask trades **through** the limit by 1¢, at the limit price.
Fees and slippage are included, and each trade risks $5. Patient fills were charged the taker fee in this
run (makers actually pay none), which is conservative but immaterial at 8 fills.

## Holdout

| Strategy | Entry | Calls | Filled | Win rate (95% CI) | Return per $ staked (95% CI) | Missed calls that would have won |
|---|---|---|---|---|---|---|
| called_edge | buy now | 574 | 574 (100%) | 61.1% (57.1–65.1) | **−23.4¢** (−28.6 to −18.3) | — |
| late_window | buy now | 133 | 133 (100%) | 69.2% (60.9–76.4) | **−17.6¢** (−26.5 to −8.8) | — |
| late_window | best wait: 1¢ below, 3 min | 412 | **8 (2%)** | 62.5% (30.6–86.3) | −21.8¢ (−65.3 to +11.8) | **95%** of 404 |
| locked_only | buy now | 35 | 35 (100%) | 100% (90.1–100) | **+11.1¢** (+2.2 to +25.1) | — |

For called_edge and locked_only, buying now beat every waiting policy on development data.

## What it means
- **Waiting for a dip loses the winners.** Calls that came back down to a lower price were mostly the ones
  going wrong. The calls that never dipped won 95% of the time, and waiting skipped them. This is adverse
  selection, and it's why "it often draws down after the call" doesn't turn into profit.
- **Keep `entry.mode = take`.** The patient mode stays available for paper experiments only.
- Buying at the call keeps losing for CALLED-level entries (−23¢ and −18¢ per $). LOCKED-only is positive
  again (+11¢ per $, n = 35, 35/35 wins), consistent with the 2026-11-13 sweep, but the sample is still small.
  Its break-even win rate at a ~94¢ average entry is about 94%.

## Caveats
1-minute prices hide intra-minute dips, so real fill rates for resting orders would be somewhat higher. But
the missed calls' 95% win rate shows the dips that do happen favour losing calls. About 3.5 days, one regime.
