#!/usr/bin/env bash
# Run a shell script on the TickLock server through AWS Systems Manager (no SSH) and
# wait for it. Usage: ssm_run.sh <instance-id> <script-file> [timeout-seconds]
# Prints the command's output (stdout + stderr, up to SSM's 24 KB limit) and exits with its status.
set -Eeuo pipefail
iid="$1"; script="$2"; timeout="${3:-3600}"
params="$(jq -n --rawfile s "$script" --arg t "$timeout" '{commands: ($s | split("\n")), executionTimeout: [$t]}')"
cid="$(aws ssm send-command --instance-ids "$iid" --document-name AWS-RunShellScript \
  --comment "TickLock ${GITHUB_WORKFLOW:-ops} ${GITHUB_RUN_ID:-}" --timeout-seconds 600 \
  --parameters "$params" --query Command.CommandId --output text)"
echo "SSM command $cid sent to $iid"
deadline=$(( $(date +%s) + timeout + 120 ))
status=Pending
while [ "$(date +%s)" -lt "$deadline" ]; do
  sleep 10
  status="$(aws ssm get-command-invocation --command-id "$cid" --instance-id "$iid" --query Status --output text 2>/dev/null || echo Pending)"
  case "$status" in Success|Failed|Cancelled|TimedOut) break ;; esac
done
out="$(aws ssm get-command-invocation --command-id "$cid" --instance-id "$iid" --output json 2>/dev/null || echo '{}')"
echo "----- server output (status: $status) -----"
echo "$out" | jq -r '.StandardOutputContent // ""'
err="$(echo "$out" | jq -r '.StandardErrorContent // ""')"
if [ -n "$err" ]; then echo "----- server errors -----"; echo "$err" | tail -60; fi
echo "$out" | jq -r '.StandardOutputContent // ""' > "${SSM_OUTPUT_FILE:-/dev/null}"
[ "$status" = "Success" ]
