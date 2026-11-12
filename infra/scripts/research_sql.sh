#!/usr/bin/env bash
# Print a server script that feeds one read-only SQL file to the database container.
# Usage: research_sql.sh <sql-file> [psql options, e.g. -v pat='cp%']   (output goes to ssm_run.sh)
set -Eeuo pipefail
sql="$1"; shift
[ -f "$sql" ] || { echo "no such file: $sql" >&2; exit 2; }
if grep -qx 'TICKLOCK_SQL_EOF' "$sql"; then echo "SQL file contains the heredoc marker" >&2; exit 2; fi
# The files only SELECT (each sets default_transaction_read_only); refuse anything that writes.
if grep -Eiq '^\s*(insert|update|delete|drop|alter|truncate|create table|create index|grant|copy)\b' "$sql"; then
  echo "refusing: $sql contains a write statement" >&2; exit 2
fi
extra=""
for a in "$@"; do extra+=" $(printf '%q' "$a")"; done
cat <<HEAD
set -uo pipefail
SRC="\$(readlink -f /opt/ticklock/current-src)"
docker compose --env-file /etc/ticklock/compose.env -f "\$SRC/infra/docker-compose.yml" exec -T db \\
  psql -U ticklock -d ticklock -At -F ' | ' -v ON_ERROR_STOP=1$extra <<'TICKLOCK_SQL_EOF'
HEAD
cat "$sql"
echo 'TICKLOCK_SQL_EOF'
