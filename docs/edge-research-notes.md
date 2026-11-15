# Edge research — what to test and why (Phase 0, 2026-11-12)

One page of reading before building. "Checked" = I read the abstract or the official page on
2026-11-12; nothing here is a result of ours. Blog and press claims are labelled **unverified**.

## 1. Venue rules that bound everything (official docs, checked 2026-11-12)

- **Resolution.** Up/Down settles UP when the close value ≥ the open value; each value is the simple
  average of the 60 one-second CF Benchmarks index prints in `[T − 60 s, T)`; ties settle UP.
  [Crypto FAQs](https://docs.polymarket.us/faqs/crypto-faqs). Consequence: the number that settles the
  market is a 60-second average, so it trails the spot price by about 30 s — a mechanical lead that
  everyone can compute.
- **Fees changed on 2026-11-11 (1:00 PM ET).** Taker fee = Θ × contracts × p × (1 − p), and Θ is now
  tiered by trailing-30-day taker volume: **0.095 below $10,000**, 0.085, 0.075, and 0.0695 only from
  $250,000. New accounts get 0.0695 for their first 7 days. [Fee Schedule](https://docs.polymarket.us/fees).
  Live check the same day: the public market list reports `feeCoefficient: 0.095` on all 16 open
  Up/Down markets. At 50¢ that is 2.4¢ per contract instead of 1.7¢. Every profit figure in the edge
  research uses 0.095 and shows 0.0695 beside it.

## 2. What published work says

| Topic | Source | What it found | Use for us |
|---|---|---|---|
| Order-flow imbalance (OFI) | Cont, Kukanov, Stoikov, [arXiv:1011.6402](https://arxiv.org/abs/1011.6402) (2010) | Over short intervals price changes are driven mainly by the imbalance of supply and demand at the best bid and ask; linear, slope inversely proportional to depth; trade volume alone is noisier | Test OFI on the Polymarket book; normalise by depth |
| Multi-level OFI | Xu, Gould, Howison, [arXiv:1907.06230](https://arxiv.org/abs/1907.06230) (2019) | Each extra book level improved the out-of-sample fit to *contemporaneous* price change (6 Nasdaq stocks) | Test a 5-level version; expect it to explain, not necessarily predict |
| Integrated and lagged OFI | Cont, Cucuringu, Zhang, [arXiv:2112.13213](https://arxiv.org/abs/2112.13213) (2021) | Combining levels helps; lagged cross-asset OFI improves *forecasts* only at short horizons and decays fast | Measure decay at 5, 15 and 60 s; test BTC flow on ETH/SOL/XRP |
| Crypto book features | Bieganowski, Ślepaczuk, [arXiv:2602.00776](https://arxiv.org/abs/2602.00776) (2026) | On 1-second Binance futures data the same order-flow, spread and adverse-selection features matter across five coins, with stable shapes | Same feature family; boosted trees are a reasonable second model |
| Periodicity | Hansen, Kim, Kimbrough, [arXiv:2109.12142](https://arxiv.org/abs/2109.12142) (2021; J. Financial Econometrics 2024) | Volatility and volume patterns by day of week, hour of day and *within the hour*, linked to algorithmic trading and futures funding times | These are volatility and volume patterns, not direction. Test boundary flow, but expect it to help "when is it noisy", not "which way" |
| Spot vs futures lead | [arXiv:2506.08718](https://arxiv.org/abs/2506.08718) (2025) and the literature it reviews | Mixed: futures tend to lead overall, less clearly in volatile periods; older studies disagree by venue and period | Test a perpetual-futures lead, but the venues that lead (Binance, Bybit) are not reachable from a US server |
| **Polymarket vs spot, 15-minute BTC** | Young, "OpenMarket", [arXiv:2607.26245](https://arxiv.org/abs/2607.26245) (2026) | A walk-forward logistic model on 43 microstructure features **did not beat the probability implied by Polymarket's own book** out of sample and lost money after costs; Polymarket quotes reacted to large Binance moves after a median 347 ms | The closest published test to ours, and a null result. It is the prior to beat |
| Settlement manipulation | Dai, Jia, Yu, [arXiv:2606.31675](https://arxiv.org/abs/2606.31675) (2026) | On Polymarket's (international) 5-minute BTC contract, spot order flow spikes at settlement and reverses after; largely absent in 15-minute contracts | Different venue and settlement source, but a reason to distrust the last seconds of 5m windows and to keep calls early |
| Prediction market vs options | Portnaya, [arXiv:2606.19517](https://arxiv.org/abs/2606.19517) (2026) | Multi-hour threshold contracts sat 5–6 points away from option-implied values, mean-reverting over hours | Long-dated contracts, small sample; not our horizon |

**Unverified (blogs, press):** claims that Polymarket 15-minute prices trail Binance by 30–90 seconds,
and "latency arbitrage" write-ups. The only measured figure above is 347 ms. Treat a multi-second lag
in our data as a timestamp bug until shown otherwise (we had exactly that bug on 11-04 → 11-09).

## 3. Ideas worth testing, in order, and what would count as real

1. **Order flow on the Polymarket book and on spot** — strongest published evidence, but the evidence
   is for the next few seconds, not for an outcome minutes away. Real = adds information after the
   market price is accounted for, and still does 15–60 s later.
2. **Lead-lag** — the 60-second averaging gives a known lead of spot over the settlement index. Real =
   the Polymarket price has not already absorbed it (measure the delay in seconds).
3. **Position in the window** (distance from the price to beat in volatility units) — this is what the
   price already is; it is the baseline, not an edge.
4. **Time structure, volatility state, streaks, classic indicators** — published support is for
   volatility and volume, not direction. Expect nothing; test them so the list is complete.
5. **Derivatives** — funding and open interest move over hours; a 5–60 minute window is short for
   them. Free US-reachable source found: Kraken Futures public API (1-minute perpetual candles).

## 4. Honest expectation

Published out-of-sample accuracy for short-horizon direction is 55–60%, and the one public study of
this exact market found no edge over the market's own price. A result far above that here is a bug or
a leak until proven otherwise. Our data covers about three and a half clean days; anything that needs
weeks (hour of day, day of week, macro releases) will be marked UNPROVEN whatever it shows.
