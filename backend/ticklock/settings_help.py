"""Plain-English help for every runtime setting (shown on the Settings page).

One entry per leaf path of RuntimeSettings. tests/test_settings_help.py fails if a setting has no
entry, so a new setting can't ship unexplained. Each entry says what the setting is, what raising
it and lowering it does, its unit and which group it belongs to. Ranges and defaults come from
the schema itself (config_schema.RuntimeSettings).
"""

from __future__ import annotations

from typing import Any

GROUPS = {
    "calls": "How the bot makes a call",
    "risk": "Risk filters (no trade when conditions are bad)",
    "sizing": "How much to put on each trade",
    "limits": "Loss limits and exposure caps",
    "markets": "Which markets and coins",
    "exits": "Selling before settlement",
    "strategies": "Strategy fine-tuning",
    "promotion": "Strategy promotion",
    "members": "Members and plans",
    "ai": "AI helpers",
    "squawkbot": "SquawkBot (second bot: price + time-left entries, stop-loss exits)",
    "advanced": "Advanced / not used yet",
}

# unit: pct (shown ×100 with %), cents (shown ×100 with ¢), price (a contract price, shown ×100 with ¢), sigma,
# contracts, count, seconds, mmss (seconds shown as min:sec), ms, usd, ratio, text, list, bool
HELP: dict[str, dict[str, Any]] = {
    # ------------------------------------------------------------------ calls
    "thresholds.lean": {
        "group": "calls", "label": "LEAN at", "unit": "pct",
        "what": "Confidence at which a market shows LEAN (a bias toward UP or DOWN). Information only — the bot never trades a LEAN.",
        "higher": "Fewer LEAN labels; only clearer biases show.", "lower": "More markets show a lean earlier, with more of them wrong."},
    "thresholds.called": {
        "group": "calls", "label": "CALLED at", "unit": "pct",
        "what": "Confidence at which the bot makes a CALLED call. A CALLED call can be traded (at the smaller CALLED size) if the price leaves enough edge.",
        "higher": "Fewer, later calls that are right more often — but by then the price has usually moved, so less edge is left.",
        "lower": "Earlier calls at better prices, but more of them are wrong. Check the Calls page: accuracy must beat break-even."},
    "thresholds.called_exit": {
        "group": "calls", "label": "CALLED holds until", "unit": "pct",
        "what": "Once CALLED, the call stays CALLED until confidence drops below this (hysteresis), so it doesn't flicker on and off around the CALLED bar.",
        "higher": "Calls drop sooner when confidence wobbles.", "lower": "Calls stick even when confidence falls back. Must be ≤ CALLED at."},
    "thresholds.flip_confidence": {
        "group": "calls", "label": "Flip needs", "unit": "pct",
        "what": "Confidence the other side needs before a CALLED call reverses (FLIPPED). Never below CALLED at; at 75% (the default) a call flips as soon as the other side is called. Every flip counts as wrong in Today's calls.",
        "higher": "Fewer flips on wobbles; a call that really turns stays on the wrong side longer.", "lower": "No lower than CALLED at."},
    "thresholds.flip_hold_s": {
        "group": "calls", "label": "Flip must hold", "unit": "seconds",
        "what": "How long the other side must stay at or above 'Flip needs' before the call reverses. 0 (default) flips at once.",
        "higher": "Short wobbles no longer flip the call; a lasting reversal flips this much later.", "lower": "Flips at once (0)."},
    "thresholds.call_hold_s": {
        "group": "calls", "label": "First call must hold", "unit": "seconds",
        "what": "How long confidence must stay at or above CALLED at before the first call of a window is made. 0 (default) calls at once.",
        "higher": "Fewer shaky first calls, but they come later, when the price has usually moved.", "lower": "Calls at once (0)."},
    "thresholds.locked_confidence": {
        "group": "calls", "label": "LOCKED confidence", "unit": "pct",
        "what": "Confidence needed for a LOCKED (final) call. LOCKED also needs the index far enough from the price to beat (LOCKED distance). LOCKED calls never change and use full size.",
        "higher": "Fewer LOCKED calls, made later, right more often.", "lower": "More LOCKED calls; can't go below the hard floor in code."},
    "thresholds.locked_sigma": {
        "group": "calls", "label": "LOCKED distance (σ)", "unit": "sigma",
        "what": "How far the index must be from the price to beat, in standard deviations of the remaining move, before a call can LOCK.",
        "higher": "LOCK only when the outcome is very nearly decided.", "lower": "LOCK earlier, with more risk of a reversal; can't go below the hard floor."},
    "thresholds.min_edge": {
        "group": "calls", "label": "Minimum edge after fees", "unit": "cents",
        "what": "How much cheaper than the bot's fair value a side must be, after the taker fee, before the bot buys it. 0.02 = 2¢ per $1 contract.",
        "higher": "Fewer trades, each with more margin for error.", "lower": "More trades on thinner margins (more exposed to model error and slippage)."},
    "thresholds.calibration_shrink": {
        "group": "calls", "label": "Model weight vs market price", "unit": "ratio",
        "what": "When sizing a trade, the bot blends its probability with the market's price: 1.0 trusts the model fully, 0.5 averages them, 0 trusts the market fully (no edge, no size).",
        "higher": "Bigger sizes when the model disagrees with the market.", "lower": "Smaller, more cautious sizes — the market is often right."},
    "thresholds.called_size_fraction": {
        "group": "sizing", "label": "CALLED size vs LOCKED", "unit": "pct",
        "what": "CALLED trades use this share of the size a LOCKED trade would get, because CALLED calls can still flip.",
        "higher": "Bigger CALLED trades.", "lower": "Smaller CALLED trades; 0% means only LOCKED calls are traded."},
    # ------------------------------------------------------------------ strategies
    "strategy_params.favorite_min_price": {
        "group": "strategies", "label": "Called favourite: minimum price", "unit": "cents",
        "what": "The Called-favourite strategy buys the called side only when it costs at least this much. High prices win often and pay little: at 90¢ one loss cancels about nine wins.",
        "higher": "Fewer trades, higher win rate, smaller win each, bigger loss each.", "lower": "More trades at prices where the calls have lost money so far."},
    "strategy_params.early_edge_max_frac_elapsed": {
        "group": "strategies", "label": "Early value: latest entry", "unit": "pct",
        "what": "Early value only buys in the first part of the window — up to this share of the window gone (50% = first half).",
        "higher": "More chances to enter, but later entries pay prices that have already moved.",
        "lower": "Only very early entries: best prices, least information."},
    "strategy_params.early_edge_min_confidence": {
        "group": "strategies", "label": "Early value: minimum confidence", "unit": "pct",
        "what": "How sure the model must be (probability of the side it picks) before Early value buys.",
        "higher": "Fewer early trades, right more often.", "lower": "More early trades, wrong more often — check the Calls page for accuracy at 10–50% of the window."},
    "strategy_params.early_edge_min_edge": {
        "group": "strategies", "label": "Early value: minimum edge", "unit": "cents",
        "what": "How much cheaper than fair value the side must be, after fees, for Early value to buy. Can't go below the hard floor.",
        "higher": "Fewer trades with more margin for model error.", "lower": "More trades on thinner margins."},
    "strategy_params.late_window_max_frac_left": {
        "group": "strategies", "label": "Late window: entry zone", "unit": "pct",
        "what": "Late-window mispricing only enters when at most this share of the window is left (33% = last third).",
        "higher": "Enter earlier in the window.", "lower": "Only the very end of the window."},
    "strategy_params.feed_lag_min_lead": {
        "group": "strategies", "label": "Spot leads index: minimum lead", "unit": "pct",
        "what": "How far the spot-based fair value must be ahead of the index-only fair value (in probability) before this strategy enters.",
        "higher": "Only big, clear leads.", "lower": "Act on smaller leads (more noise)."},
    "strategy_params.feed_lag_min_book_age_ms": {
        "group": "strategies", "label": "Spot leads index: stale-book time", "unit": "count",
        "what": "Milliseconds the order book must have gone unchanged (it hasn't caught up yet) before this strategy enters.",
        "higher": "Only books that are clearly stale.", "lower": "Act on fresher books (less likely to be behind)."},
    "strategy_params.cross_window_min_gap": {
        "group": "strategies", "label": "Cross-window: minimum gap", "unit": "pct",
        "what": "How much cheaper (in probability) a side must be than in sibling windows that end at the same time.",
        "higher": "Only large inconsistencies.", "lower": "Act on small inconsistencies (more noise)."},
    # ------------------------------------------------------------------ risk filters
    "thresholds.max_spread": {
        "group": "risk", "label": "Maximum spread", "unit": "cents",
        "what": "If the gap between the best bid and best ask is wider than this, the market is NO-TRADE: RISK (prices are unreliable and costly to cross).",
        "higher": "Trade in wider, more expensive books.", "lower": "Only trade tight books."},
    "thresholds.min_book_depth": {
        "group": "risk", "label": "Minimum book depth", "unit": "contracts",
        "what": "Contracts on the best 5 levels of both sides combined. Thinner books are NO-TRADE: RISK (easy to move, easy to spoof). Size that has rested under 1.5 s, or sits at a price where size just vanished, is not counted: if what is left is below this number, trading is blocked as spoof-like liquidity. The call is still made and graded.",
        "higher": "Only trade deep books.", "lower": "Allow thin books (more slippage, more manipulation risk)."},
    "thresholds.vol_spike_ratio": {
        "group": "risk", "label": "Volatility spike ratio", "unit": "ratio",
        "what": "If recent volatility is this many times its normal level, the coin's markets are NO-TRADE: RISK until it calms down.",
        "higher": "Keep trading through bigger spikes.", "lower": "Stand aside sooner when prices start jumping."},
    "thresholds.chop_crossings": {
        "group": "risk", "label": "Chop: crossings in 5 min", "unit": "count",
        "what": "If the index crossed the price to beat this many times in 5 minutes, the market is NO-TRADE: RISK — the outcome is a coin flip around the line.",
        "higher": "Tolerate more back-and-forth.", "lower": "Stand aside sooner when the price hugs the line."},
    "macro_events": {
        "group": "risk", "label": "Scheduled macro events", "unit": "list",
        "what": "Known market-moving events (e.g. FOMC). No new trades from 'minutes before' to 'minutes after' each event time (UTC).",
        "higher": "", "lower": ""},
    # ------------------------------------------------------------------ sizing
    "sizing.preset": {
        "group": "sizing", "label": "Risk preset", "unit": "text",
        "what": "Conservative, balanced or aggressive set the risk per trade and Kelly fraction together; custom lets you set both.",
        "higher": "", "lower": ""},
    "sizing.custom_risk": {
        "group": "sizing", "label": "Custom: risk per trade", "unit": "pct",
        "what": "With the custom preset: the most of the balance one trade can risk. Capped by a hard limit in code.",
        "higher": "Bigger trades, bigger swings.", "lower": "Smaller trades."},
    "sizing.custom_kelly": {
        "group": "sizing", "label": "Custom: Kelly fraction", "unit": "ratio",
        "what": "With the custom preset: the share of the full Kelly bet to use. Full Kelly maximises growth only if the edge estimate is exactly right — fractions protect against overconfidence.",
        "higher": "Bets closer to full Kelly (fragile if the model is off).", "lower": "Smaller, safer bets."},
    # ------------------------------------------------------------------ limits
    "limits.daily_loss": {"group": "limits", "label": "Daily loss stop", "unit": "pct",
                          "what": "If today's losses reach this share of the start-of-day balance, trading pauses until the next UTC day.",
                          "higher": "Keep trading through a worse day.", "lower": "Stop sooner on a bad day."},
    "limits.weekly_loss": {"group": "limits", "label": "Weekly loss stop", "unit": "pct",
                           "what": "If this week's losses reach this share, trading pauses until you reset it from the Bot page.",
                           "higher": "Tolerate a worse week.", "lower": "Stop sooner on a bad week."},
    "limits.max_drawdown": {"group": "limits", "label": "Drawdown → paper only", "unit": "pct",
                            "what": "If the balance falls this far below its peak, live trading switches to paper only until you reset it.",
                            "higher": "Allow a deeper fall before stopping live trading.", "lower": "Stop live trading sooner."},
    "limits.per_coin": {"group": "limits", "label": "Max open per coin", "unit": "pct",
                        "what": "Most of the balance that can be in open positions on one coin.",
                        "higher": "More concentration on one coin.", "lower": "Spread risk more."},
    "limits.per_group": {"group": "limits", "label": "Max open per correlated group", "unit": "pct",
                         "what": "Most of the balance in open positions on coins that move together (BTC, ETH, SOL, XRP count as one group).",
                         "higher": "More exposure to one market-wide move.", "lower": "Less exposure to a market-wide move."},
    "limits.total": {"group": "limits", "label": "Max total open", "unit": "pct",
                     "what": "Most of the balance in open positions at once, across everything.",
                     "higher": "More capital at work at once.", "lower": "More cash held back."},
    # ------------------------------------------------------------------ markets
    "windows": {"group": "markets", "label": "Windows the bot trades", "unit": "list",
                "what": "Which market lengths the bot may trade (5 min, 15 min, 1 h, 4 h, 1 day). Others are watched and recorded only.",
                "higher": "", "lower": ""},
    "record_windows": {"group": "markets", "label": "Windows recorded for research", "unit": "list",
                       "what": "Which market lengths are followed and recorded (prices, books, calls) so research and the Calls page can learn from them.",
                       "higher": "", "lower": ""},
    "coins": {"group": "markets", "label": "Coins", "unit": "text",
              "what": "'all', or a comma-separated list (btc, eth, sol, xrp) of coins the bot follows.",
              "higher": "", "lower": ""},
    "spot_exchanges": {"group": "markets", "label": "Spot exchanges", "unit": "list",
                       "what": "Exchanges whose live prices help estimate where the settlement index is heading before the venue publishes it. US-accessible exchanges only.",
                       "higher": "", "lower": ""},
    # ------------------------------------------------------------------ exits
    "exit_policy": {"group": "exits", "label": "Exit policy", "unit": "text",
                    "what": "Hold every position to settlement (default), or sell early when the bid is worth more than the model's value of holding (paper only). Live always holds. Early selling lost money in paper (Nov 2026): the model's confidence jitters more than the price, so it sold winners on noise and paid the spread and fee twice.",
                    "higher": "", "lower": ""},
    "exit_margin": {"group": "exits", "label": "Early-exit margin", "unit": "cents",
                    "what": "Sell early only when the sale (after fees) beats the expected value of holding by at least this much per contract.",
                    "higher": "Sell early less often.", "lower": "Sell early more often (more fees, less variance)."},
    # ------------------------------------------------------------------ entries (D46)
    "entry.mode": {"group": "exits", "label": "Entry: buy now or wait", "unit": "text",
                   "what": "take = buy at the ask as soon as a strategy wants in (default). patient = rest a limit buy below the ask and wait for the price to come to it. Research (D39, 115,991 calls, Nov 9–25): waiting for a cheaper price lost money on 5- and 15-minute windows, because the price mostly dips on calls that are going wrong. Paper-test before using it.",
                   "higher": "", "lower": ""},
    "entry.discount": {"group": "exits", "label": "Patient entry: wait for this much below the ask", "unit": "cents",
                       "what": "How far under the ask at the call the resting buy sits (patient mode only).",
                       "higher": "Cheaper fills, but fewer of them, and more of those that fill are losing calls.",
                       "lower": "More fills, closer to the price of buying at once."},
    "entry.price_cap": {"group": "exits", "label": "Patient entry: never pay more than", "unit": "cents",
                        "what": "The resting buy is never above this price; if the price is already at or under it, it buys at once.",
                        "higher": "Allows dearer entries.", "lower": "Only cheap entries."},
    "entry.max_wait_s": {"group": "exits", "label": "Patient entry: give up after", "unit": "seconds",
                         "what": "Cancel the resting buy if it hasn't filled after this long.",
                         "higher": "More chances to fill, later in the window.", "lower": "Gives up sooner."},
    "entry.min_seconds_left": {"group": "exits", "label": "Patient entry: cancel with this many seconds left", "unit": "seconds",
                               "what": "Cancel the resting buy when the window has this little time left.",
                               "higher": "Stops waiting earlier.", "lower": "Waits closer to the close (hard minimum applies)."},
    "entry.paper_through_ticks": {"group": "exits", "label": "Patient entry (paper): ask must trade this far through", "unit": "count",
                                  "what": "In paper trading a resting buy counts as filled only when the ask goes this many cents below the limit, since others may be ahead of us in the queue.",
                                  "higher": "More pessimistic paper fills.", "lower": "More optimistic paper fills."},
    # ------------------------------------------------------------------ promotion
    "auto_promote": {"group": "promotion", "label": "Auto-promote to live", "unit": "bool",
                     "what": "When a strategy passes its paper gate, move it to live automatically (25% size for 2 weeks). Still needs the Live switch on. Off = you promote by hand.",
                     "higher": "", "lower": ""},
    # ------------------------------------------------------------------ members
    "paid_plans_enabled": {"group": "members", "label": "Paid plans", "unit": "bool",
                           "what": "Turn on paid member plans (needs Stripe keys). Off = everyone gets the same view.", "higher": "", "lower": ""},
    "open_signup": {"group": "members", "label": "Open sign-up", "unit": "bool",
                    "what": "Anyone can create an account. Off = invite only.", "higher": "", "lower": ""},
    "member_signal_delay_s": {"group": "members", "label": "Free-plan delay", "unit": "seconds",
                              "what": "With paid plans on, Free members see the live grid this many seconds late.",
                              "higher": "Longer delay for Free members.", "lower": "Shorter delay."},
    # ------------------------------------------------------------------ AI
    "ai_monthly_cap_usd": {"group": "ai", "label": "AI monthly spend cap", "unit": "usd",
                           "what": "The AI helper buttons stop for the month once their estimated spend reaches this.",
                           "higher": "", "lower": ""},
    "ai_model_routine": {"group": "ai", "label": "Routine AI model", "unit": "text",
                         "what": "Model used for quick explanations (Explain, Analyze, Ask Claude).", "higher": "", "lower": ""},
    "ai_model_deep": {"group": "ai", "label": "Deep-analysis AI model", "unit": "text",
                      "what": "Model used for longer troubleshooting.", "higher": "", "lower": ""},
    # ------------------------------------------------------------------ advanced
    "settlement_convention": {"group": "advanced", "label": "Settlement window convention", "unit": "text",
                              "what": "Not used by the Engine yet (no effect). The convention is checked against every settlement instead (docs/market-mechanics.md).",
                              "higher": "", "lower": ""},
    "kalshi_cross_venue": {"group": "advanced", "label": "Kalshi cross-venue research", "unit": "bool",
                           "what": "Not built yet (no effect).", "higher": "", "lower": ""},
}


# ------------------------------------------------------------------ SquawkBot (D67): one block per window profile
_SQ_WINDOWS = {"m5": "5 min", "m15": "15 min", "h1": "1 h"}
_SQ_PROFILE: dict[str, dict[str, str]] = {
    "enabled": {"label": "On for this window", "unit": "bool",
                "what": "SquawkBot trades this window length (paper only while live exits are unverified). Off: no entries; open positions still run their exits."},
    "coins": {"label": "Coins", "unit": "list", "what": "Which coins SquawkBot trades in this window length."},
    "cross_enabled": {"label": "Threshold mode on", "unit": "bool",
                      "what": "Run the threshold strategy (squawk_cross): buy a side once it costs at least the entry threshold late in the window."},
    "dip_enabled": {"label": "Dip mode on", "unit": "bool",
                    "what": "Run the dip strategy (squawk_dip): arm when a side touches the touch price, buy if it dips to the dip price."},
    "entry_min_price": {"label": "Threshold: buy at or above", "unit": "price",
                        "what": "Threshold mode buys the side whose price (UP = best ask, DOWN = 1 − best bid) is at least this. Break-even win rate is about this price plus the fee (≈ 81.8% at 80¢ with Θ 0.11).",
                        "higher": "Fewer entries on stronger favourites; each loss costs more wins.", "lower": "More entries on weaker favourites that lose more often."},
    "entry_max_price": {"label": "Threshold: never pay more than", "unit": "price",
                        "what": "The most the threshold mode pays, including the 2-tick limit allowance. Never above 99¢.",
                        "higher": "Buys even very expensive favourites (tiny upside, full downside).", "lower": "Skips the most expensive favourites."},
    "entry_max_seconds_left": {"label": "Threshold: at most this much time left", "unit": "mmss",
                               "what": "Threshold mode only buys once this much time or less is left in the window (5:00 = the last five minutes of a 15-minute window).",
                               "higher": "Earlier entries, with more time for the price to turn.", "lower": "Later entries, closer to the decided outcome and more expensive."},
    "min_seconds_left": {"label": "No entries in the last", "unit": "mmss",
                         "what": "No new entry (either mode) with less than this left; a dip still armed disarms here. Hard floor 0:10.",
                         "higher": "Stops entering earlier before the close.", "lower": "Enters closer to the close (down to the hard floor)."},
    "confirm_ms": {"label": "Threshold: price must hold for", "unit": "ms",
                   "what": "The threshold condition must hold continuously this long, counting only size that has rested (spoof-filtered), before the bot buys.",
                   "higher": "Fewer entries on flickers and spoofed quotes, a little later.", "lower": "Faster entries, more of them on quotes that vanish."},
    "touch_price": {"label": "Dip: arm when a side touches", "unit": "price",
                    "what": "Dip mode arms on a side once its price reaches this inside the touch window.",
                    "higher": "Arms only on stronger favourites.", "lower": "Arms on weaker favourites, more often."},
    "touch_max_seconds_left": {"label": "Dip: touch window (time left)", "unit": "mmss",
                               "what": "A touch counts only with this much time or less left; set it to the window length to accept a touch at any time.",
                               "higher": "Arms earlier in the window.", "lower": "Arms only late in the window."},
    "dip_price": {"label": "Dip: buy at or below", "unit": "price",
                  "what": "Once armed, dip mode buys the same side at this price or cheaper. Research (D39/D46): dips fill more often on calls that are going wrong.",
                  "higher": "Fills more often, saves less per fill.", "lower": "Cheaper fills, fewer of them — and more of those are calls going wrong."},
    "buy_max_seconds_left": {"label": "Dip: buy window (time left)", "unit": "mmss",
                             "what": "Dip mode only buys with this much time or less left.",
                             "higher": "Can buy earlier in the window.", "lower": "Buys only late in the window."},
    "dip_disarm_price": {"label": "Dip: disarm below", "unit": "price",
                         "what": "If the armed side trades below this before the buy, dip mode gives up on this market (don't catch a falling knife).",
                         "higher": "Gives up sooner on a falling price.", "lower": "Keeps trying to buy deeper falls."},
    "arm_timeout_s": {"label": "Dip: disarm after", "unit": "mmss",
                      "what": "Dip mode gives up this long after arming if it hasn't bought. 0:00 = no timeout (it still disarms at the close).",
                      "higher": "Waits longer for the dip.", "lower": "Gives up sooner (0 turns the timeout off)."},
    "entry_order": {"label": "Dip: how to buy", "unit": "text",
                    "what": "take = an immediate-or-cancel limit buy at ≤ the dip price once the price is there; rest = a post-only buy resting at the dip price from the moment it arms (fills only when the price trades 1¢ through it)."},
    "require_model_agree": {"label": "Only when CrackerBot agrees", "unit": "bool",
                            "what": "Enter only when CrackerBot's call is CALLED or LOCKED on the same side."},
    "max_entries_per_market": {"label": "Entries per market", "unit": "count",
                               "what": "How many times one SquawkBot strategy may enter the same market (threshold mode; dip mode arms once per market).",
                               "higher": "Can re-enter after a position closes.", "lower": "One entry per market."},
    "reenter_after_stop": {"label": "Re-enter after a stop", "unit": "bool",
                           "what": "Allow a new entry in a market after a stop sold the position (needs entries per market above 1)."},
}
_SQ_STOP: dict[str, dict[str, str]] = {
    "stop_enabled": {"label": "Stop-loss on", "unit": "bool",
                     "what": "Sell when the position's sell price stays below the stop trigger. Off: every position is held to resolution."},
    "stop_basis": {"label": "Stop trigger from", "unit": "text",
                   "what": "offset = entry price minus the stop offset; absolute = a fixed stop price."},
    "stop_offset": {"label": "Stop offset below entry", "unit": "price",
                    "what": "With 'offset', the stop triggers when the sell price is below entry − this (80¢ entry, 15¢ → below 65¢). Must be smaller than the max loss per share.",
                    "higher": "Wider stop: fewer stop-outs, bigger losses when it fires.", "lower": "Tighter stop: more stop-outs on noise."},
    "stop_price": {"label": "Absolute stop price", "unit": "price",
                   "what": "With 'absolute', the stop triggers when the sell price is below this.",
                   "higher": "Stops out sooner.", "lower": "Stops out later."},
    "max_loss_per_share": {"label": "Max loss per share (floor)", "unit": "price",
                           "what": "The floor: the bot never sells below entry − this. If the price gaps below the floor it rests a sell at the floor until shortly before the close; unfilled, the position rides to resolution.",
                           "higher": "Lower floor: more stops fill, at worse prices.", "lower": "Higher floor: better stop prices, more stops left unfilled."},
    "stop_confirm_ms": {"label": "Stop must hold for", "unit": "ms",
                        "what": "The sell price must stay below the trigger this long, counting only rested size, before the stop fires — the guard against stop-hunting. Hard floor 500 ms.",
                        "higher": "Fewer stops on brief dips, slower on real ones.", "lower": "Faster stops, more of them on spoofed dips."},
    "stop_rest_until_s": {"label": "Floor sell gone before close", "unit": "mmss",
                          "what": "A resting floor sell is cancelled this long before the close and the position rides to resolution. Hard floor 0:10.",
                          "higher": "Gives up on the floor sell earlier.", "lower": "Keeps the floor sell up until closer to the close."},
    "take_profit_enabled": {"label": "Take-profit on", "unit": "bool",
                            "what": "Sell when the sell price reaches the take-profit price (off by default: held positions usually settle at $1)."},
    "take_profit_price": {"label": "Take-profit at", "unit": "price",
                          "what": "With take-profit on, sell once the sell price is at least this.",
                          "higher": "Sells only very near $1.", "lower": "Takes smaller profits earlier."},
}
for _key, _wname in _SQ_WINDOWS.items():
    for _f, _h in _SQ_PROFILE.items():
        HELP[f"squawk.{_key}.{_f}"] = {"group": "squawkbot", "higher": "", "lower": "", **_h,
                                       "label": f"{_wname} · {_h['label']}"}
    for _mode, _mname in (("cross_stop", "threshold"), ("dip_stop", "dip")):
        for _f, _h in _SQ_STOP.items():
            HELP[f"squawk.{_key}.{_mode}.{_f}"] = {"group": "squawkbot", "higher": "", "lower": "", **_h,
                                                   "label": f"{_wname} · {_mname} · {_h['label']}"}
HELP.update({
    "squawk.size_mode": {"group": "squawkbot", "label": "Size by", "unit": "text", "higher": "", "lower": "",
                         "what": "fixed_usd = dollars per trade; pct_bankroll = % of the strategy's balance; contracts = a fixed number of contracts. Always capped at 3% of the balance and 20% of the rested depth."},
    "squawk.size_value": {"group": "squawkbot", "label": "Size ($, % or contracts)", "unit": "usd",
                          "what": "The amount for the chosen 'Size by': $5 matches the backtester's stake. As a % it can't exceed the 3% hard cap.",
                          "higher": "Bigger positions (capped by the hard limits).", "lower": "Smaller positions."},
    "squawk.max_open_positions": {"group": "squawkbot", "label": "Open positions at once", "unit": "count",
                                  "what": "Most SquawkBot positions one strategy holds at the same time, across all markets.",
                                  "higher": "More simultaneous positions (exposure caps still apply).", "lower": "Fewer simultaneous positions."},
})


def leaf_paths(data: dict[str, Any], prefix: str = "") -> list[str]:
    """Paths of the settings a person edits (dicts are walked; lists and scalars are leaves)."""
    out: list[str] = []
    for k, v in data.items():
        p = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            out += leaf_paths(v, p)
        else:
            out.append(p)
    return out


def bounds() -> dict[str, dict[str, Any]]:
    """min/max per path from the pydantic schema, so the page shows the allowed range."""
    from ticklock.config_schema import RuntimeSettings
    schema = RuntimeSettings.model_json_schema()
    defs = schema.get("$defs", {})
    out: dict[str, dict[str, Any]] = {}

    def walk(props: dict[str, Any], prefix: str) -> None:
        for k, spec in props.items():
            p = f"{prefix}.{k}" if prefix else k
            ref = spec.get("$ref") or next((a.get("$ref") for a in spec.get("allOf", []) if "$ref" in a), None)
            if ref:
                walk(defs[ref.split("/")[-1]].get("properties", {}), p)
                continue
            b = {key: spec[key] for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
                 if key in spec}
            for alt in spec.get("anyOf", []):     # Decimal fields appear as number|string
                b.update({key: alt[key] for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
                          if key in alt})
            if "enum" in spec:
                b["options"] = spec["enum"]
            if b:
                out[p] = b
    walk(schema.get("properties", {}), "")
    return out
