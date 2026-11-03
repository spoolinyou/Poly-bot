#!/usr/bin/env bash
# Control-flow tests for infra/scripts/cfn_deploy.sh against a fake AWS CLI (no AWS calls).
set -Eeuo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin"; cp "$root/infra/tests/fake-aws" "$work/bin/aws"
S="$work/state"; fails=0
reset() { rm -rf "$S"; mkdir -p "$S/ssm"; echo x > "$S/ssm/_ticklock_generated_ORIGIN_SECRET_CLOUDFRONT"; }
run() {
  (cd "$root" && PATH="$work/bin:$PATH" MOCK_STATE="$S" AWS_REGION=us-east-1 INSTANCE_TYPE=t3.medium \
    FREE_PLAN_INSTANCE_TYPE=c7i-flex.large DISK_GB=60 GITHUB_ENV="$S/github_env" GITHUB_STEP_SUMMARY="$S/summary.md" \
    AWS_PLAN_OVERRIDE="${1:-auto}" bash infra/scripts/cfn_deploy.sh) > "$S/out.log" 2>&1
}
check() { if eval "$2"; then echo "ok   - $1"; else echo "FAIL - $1"; sed 's/^/       /' "$S/out.log" | tail -15; fails=$((fails + 1)); fi; }

reset; run || true
check "new Free-plan account: falls back to c7i-flex.large" \
  '[ "$(tail -1 "$S/deploys.log")" = "DEPLOY type=c7i-flex.large az=us-east-1b" ] && grep -qx free "$S/ssm/_ticklock_config_AWS_PLAN"'
check "new Free-plan account: rolled-back stack removed before retry" 'grep -q "delete-stack" "$S/calls.log"'
check "exports the instance type used" 'grep -qx INSTANCE_TYPE_USED=c7i-flex.large "$S/github_env"'

: > "$S/deploys.log"; : > "$S/calls.log"; run
check "re-run on a healthy stack: updates in place, keeps its AZ, no deletes" \
  '[ "$(cat "$S/deploys.log")" = "DEPLOY type=c7i-flex.large az=us-east-1b" ] && ! grep -q "delete-" "$S/calls.log"'

: > "$S/deploys.log"; : > "$S/calls.log"; run paid
check "aws_plan=paid but AWS still refuses: update rolls back, falls back, never deletes" \
  '[ "$(head -1 "$S/deploys.log")" = "DEPLOY type=t3.medium az=us-east-1b" ] && [ "$(tail -1 "$S/deploys.log")" = "DEPLOY type=c7i-flex.large az=us-east-1b" ] && ! grep -q "delete-" "$S/calls.log"'

echo DELETE_FAILED > "$S/status"; : > "$S/calls.log"
if run; then rc=0; else rc=$?; fi
check "a DELETE_FAILED stack (may hold data) is never deleted" '[ "$rc" -ne 0 ] && ! grep -q "delete-" "$S/calls.log"'

reset; echo ROLLBACK_COMPLETE > "$S/status"
printf '2026-11-02T17:45:11\tInstance\tCREATE_FAILED\tThe specified instance type is not eligible for Free Tier.\n' > "$S/events"
echo us-east-1a > "$S/ssm/_ticklock_config_AVAILABILITY_ZONE"; run
check "failed first create from an earlier run: plan learned, AZ re-chosen for the new type" \
  '[ "$(cat "$S/deploys.log")" = "DEPLOY type=c7i-flex.large az=us-east-1b" ]'

[ "$fails" -eq 0 ] && echo "cfn_deploy: all tests passed" || { echo "cfn_deploy: $fails failed"; exit 1; }
