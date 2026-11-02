#!/usr/bin/env bash
# Plain-English server health report. Exit 0 = healthy, 1 = needs attention.
set -uo pipefail
ETC=/etc/ticklock
SRC="$(readlink -f /opt/ticklock/current-src)"
COMPOSE=(docker compose --env-file "$ETC/compose.env" -f "$SRC/infra/docker-compose.yml")
QUIET=0; [ "${1:-}" = "--quiet" ] && QUIET=1
bad=0
say() { [ "$QUIET" = 1 ] || echo "$*"; }
check() { if eval "$2" >/dev/null 2>&1; then say "OK    $1"; else say "FAIL  $1 — $3"; bad=1; fi; }

check "Docker is running" "docker info" "run: sudo systemctl restart docker"
for s in db redis api engine watchdog research; do
  check "service $s is up" "[ -n \"\$(${COMPOSE[*]} ps --status running -q $s)\" ]" "run: sudo /opt/ticklock/bin/deploy.sh --local"
done
check "API answers" "curl -fsS http://127.0.0.1:8080/api/health" "see: docker compose logs api"
hb="$("${COMPOSE[@]}" exec -T redis redis-cli get ticklock:engine:heartbeat 2>/dev/null | tr -d '\r')"
now_ms=$(( $(date +%s%N) / 1000000 ))
check "Engine heartbeat fresh" "[ -n '$hb' ] && [ $(( now_ms - ${hb:-0} )) -lt 15000 ]" "see: docker compose logs engine"
disk=$(df --output=pcent / | tail -1 | tr -dc 0-9)
check "Disk below 85% full (now ${disk}%)" "[ $disk -lt 85 ]" "free space or grow the disk"
mem=$(free -m | awk '/Mem:/ {print int($7)}')
check "Free memory above 300 MB (now ${mem} MB)" "[ $mem -gt 300 ]" "consider a larger instance"
off=$(chronyc tracking 2>/dev/null | awk '/System time/ {print $4*1000}')
check "Clock offset below 50 ms (now ${off:-?} ms)" "[ -n '$off' ] && awk 'BEGIN{exit !($off < 50 && $off > -50)}'" "run: sudo systemctl restart chrony"
last=$(ls -1t /var/backups/ticklock/*.dump.enc 2>/dev/null | head -1)
check "Backup in the last 26 h" "[ -n '$last' ] && [ \$(( \$(date +%s) - \$(stat -c %Y '$last') )) -lt 93600 ]" "click 'Backup now'"
if [ -f /var/run/reboot-required ]; then say "NOTE  security updates need a reboot (plan a quiet time)"; fi
[ "$bad" = 0 ] && say "HEALTH_OK" || say "HEALTH_ATTENTION"
exit $bad
