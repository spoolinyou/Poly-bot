# Failure ledger

Appended only after a fix is verified. Format: symptom, what was tried, what was
observed, the real mechanism, the fix, and the class of bug it belongs to.

## 2026-11-01 — "Run workflow" from the build session returns 403
TRIED:          `actions_run_trigger` (workflow_dispatch) on `0-check-setup.yml`, ref `main`.
OBSERVED:       `403 Resource not accessible by integration`; listing runs/workflows works.
ROOT CAUSE:     the Claude GitHub App installation token has Actions read but not
                Actions write; `workflow_dispatch` needs write.
FIX:            buttons also run on `push` of `ops/requests/<button>.json` on `claude/**`
                branches (verified: run 41260085698 started from a push).
GENERALIZES TO: integration tokens are narrower than the human user — design triggers
                around the permissions the automation actually holds.

## 2026-11-01 — ops request push didn't start the check workflow
TRIED:          wrote `ops/requests/check-setup.json`, committed, pushed.
OBSERVED:       no workflow run; `git ls-files ops` listed only `ops/README.md`.
ROOT CAUSE:     `.gitignore` had an unanchored `check-setup.json` rule (meant for the
                checker's output at the repo root), which also matched the request file,
                so it was never committed and the `paths` filter never fired.
FIX:            anchored the rule to `/check-setup.json`; the next push started run #1.
GENERALIZES TO: unanchored ignore patterns hit same-named files in other folders —
                check `git status`/`git ls-files` after adding files that drive automation.

## 2026-11-01 — Cloudflare secrets "missing" though the owner saved them
TRIED:          re-ran the check; probed `secrets.X != ''` on push and pull_request runs.
OBSERVED:       both empty on both events; a boolean probe showed a secret name containing
                "CLOUD" but none containing "FLARE".
ROOT CAUSE:     the secrets were saved as `CLOUDFARE_*` (missing L); GitHub resolves
                unknown secret names to an empty string without an error.
FIX:            workflows fall back to `CLOUDFARE_*`; the check flags the misspelling.
                Verified: run 41341555564 — token active, account readable.
GENERALIZES TO: human-typed identifiers fail silently — probe by name pattern with
                booleans (never values) to tell "absent" from "misspelled".

## 2026-11-02 — AWS permission simulation answered InvalidInput
TRIED:          one `iam simulate-principal-policy` call with all deploy actions and
                `--resource-arns` set to `*` plus two IAM ARNs.
OBSERVED:       `InvalidInput`; every other AWS read check passed.
ROOT CAUSE:     the request listed the literal `*` among real ARNs in ResourceArns; IAM
                rejects that combination (the "all resources" case is expressed by
                omitting ResourceArns). Not isolated whether `*` alone is also rejected —
                the fix avoids both.
FIX:            one simulation per resource; `*` actions omit `--resource-arns`.
                Verified: run 41404738973 — all 14 deploy permissions allowed.
GENERALIZES TO: API "default" values often can't be passed explicitly — represent
                defaults by omission.

## 2026-11-02 — Server stack rolled back with no reason in the log
TRIED:          `aws cloudformation deploy` of infra/aws/ticklock.yaml (run 41491777564).
OBSERVED:       "Failed to create/update the stack" after 4 min; the step printed no cause.
                Run 41493526007 printed the stack's FAILED events: DailySnapshots —
                "The following parameter(s) are invalid: Description {TickLock daily
                encrypted disk snapshots (keep 7)}"; every other resource "creation cancelled".
ROOT CAUSE:     DLM restricts a lifecycle policy's Description to `[0-9A-Za-z _-]`; the
                parentheses failed validation, and CloudFormation cancels the rest of a
                create when one resource fails. The `deploy` command only prints a pointer
                to `describe-stack-events`, so the reason never reached the log.
FIX:            description without parentheses (cfn-lint E3031 flags it); the deploy step
                now prints FAILED events to the log and the run summary and cleans up a
                rolled-back first creation. Verified: run 41493526007 created DailySnapshots.
GENERALIZES TO: AWS resource names and descriptions have per-service character sets —
                run cfn-lint before deploying; always surface stack events on failure.

## 2026-11-03 — EC2 refused t3.medium: "not eligible for Free Tier"
TRIED:          create the stack with InstanceType=t3.medium (run 41493526007).
OBSERVED:       Instance CREATE_FAILED: "The specified instance type is not eligible for
                Free Tier. For a list of Free Tier instance types, run 'describe-instance-types'
                with the filter 'free-tier-eligible=true'."
ROOT CAUSE:     the AWS account is on AWS's Free plan, which only launches
                free-tier-eligible instance types; t3.medium isn't one.
FIX:            the deploy script learns the plan from that refusal, stores it in SSM and
                uses FREE_PLAN_INSTANCE_TYPE=c7i-flex.large (2 vCPU / 4 GB). CPU-credit
                settings are now conditional on T-family types. Verified: run 41626522847
                created i-02ea801d5089560da as c7i-flex.large.
GENERALIZES TO: account-level restrictions surface as resource errors — read the real
                failure event, then make the fallback automatic and remembered.

## 2026-11-03 — Install died on line 1: "set: Illegal option -o pipefail"
TRIED:          send the bash install script through SSM AWS-RunShellScript (run 41626522847).
OBSERVED:       `_script.sh: 1: set: Illegal option -o pipefail`, exit status 2.
ROOT CAUSE:     AWS-RunShellScript writes the commands into a file and runs it with
                /bin/sh, which is dash on Ubuntu; dash doesn't support `pipefail`.
FIX:            ssm_run.sh sends the script base64-encoded and runs it with bash; full
                output goes to a root-only log, SSM returns the last 150 lines (SSM truncates
                output at 24,000 characters, which would hide the result markers).
                Verified: run 41627479750 ran the whole install under bash.
GENERALIZES TO: "shell script" runners rarely mean bash — invoke the interpreter explicitly.

## 2026-11-03 — Migration failed: "Permission denied: 'pyproject.toml'"
TRIED:          first full install (run 41627479750).
OBSERVED:       images built, db and redis healthy, then `alembic upgrade head` raised
                PermissionError on pyproject.toml; the watchdog crash-looped.
ROOT CAUSE:     the SSM wrapper's `umask 077` (meant only for its log file) applied to the
                whole install, so `git checkout` wrote root-only files; Docker COPY kept
                those modes, and the container user (uid 10001) couldn't read the source.
FIX:            umask 077 only in a subshell that creates the log; the Dockerfile runs
                `chmod -R a+rX /app`; setup normalises an existing checkout's modes.
                Verified: run 41628599083 — TICKLOCK_INSTALL_OK, DEPLOY_OK, HEALTH_OK.
GENERALIZES TO: process-wide settings (umask, cwd, env) leak into everything a wrapper
                runs — scope them to the one command that needs them.

## 2026-11-03 — Account lockout never triggered after 5 wrong passwords
TRIED:          API test: 5 wrong passwords, then the right one (tests/api/test_api.py).
OBSERVED:       the 6th sign-in succeeded (HTTP 200) instead of 423 Locked.
ROOT CAUSE:     the failure counter and lock time were written to the request's DB session,
                then the route raised HTTPException(401); the `db` dependency rolls back on
                any exception, so the counter and the lock were never saved.
FIX:            commit the failure bookkeeping before raising. Verified:
                test_login_lockout_after_repeated_failures passes (423 on attempt 6).
GENERALIZES TO: state that must survive a refusal (counters, audit, lockouts) can't share a
                transaction that the refusal rolls back — commit it first or write it elsewhere.

## 2026-11-03 — A truncated PEM private key would not be redacted from logs
TRIED:          hard-rule test: contains_secret("-----BEGIN PRIVATE KEY-----").
OBSERVED:       False — the pattern required the matching END line.
ROOT CAUSE:     log lines get cut at length limits, so a PEM block can arrive without its
                END marker; the regex then matched nothing and the key body would be logged.
FIX:            a BEGIN ... PRIVATE KEY line now redacts through END or, if there is none,
                to the end of the text. Verified: test_secrets_are_redacted_at_write_time.
GENERALIZES TO: redaction patterns must match partial secrets, not only well-formed ones.

## 2026-11-03 — Every WebSocket connection crashed: live updates never arrived
TRIED:          local end-to-end run (dashboard + API) before trusting the live E2E results.
OBSERVED:       the feed pill stayed on "reconnecting"; the API log showed
                `TypeError: unhashable type: 'Client'` at `hub.clients.add(client)` right after
                every `WebSocket /ws [accepted]`.
ROOT CAUSE:     `Client` was a plain `@dataclass`, which generates `__eq__` and therefore sets
                `__hash__ = None`; the hub keeps clients in a set, so adding one raised and the
                socket closed. The REST first paint hid it: pages loaded, but nothing updated.
FIX:            `@dataclass(eq=False)` (identity equality). New test
                tests/api/test_ws.py connects, subscribes, and checks a pub/sub message arrives
                and an admin-only one doesn't; it fails without the fix, passes with it.
GENERALIZES TO: dataclasses used as set members or dict keys need `eq=False` or `frozen=True`;
                test the real-time path, not just the REST path that seeds it.

## 2026-11-03 — End-to-end test accounts couldn't sign in (HTTP 422)
TRIED:          first E2E run (41633333630) with accounts on `e2e.ticklock.invalid`.
OBSERVED:       sign-in answered 422: "The part after the @-sign is a special-use or reserved
                name that cannot be used with email."
ROOT CAUSE:     the API's EmailStr validation (email-validator) rejects special-use TLDs such
                as `.invalid`, so the reserved domain chosen to be safe was unusable.
FIX:            accounts use `e2e.ticklock.example.com` (under IANA-reserved example.com, which
                the validator accepts and nobody can receive mail at); old accounts disabled.
                Verified: local E2E run — member, moderator and admin sign in (13 passed).
GENERALIZES TO: "reserved" test values must pass the same validation as production input —
                check them with the real validator before building on them.

## 2026-11-03 — Sent chat messages didn't appear; message actions unreachable on phones
TRIED:          E2E chat test locally (desktop + Pixel 7).
OBSERVED:       a posted message never showed while the live connection was down; on the
                phone project the Delete button was never visible.
ROOT CAUSE:     the page added messages only from live WebSocket events, ignoring the POST
                reply (and the live connection was broken — see the WebSocket entry); the
                actions toolbar was shown only on `:hover`, which touch screens don't have.
FIX:            the reply is added at once (de-duplicated by id when the live event arrives);
                edits and deletes update locally; each message is focusable, so a tap shows
                its actions (`focus-within`). Verified: live E2E run 41667481824 — chat test
                passes on desktop and phone.
GENERALIZES TO: never rely on a push channel for the sender's own write; hover-only UI is
                invisible on phones — test the phone layout, not just its width.

## 2026-11-03 — The NO-side order-format probe was never run
TRIED:          writing the final test report: checked what blocks the Live switch.
OBSERVED:       `LiveBroker.probe_no_side_convention` existed and the Live-switch checklist
                required its answer, but nothing called it, so the answer stayed "unknown"
                forever (fail-safe: live trading could never be switched on) while the Bot page
                said the check "runs automatically".
ROOT CAUSE:     the probe was written with the broker but never scheduled in the Engine.
FIX:            Engine task `_probe_convention` (every 60 s, ≤ 1 attempt per 10 min) previews a
                1-contract NO order on a recognized open market, stores the answer in
                control_state, re-checks daily and blocks NO orders again if the venue's reading
                changes. Test `test_no_side_probe_only_previews_and_reads_the_echo` proves it only
                calls preview and reads the echo correctly.
GENERALIZES TO: a safety check that gates something must be scheduled and visible — grep for
                callers of every gate's input, not just its definition.

## 2026-11-03 — NO-side probe answered HTTP 400 "Request is required" every 10 minutes
TRIED:          the Engine's preview-only probe on the live server (deploy 41669216092).
OBSERVED:       `5 · Health check` (new read-only engine-state section) showed every attempt
                "inconclusive (error)": `HTTP 400 {"code":3,"message":"Request is required"}`.
ROOT CAUSE:     `POST /v1/order/preview` takes the order wrapped as `{"request": {...}}`, unlike
                `POST /v1/orders`, which is flat (venue docs, Preview Order / Create Order). The
                client sent the flat body to both.
FIX:            preview wraps the body; create stays flat; test
                `test_preview_wraps_the_order_and_create_sends_it_flat`. Verified: deploy
                41676963142, then health check 41677893328 — probe concluded at 16:44 UTC.
GENERALIZES TO: sibling endpoints of one API can differ in envelope — read each endpoint's
                schema; a gate that only ever errors must surface its error text somewhere visible.

## 2026-11-03 — Probe decided "yes_terms" from a zero average price
TRIED:          reviewed the first conclusive probe result before trusting it.
OBSERVED:       echo `side SELL, price 0.57 (= sent), cumQuantity 0, avgPx "0.0000"`; the code took
                `avgPx is not None` as "would trade now", so the answer came from a default field.
ROOT CAUSE:     a preview always echoes avgPx ("0.0000" when nothing matched); the classifier
                treated presence as a fill. The right evidence (SELL at X on the YES book) was
                present but unused, and the price-only case was mis-weighted.
FIX:            a fill needs cum > 0 and avgPx > 0; YES terms = SELL echoed at X; NO terms = echo at
                1 − X; X = 0.50 is undecidable; anything else stays unknown. Tests cover the live
                echo shape and the zero-avgPx case (fails on the old code). The stored live answer
                (yes_terms) is the same under the fixed logic.
GENERALIZES TO: a gate's conclusion must rest on a field that can only take that value for that
                reason — check every "is not None" against the API's defaults.

## 2026-11-03 — Engine task _publish crashed: "dictionary changed size during iteration"
TRIED:          read the latest ERROR events through the health check.
OBSERVED:       8 crashes in 24 h on the live server (the loop retried, so the dashboard only
                missed a publish).
ROOT CAUSE:     `_publish` iterated `self.markets.values()` and awaited the Redis publish inside
                the loop; the discovery task added markets during those awaits.
FIX:            iterate a snapshot (`list(...)`); a scan found no other loop over Engine state that
                awaits inside. `tests/test_engine_publish.py` adds markets during the publish and
                reproduces the exact RuntimeError without the fix.
GENERALIZES TO: in asyncio, any `await` inside a loop over shared state is a yield point — loop
                over a copy.

## 2026-11-09 — Engine CPU grew with uptime until the index feed went "stale" ~3,100×/day
TRIED:          6-day health check; added read-only diagnostics (arrival delay, batching, missing
                seconds), timed the venue's candles directly from the server, `docker stats`.
OBSERVED:       FEED stale events per day 23 → 533 → 1,680 → 2,948 → 3,107 → 3,132 since the
                11-03 restart; recorded index arrival p50 0.73 s / p99 3.4 s / max 7.3 s in batches
                of up to 5, no missing seconds; the venue itself published each candle ~0.1 s into
                its second, never revised; Engine container at 100% CPU, venue WS dropping every
                minute on keepalive ping timeouts. A fresh local Engine used ~25% CPU — but in REST
                mode (no keys), so it never exercised the WebSocket book stream.
ROOT CAUSE:     `SpoofFilter.observe` ran on every book message and looped over one flat dict of
                (slug, side, price) for every market ever seen; entries of ended markets were never
                removed. Benchmark: 12.8 µs per message at start, 2,319 µs after 6 days of ended
                windows. The starved loop answered pings late, so the WS reconnected, adding load.
FIX:            per-market state, dropped when the Engine prunes the market (`_forget_market`, also
                the recorder's per-market cache): ~15–22 µs flat. Heartbeat carries `loop_lag_ms`
                and `spoof_state`; the health check reads them. Tests fail on the old code
                (17 → 2,441 µs). Verified: deploy 42561827149, Engine CPU 100% → 16–19%, memory
                448 → 166 MB, loop lag ~4 ms, no WS drops.
GENERALIZES TO: per-event work must be O(that event), never O(history) — key state by entity and
                drop it with the entity; reproduce load in the mode production runs (WS vs REST).

## 2026-11-09 — A market stayed NO_TRADE_RISK for the rest of its window after 3 spoof flags
TRIED:          checked what the never-shrinking spoof `flagged` set did to trading.
OBSERVED:       `recently_spoofed(slug) >= 3` → NO_TRADE_RISK; flags never expired, so 1,847 of
                9,220 markets (20%) in a week were blocked for good once flagged (~30–42k state
                entries a day).
ROOT CAUSE:     "recently" had no time window; ordinary one-tick flicker accumulates flags.
FIX:            flags count (and the flagged size is ignored for sizing, the hard rule) for
                `SPOOF_RECENT_MS` = 60 s, then expire. Test `test_spoof_flag_is_recent_not_forever`.
GENERALIZES TO: a name like "recent" is a requirement — give it a window and a test.

## 2026-11-09 — "NO-side order format confirmed" rested on evidence that fits both readings
TRIED:          independent review of the branch before the PR (clean-review).
OBSERVED:       the probe stored `yes_terms` because the preview echoed `side: SELL, price: X`.
ROOT CAUSE:     BUY_SHORT is a SELL on the single YES book under either price convention, and an
                echo that repeats the submitted price fits both — so neither field discriminates.
                The first fix (2026-11-03) removed one non-discriminating signal (a zero avgPx) and
                promoted another. Live trading was off, so no order used it.
FIX:            behaviour, not echoes: three post-only previews (a resting order that must pass, a
                crossing order that must be refused, then the NO order: refused like the crossing
                one → YES terms; rests → NO terms; anything else → unknown). Two matching answers
                10 min apart before it counts; answers from older methods are discarded at startup;
                a changed answer locks NO orders until a human clears it. Tests cover every branch,
                including "everything refused for lack of funds" (must not read as YES terms).
GENERALIZES TO: before calling a test conclusive, ask what each outcome would look like under
                every hypothesis — if the evidence is the same, it isn't evidence.

## 2026-11-12 — Three of four markets ended "no call" although the model had called them right
TRIED:          owner read the Calls page: early reads were right, yet the market showed "no call".
OBSERVED:       live ledger 11-10 → 11-12: 2,843 of 3,764 markets "no call"; those markets were in
                NO-TRADE: RISK for 99.6–99.8% of their window; the read at 90% of the window was right
                in 97.3% (5m), 92.9% (15m), 88.5% (1h) of them.
ROOT CAUSE:     one state machine answered two questions. NO-TRADE: RISK (may we trade?) was ranked
                above the model states (what is the call?), so a filter that was on most of the time
                erased the call. The spoof filter made it near-permanent (next entry).
FIX:            the call is carried next to the trade state (`Signal.call_state`), recorded, shown
                and graded while trading is paused; trade gates unchanged (D29). Tests
                `test_call_vs_trade_gate.py` (14).
GENERALIZES TO: when one value answers two questions, the more cautious answer silently wins both —
                give each question its own field, and measure how often each state actually occurs.

## 2026-11-12 — The spoof gate was on ~68% of the time: a re-quoted book looked spoofed
TRIED:          block-reason time shares from signal events (Research snapshot run 43149151862).
OBSERVED:       "spoof-like liquidity" in the reason for ~68% of all window time, 2,780 markets.
ROOT CAUSE:     a level pushed from 5th to 6th place by a better quote was treated as vanished:
                dropped, re-aged when it came back, flagged if that took < 1.5 s. Three flags in a
                minute blocked the market — whether or not stable size was there to trade against.
FIX:            a level within the best 10 keeps its age; trading is blocked when the size that has
                rested (hard rule: only that is ever counted) is below the minimum depth; sizing never
                falls back to the raw book (D30). Tests: `test_a_level_pushed_down_the_book_has_not_vanished`,
                `test_a_requoting_book_with_stable_size_is_not_blocked_but_flicker_never_counts`.
                Live effect not measured yet: heartbeat counters added for the health check.
GENERALIZES TO: a detector that fires most of the time detects nothing — check its base rate on
                live data before letting it gate anything.

## 2026-11-12 — Paper sold winners on model noise; paper, live and backtest each did something different
TRIED:          counterfactual on the 177 early paper exits (Research snapshot run 43182396022).
OBSERVED:       realized −$324.17; held to settlement +$26.26; 114/177 would have won; all 88 held
                trades won; locked_only positions were sold 5 s after entry.
ROOT CAUSE:     entry needs model > price by 2¢, exit fired at model < bid by 2¢; the model's
                confidence moves by more than that band second to second, so positions were bought
                and sold on noise, paying spread and fee twice. Live always holds and backtests never
                simulated exits, so paper P&L predicted neither.
FIX:            paper holds to settlement by default; migration 0006 applies it to the saved
                settings (D31).
GENERALIZES TO: paper must do exactly what live would do, or its numbers describe a third system.

## 2026-11-12 — Every graded market's "final state" read HALTED
TRIED:          counted final calls by the state they ended in (Research snapshot run 43297466994).
OBSERVED:       1,693 of 1,694 graded markets had final_state HALTED.
ROOT CAUSE:     the state is read at grading, after the window closed and the market halted; the
                last halt overwrote what the call had been.
FIX:            a halt or a data gap no longer overwrites the remembered call state (`apply`).
                Rows already recorded keep HALTED; the graded side and result were never affected.
GENERALIZES TO: read a value at the moment it means something, not at teardown.

## 2026-11-13 — A research snapshot query timed out while the edge research job was running
TRIED:          pressed Research snapshot and Edge research in the same push (run 43351940891).
OBSERVED:       "canceling statement due to statement timeout" on the window-time query (240 s);
                the same query finished well inside the limit when run alone (run 43297466994).
ROOT CAUSE:     both jobs read the large signal_events / book_snapshots tables at once on a 2-vCPU
                server; neither knew about the other.
FIX:            both buttons share one GitHub concurrency group (`server-research`), so they queue.
GENERALIZES TO: heavy read jobs on a single small server need one queue, not just their own limits.

## 2026-11-13 — The live card vanished at every close and came back 20–45 s into the next window
TRIED:          owner watched the live grid across window boundaries.
OBSERVED:       a card disappeared ~5 s after its window closed; the next window's card and call
                appeared 20–45 s after it opened. Edge research: 604 of 3,346 five-minute markets had
                any quote recorded at 5% of the window.
ROOT CAUSE:     discovery read only the venue's open-markets list every 20 s, and the venue opens a
                window at its start, so a new window was unknown until the next poll; the grid listed
                markets, not coin-and-window slots, so nothing filled the gap.
FIX:            the Engine pre-lists windows opening in the next 3 min (the venue lists them hours
                ahead as CLOSED), checks each directly at its open, and never trades one before the
                venue says open; the grid has one card per slot that rolls over (D37). Tests
                `tests/test_rollover.py`, `frontend/tests/lastwindow.test.tsx`.
GENERALIZES TO: a poll interval is a latency floor — when the next item's time is known in advance,
                fetch it in advance and gate the action on the live status instead.

## 2026-11-26 — The card's distance from the price to beat looked half the real one
TRIED:          owner compared a live card with the live price.
OBSERVED:       the card said the index was about $13 above the price to beat while the live price
                was more than $26 above it.
ROOT CAUSE:     the card showed the venue's 1 s index value as "Index now". That value is the rolling
                60 s average that settles the market (market-mechanics §3), so in a move it trails the
                live price by about 30 s. The Engine already estimated the live index price from the
                five constituent exchanges (`model/rawindex.py`) but never showed it. The model's
                probability was not affected: it already projects the 60 s average at the close from
                the live estimate.
FIX:            cards and the market page show "Price now (live)" with its distance and "60 s avg
                (settles)" with its distance and σ; a live estimate older than 5 s is hidden (D40).
                Tests `frontend/tests/distance.test.ts`, `test_the_card_gets_the_live_index_price_beside_the_60s_average`.
GENERALIZES TO: label a number by what it is (an average that settles), not by what people will
                assume it is (the price now); when both matter, show both.

## 2026-11-26 — Performance → signal accuracy returned 500 on production data
- **Symptom:** the live E2E member test (desktop) saw `GET /api/performance/signals?days=30` → 500.
- **Cause:** the endpoint sent every settled slug of the period as one `IN (...)` parameter list.
  Thirty days of 5m–1d windows for four coins plus backfilled history passed asyncpg's limit of
  32,767 query arguments ("the number of query arguments cannot exceed 32767"). Data growth, not
  a recent change: the query dated from the first version.
- **Fix:** a single join on `markets`, with calls after the close filtered in SQL. Regression test
  `tests/api/test_signal_accuracy_scale.py` inserts 33,000 settled markets.
- **Checked elsewhere:** other slug lists are chunked (`calls_backfill`) or capped below the limit
  (`research/dataset.load_markets`, 20,000).

## 2026-11-26 — A deploy from a stale branch replaced newer UI, and its backend deploy failed
- **What happened:** this session's branch was 77 commits behind the deployed code (D28–D41 from
  another session). Its frontend deploy published the older UI; its backend deploy failed its
  health check and auto-rolled back (migration revision `0005` existed twice and the server's
  database was already at `0007`).
- **Fix:** merged the deployed code and the other branch's newer commits, renumbered the
  `user_prefs` migration to `0008`, re-tested (305 backend, 58 frontend) and redeployed both.
- **Prevention:** before pressing a deploy button, check the branch contains the commit the server
  runs (`git merge-base --is-ancestor <deployed sha> HEAD`) and every newer commit on main and the
  other active `claude/*` branches.

## 2026-11-27 — The API sometimes doesn't answer for up to a minute (E2E: page stuck on "Loading")
TRIED:          E2E after the logo deploy (frontend only).
OBSERVED:       run 1: two desktop tests waited 15 s for the sign-in redirect / "no access" text, and the
                security-header test took 1.2 min; run 2: the phone member test stuck on "Loading" twice.
                The trace shows every static file in ~50 ms and `/api/auth/me` never answering.
ROOT CAUSE:     found with the API watch (D51), next E2E run: GET /api/performance/signals took 36.6 s; with two
                at once the event loop stalled 1.1 s and /api/auth/me took 10.1 s. The endpoint loaded every
                signal event of 30 days (hundreds of thousands of rows) into Python and counted them there.
                (The earlier 500 fix, 07a8922, made it a join but still loaded every row.)
FIX:            counted in the database (last call per market with DISTINCT ON; ten probability bins and the
                Brier sum with GROUP BY), cached 5 minutes in Redis, one computation at a time per period.
                Test: the SQL result equals the old Python count on the same rows.
                After deploy (E2E 20/20; no stall, auth/me fast) the uncached query still took 25.7 s in the
                database, so the API now refreshes the default (30-day) answer every 4 min in the background.
                The Calls page's counting (1.0 s stall seen once) now runs on a worker thread.
GENERALIZES TO: when one request "never answers", record what the server was doing at that moment
                before guessing.

## 2026-12-01 — The flip study timed out on the server with no output
TRIED:          `flips --days 7` through the research button (run 46565919175), SSM limit 6000 s.
OBSERVED:       status TimedOut after 100 min, empty server output, nothing saved.
ROOT CAUSE:     profiled locally: replaying 13 variants costs ~0.15 s a market (~3,000 markets ≈ minutes).
                Loading was the cost: research.dataset's ORM loader fetched every recorded book second of each
                market as ORM objects and parsed all levels to Decimal, then kept one row in five.
FIX:            lean raw-SQL loader (one index query per coin per 6 h chunk, only the decision rows parsed),
                per-chunk results saved and reused, an 80-min budget that ends with a PARTIAL report, progress
                lines flushed as it goes. DB test: loads a seeded recorded market, replays, and a second run
                uses the saved chunk without loading.
GENERALIZES TO: a long server job must report what it finished before any hard limit, and save as it goes.

## 2026-12-01 — The algos stopped voting: a scheduled job on stale `main` replaced the model
TRIED:          health check after the D62 deploy.
OBSERVED:       Engine status `ensemble: model file refused: unknown model version`; combiner weights printed
                from the file had negatives (pre-D57). Edge research run 46517390031 (schedule, `main` 889c29d,
                2026-11-30 21:30 UTC) succeeded and wrote the model.
ROOT CAUSE:     scheduled workflows run from the default branch; `main` is four days behind the deployed code.
                Its refit wrote a version-4 model over the version-5 one under the same file name.
FIX:            versioned model file name (D63), test that an unversioned file can't replace the model, deploy,
                refit on the deployed commit.
GENERALIZES TO: anything a scheduled job writes must be keyed to the code that reads it; a check that
                refuses bad input is not enough if the bad input can replace the good one.

## 2026-12-02 — A merge of `main` pressed four buttons before the code review finished
TRIED:          merged `origin/main` (the other session's D62–D64) into `claude/sharp-wright-iq9cnd` and pushed
                the merge (6a42253), meaning to deploy only after clean-review.
OBSERVED:       the push started 2 · Deploy backend, 3 · Deploy frontend, 5 · Health check and Edge research
                (runs 46783121304, 46783121312, 46783121335, 46783121367). Cancelling them from the session
                failed: `POST .../actions/runs/{id}/cancel` → HTTP 403 "Resource not accessible by integration".
                The deploys went through: `DEPLOY_OK 6a42253`, migration 0008 → 0009; the next health check
                (46783502428) was HEALTH_OK with the SquawkBot desk running in paper.
ROOT CAUSE:     a button's `push` trigger fires when its request file differs across the pushed range. The
                merge brought `main`'s newer `ops/requests/*.json` into the branch, so the range contained
                request-file changes nobody made on purpose in this session.
FIX:            the deploy was checked and is healthy (above); `ops/README.md` now says to keep the branch's own
                request files in a merge commit (`git checkout HEAD -- ops/requests` before committing the
                merge) and to press buttons only with a separate commit.
GENERALIZES TO: anything that acts on "this file changed in the push" also acts on changes that arrive by merge
                or rebase; triggers keyed to file diffs need the same care as the file edits themselves.

## 2026-12-08 — Calls voided and positions not closed: one odd venue window pinned the settlement scan
TRIED:          owner: final market positions not recorded; the record not showing.
OBSERVED:       health checks: graded 5 m windows on 12-07 (Indiana) stuck at 90 from 08:11 UTC on, 15 m at 34,
                1 h at 62 by 02:00 UTC 12-08; call_records rows still written (+825 5 m in 17.8 h) but with no
                outcome; Engine markets in memory 88 → 259 → 303; 120 open paper trades.
ROOT CAUSE:     the venue resolved 151 Up/Down windows (12-06 22:50 → 12-07 01:00 UTC) with `priceToBeat: null`
                (live API, 2026-12-08). The Engine graded only with both stamps and voided only windows it
                couldn't find: these waited for ever and pinned its scan's start. The listing is ordered by
                market id and the scan stopped at 10 pages; with the venue's new range / above-below markets
                (~450 rows an hour) a replay of the listing puts the newest 5 m / 15 m windows past row 1,000
                from 07:00 UTC 12-07 and 1 h from ~21:00 — the hours the server's counts show. Missed windows
                were voided after 2 h: no graded calls, paper positions closed VOID at $0; the 151's
                positions stayed open (restored positions whose window had ended were never closed either).
FIX:            D74 — grade from the side the venue paid (`outcomePrices`), bounded resolved-only scan with
                per-window look-ups, VOID after 2 h whether found or not, close orphaned positions, a
                one-off background repair of the last 3 days. Tests in tests/test_settlement_scan.py and
                tests/api/test_resettle_db.py.
GENERALIZES TO: a wait on outside data needs a deadline in every branch, not only the "not found" one; and a
                scan whose start is set by its oldest item must not have a fixed page cap.
## 2026-12-18 — The whole site down for 8 days: the AWS account closed when its Free-plan credits ran out
TRIED:          owner: "the site seems to be broken".
OBSERVED:       the Worker's front page answers 200, every `/api/*` call 530 "Origin DNS error" for the
                CloudFront host; every scheduled 5 · Health check and Edge research run since 2026-12-10
                03:01 UTC fails at its first AWS call with `UnrecognizedClientException … security token
                included in the request is invalid`, SSM `PUBLIC_URL` / `INSTANCE_ID` empty. Last success
                2026-12-09 11:22 UTC.
ROOT CAUSE:     the AWS account was on the Free plan (D15): about $100 of credits, the server running
                `c7i-flex.large` (~$62 a month) since 2026-11-03. AWS's documented end of the Free plan
                (credits used up or 6 months) closes the account: resources stop and credentials stop
                working; content is kept 90 days. Strong evidence, not console-confirmed (no AWS access).
FIX:            owner moves to a new AWS account on the Paid plan with a budget alert (TODO §36); the
                buttons re-create the server there. The old account can still be upgraded within 90 days
                to recover its data.
GENERALIZES TO: anything with a hard spending limit needs an alert before the limit, not after it —
                the README's "decide on your AWS plan" item was a checkbox, not a warning with a date.
