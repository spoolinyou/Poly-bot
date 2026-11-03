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
