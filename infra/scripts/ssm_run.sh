#!/usr/bin/env bash
# Run a shell script on the TickLock server through AWS Systems Manager (no SSH) and
# wait for it. Usage: ssm_run.sh <instance-id> <script-file> [timeout-seconds]
# Prints the command's output (stdout + stderr, up to SSM's 24 KB limit) and exits with its status.
#
# AWS-RunShellScript runs commands with /bin/sh (dash on Ubuntu), and SSM returns only the
# first 24,000 characters of output. So the script travels base64-encoded, runs under bash,
# and its full output goes to a root-only log on the server; SSM gets the last 150 lines,
# which hold the result markers (TICKLOCK_INSTALL_OK, DEPLOY_OK, ...).
set -Eeuo pipefail
iid="$1"; script="$2"; timeout="${3:-3600}"
b64="$(base64 -w0 < "$script")"
# Only the log is private (umask in a subshell); the script itself runs with the normal umask 022,
# so files it creates (the git checkout, built images) stay readable by the service users.
wrapper="umask 022; log=/var/log/ticklock/ssm/\$(date -u +%Y%m%dT%H%M%SZ)-\$\$.log; \
(umask 077; mkdir -p /var/log/ticklock/ssm; : > \"\$log\"); \
f=\$(mktemp /tmp/ticklock-ssm.XXXXXX) && echo '$b64' | base64 -d > \"\$f\" && bash \"\$f\" >> \"\$log\" 2>&1; rc=\$?; \
rm -f \"\$f\"; tail -n 150 \"\$log\"; echo \"(full log on the server: \$log)\"; \
ls -1t /var/log/ticklock/ssm/*.log 2>/dev/null | tail -n +31 | xargs -r rm -f; exit \$rc"
params="$(jq -n --arg c "$wrapper" --arg t "$timeout" '{commands: [$c], executionTimeout: [$t]}')"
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
