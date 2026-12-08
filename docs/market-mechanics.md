# Market mechanics — Polymarket US crypto Up/Down

Every fact below was checked on the date shown, against the official docs
(docs.polymarket.us) and/or live API responses. Live responses are saved as test
fixtures in `backend/tests/fixtures/venue/`. Anything not verified is marked
**UNVERIFIED** and handled as a setting or blocked in code so a wrong guess can't
lose money.

Status key: ✅ verified · ⚠️ verified but differs from the build prompt · ❓ UNVERIFIED

## 1. What is listed

| Item | Finding | Status | Source (checked) |
|---|---|---|---|
| Up/Down coins | BTC, ETH, SOL, XRP | ⚠️ prompt said "BTC only" | Live `GET /v1/markets?categories=crypto&closed=false` (2026-10-27, 2026-11-02) |
| Up/Down windows | 5m, 15m, 1h, 1d (one open market per coin and window at a time) | ⚠️ prompt said 5m unverified | Same live call; 16 open Up/Down markets on 2026-11-02 |
| Docs vs reality | Crypto FAQ still says "listed in preprod, roll out to production as announced"; production already lists them | ⚠️ | [Crypto FAQs](https://docs.polymarket.us/faqs/crypto-faqs) (2026-11-02) |
| Other families | Above/Below, Price Range and One-Touch ladders (BTC/ETH/SOL/XRP); gold and silver Up/Down since 2026-10-22 | ✅ (recorded, not traded) | [Changelog](https://docs.polymarket.us/changelog) |
| Market lifecycle | 15m windows listed ~12 h ahead, open for trading ~90 s before start, last trade at window end; expiry 30 min after settlement instant | ✅ docs | [Crypto Schema](https://docs.polymarket.us/trader-guide/crypto-schema) |
| Maintenance | Windows overlapping scheduled maintenance aren't listed; extra maintenance windows are announced in the changelog | ✅ | Crypto FAQ, Changelog |

## 2. Resolution rule (coded exactly — `backend/ticklock/venue/rules.py`)

Rules text template (every live market on 2026-10-27 and 2026-11-02 matched it):

> This market will settle to Up if the Bitcoin price at 6:00AM ET … is greater than or
> equal to the price at 5:45AM ET … Outcome sourced from CF Benchmarks' Bitcoin
> Real-Time Index (BRTI) … in the last minute before each of those two times, 60 BRTI
> prices are collected. The official value for that time is the simple average of these
> prices, rounded to the nearest 2 decimal places …

| Item | Finding | Status |
|---|---|---|
| Index | CF Benchmarks RTI: BRTI (BTC), ETHUSD_RTI, SOLUSD_RTI, XRPUSD_RTI — **not Chainlink** for US markets | ⚠️ resolves the prompt's conflict |
| Statistic | Open and close values = simple average of the 60 one-second index prints in the minute before each boundary, rounded to N decimals | ✅ text + empirical |
| Decimals | BTC 2, ETH 2, SOL 4, XRP 5 (`assetPriceTerms.priceDecimals`) | ✅ |
| Ties | Close = open settles **Up** | ✅ text ("greater than or equal to") |
| Window convention | `[T−60 s, T)`. **Empirical, 2026-11-02, 24/24 stamps:** each stamped `priceToBeat` / `settlementPrice` equals the venue's 1 s index value at second `T−1` | ✅ (`tests/test_settlement_convention.py`) |
| Changelog wording | Sept 21 changelog says "from 59 seconds before … up to and including" — contradicts FAQ/Schema; empirical data supports the FAQ | ⚠️ setting `settlement_convention`, self-checked live |
| Unknown/changed text | → NO-TRADE for that market + alert | ✅ in code |

## 3. Price to beat and the index feed

| Item | Finding | Status |
|---|---|---|
| Price-to-beat field | `assetPriceTerms.priceToBeat` (Retail); stamped a few seconds after the window opens | ✅ live |
| Index feed | `GET /v1/asset-prices/history?assets=crypto:btc&…&bucket=ASSET_PRICE_BUCKET_1S` — public, ≤ 3600 candles per call, ≤ 10 assets per call | ✅ live |
| **What the 1 s value is** | For crypto, each 1 s "candle" (open = close, `tickCount` = 60) is already the **rolling 60-second average** of the RTI — the settlement statistic itself. The Asset Prices doc's recipe "average 60 one-second closes" doesn't reproduce the stamps (off by ~$24 on BTC); reading the single value at T−1 reproduces all 24 | ⚠️ doc is wrong/outdated; code follows the data |
| Freshness | Newest 1 s value is 0.1–0.9 s old when fetched (2026-10-27 test from the build machine) | ✅; measured again on the server |
| Raw RTI | Not served live. TickLock reconstructs it from constituent exchanges (Coinbase, Kraken, Bitstamp, Gemini, Crypto.com) + a fitted basis, and tracks the error | ✅ design (`model/rawindex.py`) |
| Early open value | The open value is visible in the 1 s feed ~0.5 s after the window starts, before the stamp appears | ✅ used as "observed" open |

## 4. Fees and incentives

| Item | Finding | Status | Source |
|---|---|---|---|
| Formula | fee = Θ × C × p × (1 − p) | ✅ | [Fee Schedule](https://docs.polymarket.us/fees) (2026-11-02) |
| Taker Θ | **Tiered since 2026-11-11 1:00 PM ET** by trailing-30-day taker volume: **0.095** below $10k, 0.085 below $50k, 0.075 below $250k, 0.0695 from $250k. New accounts pay 0.0695 for their first 7 days. The public market list now shows `feeCoefficient: 0.095` on every open Up/Down market (16 of 16, 2026-11-12). Before: flat 0.0695 from 2026-10-19 | ⚠️ changed; a small account pays 2.4¢ per contract at 50¢ instead of 1.7¢. UNVERIFIED which tier this account is on (the signed API would say) — research prices everything at 0.095 | [Fee Schedule](https://docs.polymarket.us/fees) (2026-11-12) + live `GET /v1/markets?categories=crypto&closed=false` |
| Maker rebate | Tiered by prior-month maker volume: Tier 1 (< $10M) **none**; Tier 2 −0.0035 … Tier 4 −0.0104. The flat −0.0125 ended 2026-10-19; crypto's extra 17% weekly maker rebate ended 2026-10-15 | ⚠️ prompt said −0.0125 | Changelog 2026-10-12 |
| Taker rebate | None below $250k of trailing-30-day taker volume (3% to 30% above) | ✅ | Fee schedule (2026-11-12) |
| Rounding | Each fill rounded to the cent (banker's rounding); order total ≤ rounding of the cumulative exact fee. Small fills can round to $0 — TickLock never splits orders to exploit this | ✅ | Fee schedule |
| Runtime | Fees read per market at runtime; never hardcoded. A missing coefficient falls back to the highest tier, 0.095 (was 0.0695 until 2026-11-12), so a gap can only make a trade look worse | ✅ in code | |
| Liquidity incentives | Programs exist (`GET /v1/incentives`, Max Spread rules); whether any cover Up/Down markets | ❓ UNVERIFIED — checked after deploy with the API key; strategies ignore rewards until verified | [Liquidity Incentive Program](https://docs.polymarket.us/incentives/liquidity) |

## 5. Trading mechanics

| Item | Finding | Status |
|---|---|---|
| Tick / price range | $0.01; prices $0.01–$0.99 | ✅ Crypto Schema + `orderPriceMinTickSize` |
| Minimum order | 0.01 contract (`minimumTradeQty`); fractional contracts allowed | ✅ |
| Position accountability | 25,000 contracts | ✅ Crypto Schema |
| Book model | One instrument per market (the YES/Up side). Buying NO = selling YES; the long and short sides share one book | ✅ [Orders & Trading](https://docs.polymarket.us/concepts/orders) |
| Order types | `ORDER_TYPE_LIMIT`, `ORDER_TYPE_MARKET` (TickLock sends LIMIT only) | ✅ OpenAPI |
| Time in force | DAY, GTC, GTD, IOC, FOK | ✅ |
| Post-only | `participateDontInitiate: true` | ✅ |
| Order flag | `manualOrderIndicator: MANUAL_ORDER_INDICATOR_AUTOMATIC` (TickLock always sets it) | ✅ |
| **Price of NO orders** | Docs: "the price always refers to the YES side" (→ to pay ≤ L for NO, send 1 − L). Not confirmed by behaviour: the 2026-11-03 preview echo (BUY_SHORT @ 0.57 → `SELL @ 0.57`) fits both readings, since BUY_SHORT is a SELL on the YES book either way and an echo may just repeat the input. The Engine now decides from post-only previews (resting control must pass, crossing control must be refused, then the NO order is refused like a crossing order → YES terms, or rests → NO terms), twice in a row | ❓ UNVERIFIED — live NO entries blocked. Live 2026-11-09 10:18 UTC: preview accepted all three post-only orders, including one that crosses, so **previews don't evaluate crossing** and can't settle this; needs another method (owner's call) |
| Preview | `POST /v1/order/preview` validates an order without placing it. Body is **wrapped**: `{"request": CreateOrderRequest}`; `POST /v1/orders` takes the same fields **flat**. A flat preview body answers HTTP 400 `{"code":3,"message":"Request is required"}` (live, 2026-11-03) | ✅ [Preview Order](https://docs.polymarket.us/api-reference/orders/preview-order), [Create Order](https://docs.polymarket.us/api-reference/orders/create-order) (2026-11-03) + live response |
| Cancel-all | `POST /v1/orders/open/cancel` with `{"slugs": []}` (all) or a slug filter | ✅ OpenAPI |
| Exchange cancel-on-disconnect | Execution reports carry `UNSOLICITED_CXL_REASON_CONNECTION_LOSS`, but the Retail API documents no heartbeat-cancel | ❓ UNVERIFIED — TickLock's own dead-man switch cancels all when its heartbeat stops |
| Latency stopgap | Orders not processed within 5 s are rejected with "Global Rate Limit Exceeded" (not a real rate limit) | ✅ [Rate Limits](https://docs.polymarket.us/api-reference/rate-limits) |

## 6. API, limits and streaming

| Item | Finding | Status |
|---|---|---|
| Hosts | Public `https://gateway.polymarket.us`; signed `https://api.polymarket.us` | ✅ |
| Auth | Ed25519 over `timestamp + METHOD + path` (no query string); headers `X-PM-Access-Key`, `X-PM-Timestamp` (ms), `X-PM-Signature`; ±30 s clock window | ✅ docs + official SDK `polymarket_us/auth.py` + RFC 8032 test |
| Rate limit | 25 requests/s per source IP and Cloudflare location, shared across endpoints (TickLock caps itself at 20/s) | ✅ |
| Markets WS | `wss://api.polymarket.us/v1/ws/markets` (API key): `MARKET_DATA` (book + stats), `MARKET_DATA_LITE`, `TRADE`; ≤ 100 markets per subscription; heartbeats | ✅ docs + SDK |
| Private WS | `/v1/ws/private`: `ORDER`, `ORDER_SNAPSHOT`, `POSITION`, `ACCOUNT_BALANCE`, `RFQ` | ✅ |
| Discovery | `GET /v1/markets?categories=crypto&closed=false`, 100 per page (~17 pages, ~3 s); identify Up/Down by `assetPriceTerms.marketType == ASSET_PRICE_MARKET_TYPE_UP_DOWN` — never by parsing slugs | ✅ live |
| Settlement | `status: MARKET_STATUS_RESOLVED` + `settlementPrice` stamped; `GET /v1/markets/{slug}/settlement`; usually within a minute of the close | ✅ live |
| History (backfill) | Settled windows: `GET /v1/markets?categories=crypto&closed=true&endDateMin=…`. Market prices: `GET /v1/price-history?symbol=<slug>&timestamp.startTimestamp=…&timestamp.endTimestamp=…&fidelity=1` (~1-minute points, ≤ 24 h ranges). Index: 1 s for an hour per call, 1 m for 60 h | ✅ live 2026-11-02 |
| Withdrawals via API | None in the Retail API reference | ✅ (TickLock's client couldn't call one anyway) |

## 7. Data sources TickLock may use from a US server

| Source | Reachable from US IP | Used | Why |
|---|---|---|---|
| Polymarket US gateway + API | ✅ | ✅ | The venue |
| Coinbase, Kraken, Bitstamp, Gemini, Crypto.com WS | ✅ (2026-11-02) | ✅ | RTI constituents, US-accessible |
| Binance.US WS (port 9443) | blocked by the build sandbox proxy | optional | Re-checked from AWS after deploy |
| Binance.com | ❌ HTTP 451 | never | Geo-blocked; no workarounds |
| Bybit | ❌ HTTP 403 | never | Geo-blocked |
| OKX, Deribit | reachable | off by default | Their terms restrict US persons |
| Polymarket international | reference only | no | Restricts US users; different rules (Chainlink) |
| Kalshi | — | off | Cross-venue off by default; rules must match exactly |

## 8. Prompt claims vs findings

| Prompt claim (Oct 27) | Finding |
|---|---|
| US 15-min BTC only coin | ETH, SOL, XRP also listed; 5m, 15m, 1h, 1d windows |
| US resolution: BRTI 60-obs average vs Chainlink (conflicting) | BRTI family, 60-sample last-minute average, ties Up. Chainlink is international/metals only |
| US taker Θ = 0.06, maker −0.0125 | Θ = 0.0695 since 2026-10-19; maker rebate 0 at our volume tier |
| International rules (Chainlink, Binance candle) | Reference only; not traded |

## Index publication timing (measured 2026-11-09 from the server, us-east-1)
- `GET /v1/asset-prices/history` (1S buckets) serves the candle stamped `T` about 0.1–0.6 s after
  `T` begins (first seen 856–254 ms before `T+1`, 4 runs × 30 s, 250 ms polls); 0 of 118 candles
  changed after first being served. So a 1 s candle is final when it appears, and the feed's 1 s
  cadence + 500 ms stale rule has ~0.5 s of real headroom. ✅ measured (health checks 42560242008,
  42560541826, 42562269344, 42562519187)

## Free derivatives data reachable without a key (checked 2026-11-12 from the build machine)
- Kraken Futures public API: `GET https://futures.kraken.com/api/charts/v1/trade/PF_XBTUSD/1m?from=&to=`
  returns 1,440 one-minute perpetual candles per day (also `PF_ETHUSD`, `PF_SOLUSD`, `PF_XRPUSD`);
  `/derivatives/api/v3/tickers/<symbol>` returns mark price, funding rate and open interest.
  ✅ answered HTTP 200. Whether the server can reach it is recorded by every edge research run
  ("Kraken perpetual candles: n of m fetches ok").
- Coinbase Advanced Trade `GET /api/v3/brokerage/market/products?product_type=FUTURE` ✅ HTTP 200
  (US-listed futures; not used yet).
- Hyperliquid, Deribit, OKX, dYdX public endpoints answered too, but their terms restrict US persons
  or the venue is offshore: not used (same policy as section 7).

## Upcoming windows (checked 2026-11-13, live)
- The venue lists Up/Down windows hours ahead (about a day of 5m/15m/1h windows) with
  `status: MARKET_STATUS_CLOSED`, `ep3Status: CLOSED`, `closed: true` and no `priceToBeat`, until the
  window opens. They are returned by `GET /v1/markets?categories=crypto&closed=true&endDateMin=…&endDateMax=…`
  (`endDate` is 30 min after the window ends) and by `GET /v1/market/slug/{slug}`. ✅ live
- At the open the market is listed by `closed=false` with `MARKET_STATUS_OPEN` (observed 12.5 s after
  a 07:15 open, with `priceToBeat` already stamped). How many seconds after the start the status
  flips is not measured precisely; the Engine checks every ~2 s and trades only once it reads OPEN.

## Resting (maker) orders — added 2026-11-26, fees verified 2026-11-26
- Time in force GOOD_TILL_DATE with `goodTillTime`, and post-only (`participateDontInitiate`),
  per the order docs (table above). Used by patient entries (DECISIONS D46).
- ✅ **Maker fee:** standard (non-combo) maker fills pay **no fee**; makers earn a rebate by
  30-day maker volume and Tier 1 (< $10M) is 0%. Source: https://docs.polymarket.us/fees
  ("Effective exchange-wide from 09:45 PM ET, Wednesday, November 25, 2026"), read 2026-11-26.
  Combo maker fills do pay a fee (0.03 × C × p × (1 − p)); we don't trade combos.
- ✅ **Taker fee (API):** all API taker trades use Θ = 0.0695 (the app/web tiers 0.11 → 0.0695 don't
  apply to API orders). A 70% API taker *rebate* runs 2026-11-21 → 2026-12-31; the Engine and
  backtests ignore it (conservative) and keep charging the full fee.

## Taker fee for API orders (checked 2026-11-26, docs.polymarket.us/fees, effective 2026-11-25 21:45 ET)
- "A flat taker fee coefficient of 0.0695 applies to all API taker trades, with no minimum volume
  requirement." App/web tiers by trailing-30-day taker volume: 0.11 / 0.10 / 0.09 / 0.0695.
- 70% of API taker fees on straight trades rebated, 2026-11-21 → 2026-12-31 (may be extended).
- Standard maker fills: no fee; maker rebate Tier 1 (< $10M) 0%.
- TickLock reads each market's `feeCoefficient` at runtime; research prices at 0.095 (overstates cost
  for API orders by ~0.6¢ at 50¢, never understates). ✅ docs; the live market list's coefficient after
  this change is to be re-read by the next health check.


## Selling before resolution — SquawkBot exits (checked 2026-11-30)

Pages read 2026-11-30: [Orders & Trading](https://docs.polymarket.us/concepts/orders),
[Create Order](https://docs.polymarket.us/api-reference/orders/create-order),
[Close Position](https://docs.polymarket.us/api-reference/orders/close-position-order),
[Sell early](https://docs.polymarket.us/learn/trading/basics/sell-early),
[Buying Yes vs selling No](https://docs.polymarket.us/learn/trading/basics/buying-yes-vs-selling-no),
[Collateral and margin](https://docs.polymarket.us/market-structure/collateral-and-margin),
[Positions](https://docs.polymarket.us/api-reference/portfolio/get-user-positions),
[Fee Schedule](https://docs.polymarket.us/fees), [Contract settlement](https://docs.polymarket.us/learn/markets/contract-settlement),
[Order management](https://docs.polymarket.us/trader-guide/order-management). No signed account is available to the build,
so nothing below was confirmed by an order; the public market list was read live.

| Question | Finding | Status |
|---|---|---|
| (a) Sell a held UP (YES) position early | "You can close your position at any time" (Sell early). Intent `ORDER_INTENT_SELL_LONG` = "Sell YES contracts" (Create Order enum). Price is in YES terms ("the price always refers to the YES side", Orders) | ✅ docs · ❓ not confirmed by a live order |
| (a) Exit a held DOWN (NO) position | **The docs disagree.** Create Order enum: `ORDER_INTENT_SELL_SHORT` = "Sell NO contracts". Orders page: "Close a losing NO position — Buy YES back"; Collateral: "reduce or close a short … by buying back the yes contracts you sold" (→ `BUY_LONG`). Which one closes the position, and whether a SELL_SHORT price is YES or NO terms (the open NO-side question in §5), is not stated | ❓ **UNVERIFIED** |
| (a) Selling more than held | Not stated. Collateral: "Shorting lets you take the opposite side of a market by selling a yes contract without owning it" with $1.00 margin per contract → an oversized SELL_LONG plausibly opens a short (flips the position). No reduce-only flag is documented | ❓ UNVERIFIED — SquawkBot never sends a sell above the held quantity (hard rule) |
| (a) Close-position endpoint | `POST /v1/order/close-position`: "This will sell all contracts held in the specified market"; fields `marketSlug`, `slippageTolerance` ("for market orders"), no price, quantity or time in force | ✅ docs — never used: no limit price (limit-only rule) |
| (a) Position sign | `GET /v1/portfolio/positions` → `netPositionDecimal` ("Net position quantity as a decimal string"), `qtyBoughtDecimal`, `qtySoldDecimal`; the sign of a NO/short position is not documented | ❓ UNVERIFIED |
| (b) Fee on selling | Same taker formula: Fee Schedule "Example 3: Sell 100 contracts at $0.30 … Seller (taker): 0.0695 × 100 × 0.30 × 0.70". API taker Θ = 0.0695 ("no matter your recent volume"); maker fills no fee (effective 2026-11-25 21:45 ET); "Fees are only charged when a trade executes" | ✅ docs |
| (b) Fee on settlement | None stated: "Winning contracts settle at $1.00 … Losing contracts settle at $0.00" (Contract settlement); "payout $1.00 per contract" (Crypto Schema) | ✅ docs (no fee mentioned) |
| (c) Resting GTD sell | `TIME_IN_FORCE_GOOD_TILL_DATE` + `goodTillTime` and post-only `participateDontInitiate` are on Create Order with no restriction by intent; no limit on `goodTillTime` stated | ✅ docs (no restriction stated) · ❓ not confirmed by a live order |
| Live fee coefficient | Live `GET /v1/markets?categories=crypto&closed=false` (2026-11-30): **16 of 16** open Up/Down markets list `feeCoefficient: 0.11` (the app Tier 1 rate since 2026-11-25), `minimumTradeQty: 0.01`, tick 0.01 | ✅ live. Note: 0.11 is above the 0.095 fallback, so 0.095 is no longer the worst case (DECISIONS D68) |

**Consequence (hard rule):** `LIVE_EXITS_ENABLED = False` in `backend/ticklock/hard_rules.py`. While it is
False no SquawkBot strategy can reach live (API, nightly gate and Engine all refuse; tests in
`tests/test_hard_rules.py`). SquawkBot stops and take-profits run in paper only. To lift it: confirm with
one small live order per direction (UP sell via SELL_LONG; DOWN exit via SELL_SHORT *or* BUY_LONG, plus its
price terms) that the position closes and never flips, then change the constant with a DECISION and tests.

## Settlement records and the crypto listing (checked 2026-12-08, live)
- `GET /v1/markets?…&closed=true` is ordered by market id (listing order), not by end time. ✅ live
- Since 2026-12-06 the crypto category also lists `ASSET_PRICE_MARKET_TYPE_RANGE`, `…_ABOVE_BELOW`
  (hourly, daily, weekly) and `…_ONE_TOUCH` markets: ~100 per coin and hour, listed up to 2 days ahead.
  2026-12-06 12:00 → 12-08 12:00: 24,740 crypto markets, 4,137 of them Up/Down. ✅ live
- A resolved Up/Down market has `endDate` ≈ 10–31 s after its window end (30 min after while pre-listed),
  `status: MARKET_STATUS_RESOLVED`, `outcomes` `["Yes","No"]` and `outcomePrices` `["1","0"]` (Up paid) or
  `["0","1"]` (Down paid). The payout agreed with settlement ≥ price to beat on all 3,157 windows that had
  both, and each price to beat equalled the previous window's settlement (3,141/3,141). ✅ live
- 151 windows (window ends 2026-12-06 22:50 → 12-07 01:00 UTC; 107 × 5 m, 36 × 15 m, 8 × 1 h, all coins)
  were resolved with a settlement but `priceToBeat: null` (also from `GET /v1/market/slug/{slug}`); their
  payout matches settlement vs the previous window's settlement 151/151. ✅ live. The Engine grades from
  the payout (DECISIONS D74).
- `GET /v1/markets/{slug}/settlement` answered `{"settlement": 0}` for a window that paid Down: it is the
  Yes side's payout, not the index value. ✅ live (one market; not used for grading)
