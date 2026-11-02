#!/usr/bin/env bash
# Return to the last commit that deployed successfully before the current one.
set -Eeuo pipefail
STATE=/var/lib/ticklock
cur="$(cat "$STATE/current_commit" 2>/dev/null || true)"
prev="$(grep -E ' ok$| rollback-ok$' "$STATE/deploys.log" 2>/dev/null | awk '{print $2}' | grep -v "^${cur}$" | tail -1 || true)"
if [ -z "$prev" ]; then echo "No earlier good deploy to return to."; exit 1; fi
echo "Rolling back from ${cur:-unknown} to $prev"
exec /opt/ticklock/bin/deploy.sh "$prev"
