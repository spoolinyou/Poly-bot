# Test matrix

What is tested, how, and where. **Unit** = `backend/tests/*.py`, `frontend/tests/*` (no
services). **API** = `backend/tests/api/` against real TimescaleDB + Redis (CI service
containers). **E2E** = Playwright against the live site (`.github/workflows/e2e.yml`, desktop and
Pixel 7). **Live** = a workflow run against the deployed system. Results: [TEST-REPORT.md](TEST-REPORT.md).

## Hard safety rules (CLAUDE.md)

| Rule | Proof | Kind |
|---|---|---|
| No withdraw / transfer / account-settings calls exist | `test_venue_client_has_no_withdraw_transfer_or_account_settings_calls` | Unit |
| Signed requests only to allowlisted host + endpoints | `test_signed_requests_only_to_allowlisted_endpoints`, `test_venue_client_refuses_unknown_hosts` | Unit |
| Sign only venue orders; signer never shows the secret | `test_signer_refuses_query_strings`, `test_signer_never_shows_the_secret`, RFC 8032 vector in `test_venue_basics.py` | Unit |
| Limit orders only, max price, price grid, qty bounds | `test_orders_are_limit_orders_with_a_max_price`, `test_invalid_orders_are_refused_before_any_network_call` (6 cases) | Unit |
| Order entry off unless the live broker enables it | `test_order_entry_disabled_until_the_live_broker_enables_it` | Unit |
| Cancels always allowed | `test_cancels_are_always_allowed` | Unit |
| Max slippage (2 ticks) and ≤ 20% of visible depth | `test_max_slippage_and_20_percent_of_visible_depth` | Unit |
| Order rate limits well under 25 req/s | `test_order_rate_limits_well_under_venue_limit` | Unit |
| Entry jitter | `test_entry_timing_has_random_jitter` | Unit |
| Halt: feed stale > cadence + 500 ms | `test_halt_on_feed_stale_beyond_cadence_plus_500ms` (1500 ms ok, 1501 ms halts) | Unit |
| Halt: clock drift > 100 ms | `test_halt_on_clock_drift_over_100ms` | Unit |
| Halt: crossed book | `test_halt_on_crossed_book` | Unit |
| Halt: API error spike, position mismatch, unexpected fill, kill switch, lost heartbeat | `test_halt_on_api_error_spike_position_mismatch_unexpected_fill_and_kill_switch` | Unit |
| Unknown / changed rule text → NO-TRADE | `test_unknown_or_changed_rule_text_means_no_trade`; every live rule recognized + altered text UNKNOWN/MISMATCH in `test_venue_basics.py` | Unit |
| Breakers: daily, weekly (latched), drawdown → paper-only, 5 losses → half size | `test_daily_loss_breaker_…`, `test_weekly_loss_breaker_latches_until_reset`, `test_drawdown_breaker_forces_paper_only`, `test_five_losses_in_a_row_halve_the_size` | Unit |
| Exposure caps 5% / 8% / 10% | `test_exposure_caps_per_coin_group_and_total` | Unit |
| Dashboard can't loosen hard limits | `test_dashboard_settings_cannot_loosen_hard_limits` (12 cases); `test_settings_cannot_exceed_hard_limits_and_revert_works` | Unit + API |
| Spoof-like liquidity ignored | `test_spoof_like_liquidity_is_ignored_for_sizing` | Unit |
| Dead-man switch cancels all on lost heartbeat, once, then resets | `test_dead_man_switch_cancels_all_orders_when_heartbeat_is_lost`; **Safety drill** stops the real Engine (run 41668195400) | Unit + Live |
| Kill switch: admin + fresh 2FA, replay-proof, restart manual | `test_kill_switch_needs_a_fresh_2fa_code` (API); kill-switch drill (E2E) | API + E2E |
| Live switch refuses until every check passes | `test_live_switch_refuses_until_every_check_passes`; disabled button (E2E) | API + E2E |
| Strategy can't jump to live; live needs the backtest gate | `test_strategy_cannot_jump_straight_to_live`; `passed_backtest_gate` check in `research/nightly.py` | API |
| Secrets redacted at write time (incl. truncated PEM) | `test_redaction.py` (11), `test_secrets_are_redacted_at_write_time`, `test_events_are_redacted_and_problems_notify_admins` | Unit + API |
| Gates need samples and time | `test_gates_need_samples_and_time` | Unit |
| Only the API port, only from CloudFront; no SSH | Health check "Edge-only access" (`IP:8080` no answer, port 22 closed, CloudFront without the Worker's secret → 404) | Live |
| Pinned dependencies, secret scanning | `pip --require-hashes`, `npm ci` (lockfile integrity), gitleaks on full history | CI |
| AI never deploys | Button jobs require `github.actor == github.repository_owner` on push; Fix with Claude opens PRs only | Review + CI |

## Market mechanics and model

| Behaviour | Proof | Kind |
|---|---|---|
| Settlement statistic = 60 s mean of RTI; stamps = value at T−1 | `test_settlement_convention.py` on 16 recorded windows; Engine self-check against every settled market (`markets.convention_check`) | Unit + Live |
| Fees: exact formula, banker's rounding, schedule examples | `test_venue_basics.py` | Unit |
| Fair value phases and the final-minute variance | `test_fairvalue.py` | Unit |
| Market parsing, books, index series from recorded responses | `test_venue_basics.py` (fixtures in `tests/fixtures/venue/`) | Unit |
| Offline venue (`VENUE_MODE=fixtures`): recorded data only, signed host refused, never signs | `test_venue_fixtures.py`, `test_hard_rules.py::test_fixtures_mode_never_signs_even_with_keys_present` | Unit |
| Preview body wrapped in `request`, create body flat | `test_hard_rules.py::test_preview_wraps_the_order_and_create_sends_it_flat` | Unit |
| Engine publish loop survives markets added mid-iteration | `test_engine_publish.py` | Unit |
| Spoof filter: per-market state, cost independent of ended markets, pruned with the market, flags expire after 60 s | `test_spoof_filter_bounded.py` | Unit |
| Call ledger: checkpoints can't be backdated, firsts/flips/final graded, history rebuild, CI/break-even/edge | `test_call_ledger.py`, `tests/api/test_api.py::test_call_ledger_summary_and_recent` | Unit + API |
| Every setting has an explanation; bounds from the schema | `test_settings_help.py`, `tests/api/test_api.py::test_settings_page_gets_help_for_every_setting` | Unit + API |
| Early value enters early on its own bars; others still need CALLED/LOCKED; params from settings | `test_strategies_quick.py` | Unit |
| Quick backtest compares the same markets; lists unsimulated settings; sweep dev/holdout + checks | `test_strategies_quick.py`, `tests/api/test_api.py::test_backtest_job_is_queued_validated_run_and_read` | Unit + API |
| Call panel shows side, confidence, first call; settings unit conversions | `frontend/tests/callpanel.test.tsx`, `frontend/tests/settings.test.ts` | Frontend unit |
| NO-side probe decides from post-only behaviour with two controls; only previews; two matching answers; old answers discarded; change locks | `test_hard_rules.py::test_no_side_probe_*`, `::test_stored_no_side_answer_*`, `::test_engine_needs_two_matching_probe_answers_and_locks_on_change` | Unit |
| Spoof window bounded (≥ 30 s) and expires | `test_hard_rules.py::test_spoof_flags_count_for_a_bounded_recent_window` | Unit |
| Fixtures mode refused in production; each fixture market gets its own book | `test_venue_fixtures.py` | Unit |
| Research ignores our recording of a market when a required feed was degraded in its window | `test_spoof_filter_bounded.py::test_research_skips_our_recording_when_a_feed_was_degraded` | Unit |
| Whole stack offline: services up, heartbeat, discovery, stale-feed halt, no orders, no internet | `infra/tests/compose_smoke.sh` (CI `compose-smoke`) | Integration |

## Accounts, roles, security

| Behaviour | Proof | Kind |
|---|---|---|
| Origin guard: both secrets required, 404 otherwise | `test_origin_guard_blocks_requests_without_both_secrets` | API |
| Owner setup link creates the owner once | `test_owner_setup_link_creates_owner_once` | API |
| Admin tools need 2FA | `test_admin_tools_require_2fa` | API |
| Member can't reach admin pages or endpoints | `test_member_cannot_reach_admin_endpoints`; member + moderator specs | API + E2E |
| CSRF on writes | `test_csrf_required_on_writes` | API |
| Invite-only sign-up, single-use invites | `test_invite_signup_and_member_role` | API |
| Lockout after 5 wrong passwords | `test_login_lockout_after_repeated_failures` | API |
| Security headers (CSP, frame-ancestors, HSTS) | `public.spec.ts` | E2E |

## Chat

| Behaviour | Proof | Kind |
|---|---|---|
| Blocks seed phrases, private keys, look-alike / homoglyph Polymarket domains, shorteners, punycode, raw IPs, drainer paths | `test_chat_safety.py` (10 blocked cases), `test_chat_blocks_scams_and_respects_read_only`, chat spec | Unit + API + E2E |
| "DM me" scams go to moderators; warnings aren't flagged | `test_flagged_for_review`, `test_allowed`, `test_scam_phrase_is_posted_but_queued_for_moderators` | Unit + API |
| Messages render as text (no HTML injection), unsafe links unlinked | `frontend/tests/chat.test.tsx` | Unit |
| Read-only channels, reactions, delete own message | API chat test; chat spec | API + E2E |

## Results honesty

| Behaviour | Proof | Kind |
|---|---|---|
| Empty data shows n = 0 and no rate, never a made-up number | `test_performance_and_markets_endpoints_answer_honestly_when_empty`; `frontend/tests/format.test.ts` | API + Unit |
| Paper, live and backtest never mixed | `/api/performance?mode=` filters one mode; Performance page tabs | API + E2E |

## Infrastructure and buttons

| Behaviour | Proof | Kind |
|---|---|---|
| Stack failures explained; failed first creation cleaned up; DELETE_FAILED never touched; Free-plan fallback | `infra/tests/cfn_deploy_test.sh` (7 scenarios, fake AWS CLI); runs 41493526007 → 41626522847 | CI + Live |
| Installer idempotent on a clean Ubuntu 24.04 | CI "Installer runs twice"; live install run 41628599083 | CI + Live |
| Template valid | cfn-lint in CI | CI |
| Deploy, auto-rollback, migrations | `2 · Deploy backend` runs (DEPLOY_OK, migration 0004 applied) | Live |
| Dashboard publish + edge path | `3 · Deploy frontend` run checks the site and API through the edge | Live |
| Services, feeds, latency, backups | `5 · Health check` (cron every 6 h) | Live |
| A risk filter blocks trading but the call is still made, recorded, graded and announced once; LOCKED is not tradeable while blocked (D29) | `backend/tests/test_call_vs_trade_gate.py` (12); live: Research snapshot "since calls are recorded while trading is paused" | CI + Live |
| Spoof gate: a level pushed down the book keeps its age; flicker never counts for sizing; block only when rested size < minimum depth (D30) | `test_call_vs_trade_gate.py`, `test_hard_rules.py` (spoof), `test_spoof_filter_bounded.py`; live: heartbeat gate counters in `5 · Health check` | CI + Live |
| Paper holds to settlement; migration 0006 saves a new settings version and keeps every other saved value (D31) | `test_paper_holds_to_settlement_by_default`; migration run up, twice, and down on a scratch database; live: Research snapshot "paper trades by exit" | CI + Live |

## Edge research (D34, D35)

| Behaviour | Proof | Kind |
|---|---|---|
| No feature can see the future: everything arriving after the decision second is rewritten and the label flipped, and every feature and quote stays identical (5m, 15m, 1h) | `test_edge_research.py::test_no_feature_can_see_the_future`; repeated on real markets by every run ("Look-ahead self-check") | CI + Live |
| The look-ahead check can fail: a feature peeking 30 s ahead, one reading later spot, and one reading the result are all caught | `test_the_leak_check_catches_planted_leaks` | Unit |
| Views cut index ticks by arrival time, futures candles by close, earlier results by publication | `test_views_cut_every_series_at_the_decision_second` | Unit |
| Order-flow imbalance, trade flow, distance and streak features match hand-worked examples | `test_order_flow_imbalance_matches_a_hand_example`, `test_trade_flow_and_streak_features`, `test_distance_feature_has_the_sign_of_the_gap_to_the_price_to_beat` | Unit |
| P&L includes the 0.095 taker fee and 1¢ slippage; "right 80% at 83¢" loses money | `test_pnl_includes_the_new_fee_tier_and_slippage` | Unit |
| Intervals widen when rows move together | `test_rows_that_move_together_widen_the_interval` | Unit |
| Train / choose / final slices are in time order with an hour's gap | `test_split_is_in_time_order_with_a_gap` | Unit |
| A feature is credited only for what it adds beyond the price | `test_a_feature_is_judged_on_what_it_adds_beyond_the_price` | Unit |
| A rule calls each market once, at the first qualifying checkpoint; verdict labels | `test_a_rule_calls_each_market_once_at_the_first_checkpoint_that_qualifies` | Unit |
| No edge is "found" in an efficient simulated market; a planted 20 s lag is found, ranked first and beats the price out of sample | `test_pipeline_finds_no_edge_when_the_price_is_efficient`, `test_pipeline_finds_a_planted_lag_and_ranks_lead_lag_features_first` | Unit |
| The loader returns exactly what was recorded (all 96 features equal a direct build), the job runs end to end, and its database session refuses a write | `tests/api/test_edge_loader.py` | API (Postgres) |
| The nightly re-run reports ok / failed / timeout and never raises | `test_the_nightly_rerun_reports_ok_failure_and_timeout_without_raising` | Unit |
| The button's arguments are a fixed list (a request file can't inject a command) | `infra/scripts/edge_job.sh` rejects unknown options and non-commit refs; `infra/tests/edge_job_test.sh` | CI |
| A missing fee coefficient is charged at the highest tier | `test_call_ledger.py` (history row without a coefficient) | Unit |

## Reversed calls (D36)

| Behaviour | Proof | Kind |
|---|---|---|
| One flip that sticks is a loss, whichever side wins; three flips ending reversed too | `test_reversed_call.py::test_one_flip_that_sticks_is_a_loss_even_when_the_new_side_wins`, `…_when_the_first_side_wins_too`, `test_three_flips_end_reversed_and_are_a_loss` | Unit |
| A flip that flips back, and a call that never flips, are graded on their side as before; no call stays no call | `test_a_flip_that_flips_back_is_graded_on_its_side`, `test_a_call_that_never_flips_is_graded_as_before` | Unit |
| CALLED on one side then LOCKED on the other (no FLIPPED shown) is a reversal; a first call that is a lock is not | `test_a_lock_on_the_other_side_without_a_flipped_state_is_a_reversal_too`, `test_a_first_call_that_is_a_lock_stays_a_win` | Unit |
| Applies while trading is paused; the ledger's final read is wrong and says what it flipped from; history rebuilt from old events uses the rule | `test_the_rule_applies_while_trading_is_paused`, `test_the_ledger_marks_the_final_call_wrong_and_says_what_it_flipped_from`, `test_history_rebuilt_from_old_events_uses_the_new_rule` | Unit |
| Migration 0007 regrades past rows, labels them, leaves every other row untouched, is safe to run twice and restores exactly on downgrade | `tests/api/test_migration_0007.py` | API (Postgres) |
| The dashboard says "wrong (flipped)" with the reason | `frontend/tests/result.test.ts` | Unit |

## Live view rollover (D37)

| Behaviour | Proof | Kind |
|---|---|---|
| One card per coin and window length; it switches to the next window at the open; between windows it shows the next one; if the next is unknown the ended one stays a minute; it says how the last window ended | `tests/test_rollover.py::test_one_card_per_slot_switches_at_the_open_and_says_how_the_last_window_ended`, `test_each_coin_and_window_length_has_its_own_card` | Unit |
| Windows opening within 3 min are loaded before they open, their books stream, an hour-away window is not | `test_discovery_loads_the_next_windows_before_they_open` | Unit |
| A window the venue has not opened is never traded; once open it is | `test_a_window_the_venue_has_not_opened_is_never_traded` | Unit |
| An opened window is checked directly until the venue says open, then no more | `test_an_opened_window_is_checked_directly_until_the_venue_says_open` | Unit |
| The signal feed keeps its newest 40 entries for a page load | `test_the_signal_feed_keeps_its_newest_entries_for_a_page_load`; `GET /api/live/signals` | Unit |
| The card's last-window line: right / wrong (flipped) / settling / no call | `frontend/tests/lastwindow.test.tsx` | Unit |

## Algorithm ensemble (D38)

| Behaviour | Proof | Kind |
|---|---|---|
| Every one of the 92 features computed live from recorder rows equals the research value | `tests/test_ensemble.py::test_live_features_equal_the_features_the_algos_were_fitted_on` | Unit |
| The cached spot composite equals one built from scratch | `test_the_live_stores_cached_composite_equals_a_fresh_one` | Unit |
| In an efficient market the algos don't beat the price; with a planted 20 s lag the momentum algo and the ensemble find it | `test_in_an_efficient_market_the_algos_do_not_beat_the_price`, `test_when_the_price_is_stale_the_momentum_algo_and_the_ensemble_see_it` | Unit |
| The model file round-trips; a damaged or foreign file is refused (8 cases) | `test_the_model_file_round_trips_and_applies`, `test_a_damaged_or_foreign_model_file_is_refused` | Unit |
| The research job writes the model and the "algos" report section | `test_the_research_job_writes_the_model_and_the_report_section` | Unit |
| The Engine votes only on open windows, shows the vote on the grid, grades it, refuses a damaged file and keeps the last good one; no file → no vote and says why | `tests/test_ensemble_engine.py::test_the_engine_votes_on_open_markets_from_a_valid_model_file`, `test_no_model_file_means_no_vote_and_says_so` | Unit |
| The paper strategy buys the ensemble's side, keeps its own bars (confidence, edge, agreement, age, half-way) and every risk block stops it | `test_the_ensemble_strategy_buys_the_ensembles_side_not_the_models`, `test_the_ensemble_strategy_keeps_its_own_bars`, `test_every_risk_block_still_stops_the_ensemble_strategy` | Unit |
| The ensemble's reads are graded next to the model's and never backdated | `test_the_ensembles_reads_are_graded_next_to_the_models` | Unit |
| The card shows side, %, agreement and one bar per algo; says why when there is no vote | `frontend/tests/ensemble.test.tsx` | Unit |
| A model fitted by other code, of another feature version, older than 4 days, or with absurd scales or coefficients is refused | `test_a_damaged_or_foreign_model_file_is_refused` (13 cases), `test_an_old_model_is_refused` | Unit |
| A refused or removed model file stops the votes | `test_the_engine_votes_on_open_markets_from_a_valid_model_file` | Unit |
| Too few algos with inputs, or a store still warming up: the vote is shown but not graded or traded; a NaN vote is no vote | `test_the_model_file_round_trips_and_applies`, `test_the_ensemble_strategy_keeps_its_own_bars`, `frontend/tests/ensemble.test.tsx` | Unit |
| No streak rather than a shifted one; the Engine's index reading of a result is replaced by the venue's | `test_no_streak_rather_than_a_shifted_one_when_the_last_window_is_not_known`, `test_provisional_results_come_from_the_settlement_index` | Unit |
| A second that changes while a vote computes is not cached stale; the first index tick of a second wins | `test_a_second_that_changes_while_a_vote_computes_is_not_cached_stale`, `test_the_first_index_tick_of_a_second_wins_as_in_the_database` | Unit |
| Start-up seeding feeds rows in batches (the event loop never stalls) | `test_seeding_feeds_rows_in_small_batches` | Unit |
| `exit_if_better` never sells an ensemble position on the model's view | `test_exit_if_better_never_sells_the_ensembles_position_on_the_models_view` | Unit |
| Late checkpoint reads are not counted as on time | `test_the_ensembles_reads_are_graded_next_to_the_models` | Unit |

## Cheaper entries after a call (D39)

| Behaviour | Proof | Kind |
|---|---|---|
| Lowest later price of the called side, from the second after the call to 3 s before the close; DOWN priced from the bid | `tests/test_dips.py` (first four tests) | Unit |
| Dips on losing calls are reported as such (right-given-dip), resting-limit EV with touch and strict fills | `test_dips_on_losing_calls_are_reported_as_what_they_are`, `test_a_cheaper_entry_on_calls_that_still_win_shows_up_as_profit` | Unit |
| The SQL reads books and calls on a read-only session and finds the lowest price inside a second, ignoring crossed books | `tests/api/test_dips_db.py` | API (Postgres) |
| The button's dips options are a fixed list | `infra/tests/edge_job_test.sh` | CI |

## Ten algos, weights, flip watch (D41)

| Behaviour | Proof | Kind |
|---|---|---|
| The new indicators (higher timeframes, crowd drift) and the futures inputs are computed live exactly as in research | `test_live_features_equal_the_features_the_algos_were_fitted_on`, `test_the_futures_inputs_live_equal_research_once_the_engine_has_the_candles` | Unit |
| Each algo's share of the pull adds to 1; the side holding most of the pull is the vote's side | `test_the_model_file_round_trips_and_applies` | Unit |
| The paper strategy needs 65% of the pull and 6 algos | `test_the_ensemble_strategy_keeps_its_own_bars` | Unit |
| Flip chance, trend, time to the line, DOWN calls, behind now, too little history | `tests/test_flipwatch.py` | Unit |
| The card carries the flip watch | `test_the_card_carries_the_flip_watch` | Unit |
| The research prints the flip estimate beside what happened | `test_the_flip_check_sets_the_estimate_beside_what_happened` | Unit |
| The card shows the weight split and biggest pulls, and the flip badges | `frontend/tests/weights.test.tsx`, `frontend/tests/ensemble.test.tsx` | Unit |

## Today's tally (D42)

| Behaviour | Proof | Kind |
|---|---|---|
| First CALLED (or first LOCKED) side graded; any flip is wrong; LEAN-only and void windows not counted; per window | `tests/test_daily_tally.py` | Unit |
| Resets at midnight in the viewer's time zone; unknown zones fall back to Indianapolis | `tests/api/test_api.py::test_todays_tally_resets_at_midnight_in_the_viewers_time_zone` | API (Postgres) |
| The feed's result carries the flip | `tests/test_call_ledger.py` (grading test) | Unit |
| X/Y, %, colours, one mark per call, still-open count; feed marks | `frontend/tests/tally.test.tsx` | Unit |

## Mobile, charts, board graphs (D47)

| Behaviour | Proof | Kind |
|---|---|---|
| A live card keeps the same height in every state (no jitter) | Chromium at 390 px, 8 states, all 578 px (manual check, D47) | Manual |
| Wide tables stack on phones: headers copied onto cells, following column spans | `frontend/tests/stackTables.test.ts`; Chromium at 390 px: 0 px sideways scroll | Unit + manual |
| Board graphs: known types only, at most 4, add / retype / remove; a line with its last value | `frontend/tests/tilegraphs.test.tsx`; `tests/api/test_api.py::test_board_layout_is_per_account_and_validated` | Unit + API |
| The merged branch's settings all have help; its migration sits after 0007 (one head) | `tests/test_settings_help.py`; alembic heads = 0008 | Unit |

## Owner's site settings (D48)

| Behaviour | Proof | Kind |
|---|---|---|
| Members can't open it; key status never contains any part of a key; trading keys not listed; mode mismatch and missing webhook flagged | `tests/api/test_site.py::test_members_cannot_see_or_change_site_settings`, `test_key_status_never_shows_a_value_and_flags_mismatched_modes` | API |
| A price change makes a new Stripe price on the same product and archives the old; other edits leave Stripe alone; 2FA required; free stays free; bad values refused | `test_a_price_change_makes_a_new_stripe_price_and_archives_the_old` | API |
| Without Stripe a changed paid plan can't be bought at the old price | `test_without_stripe_a_changed_price_cannot_be_bought_at_the_old_price` | API |
| Apply re-deploys the running commit, not main's head; without a token it says what to do | `test_apply_redeploys_the_running_commit` | API |
| The page shows status and links, has nowhere to paste a key, edits plans and switches | `frontend/tests/owner.test.tsx` | Unit |

## Names (D49)

| Behaviour | Proof | Kind |
|---|---|---|
| Default names are PolyCracker / CrackerBot / Captain Polly; the names (old one too) and staff words are reserved | `tests/api/test_names.py::test_the_site_bot_and_owner_names_are_reserved` | Unit |
| The owner account shows as Captain Polly (once, logged); members can't take the names | `test_the_owner_shows_as_captain_polly_and_members_cannot_take_the_names` | API |

