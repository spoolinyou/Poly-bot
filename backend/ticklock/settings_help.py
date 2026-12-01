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
    "advanced": "Advanced / not used yet",
}

# unit: pct (shown ×100 with %), cents (shown ×100 with ¢), sigma, contracts, count, seconds, usd, ratio, text, list, bool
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
