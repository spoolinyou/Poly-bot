#!/usr/bin/env bash
# Compose smoke test: build the backend image, start the whole stack offline on recorded
# venue responses (VENUE_MODE=fixtures, internal-only network) and check that it comes up.
# Usage: infra/tests/compose_smoke.sh   (needs Docker; CI runs it in the 'compose-smoke' job)
set -Eeuo pipefail
cd "$(dirname "$0")/../.."
tmp="$(mktemp -d)"
cat > "$tmp/app.env" <<ENV
TICKLOCK_ENV=test
SESSION_SECRET=$(openssl rand -hex 32)
COOKIE_SECURE=false
ENV
export TICKLOCK_ENV_FILE="$tmp/app.env" POSTGRES_PASSWORD="$(openssl rand -hex 16)" \
       TICKLOCK_IMAGE_TAG=smoke TICKLOCK_GIT_COMMIT="$(git rev-parse --short HEAD 2>/dev/null || echo smoke)"
C=(docker compose -p ticklock-smoke -f infra/docker-compose.yml -f infra/docker-compose.fixtures.yml)
fail() { echo "SMOKE_FAIL: $*"; exit 1; }
cleanup() {
  rc=$?
  if [ "$rc" -ne 0 ]; then "${C[@]}" ps -a || true; "${C[@]}" logs --tail 60 || true; fi
  "${C[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$tmp"
  exit "$rc"
}
trap cleanup EXIT
psql_q() { "${C[@]}" exec -T db psql -U ticklock -d ticklock -At -c "$1"; }

# Registries rate-limit shared runners ("toomanyrequests"): pull with retries first.
for i in 1 2 3 4 5; do "${C[@]}" pull -q db redis && break; sleep $((i * 15)); done
"${C[@]}" build ${SMOKE_BUILD_ARGS:-}
"${C[@]}" up -d

det=""
for _ in $(seq 1 60); do
  det="$("${C[@]}" exec -T api curl -fsS http://127.0.0.1:8080/api/health/details 2>/dev/null || true)"
  echo "$det" | tr -d ' ' | grep -q '"engine":"ok"' && break
  sleep 3
done
echo "health/details: $det"
echo "$det" | tr -d ' ' | grep -q '"engine":"ok"' || fail "engine heartbeat not ok within 180 s"
# Soak past one more discovery cycle (20 s) and the watchdog's 30 s start-up grace.
sleep 35
"${C[@]}" exec -T api curl -fsS http://127.0.0.1:8080/api/health/details | tr -d ' ' | grep -q '"engine":"ok"' \
  || fail "engine heartbeat went stale during the soak"
# The watchdog reports a lost heartbeat as WARN in paper mode, CRITICAL when live: match the text.
dm="$(psql_q "SELECT count(*) FROM events WHERE category='RISK' AND summary LIKE '%Engine heartbeat lost%'")"
[ "$dm" = "0" ] || fail "the dead-man watchdog reported a lost heartbeat"

for s in api engine watchdog research; do
  [ -n "$("${C[@]}" ps --status running -q "$s")" ] || fail "service $s is not running"
done

markets="$(psql_q "SELECT count(*) FROM markets")"
echo "markets discovered from fixtures: $markets"
[ "${markets:-0}" -gt 0 ] || fail "no markets discovered from the recorded responses"

psql_q "SELECT count(*) FROM events WHERE summary LIKE '%starting in paper mode%'" | grep -qv '^0$' \
  || fail "engine start event missing"
orders="$(psql_q "SELECT count(*) FROM orders")"
[ "$orders" = "0" ] || fail "fixtures mode recorded $orders orders (expected none)"
crashed="$(psql_q "SELECT count(*) FROM events WHERE summary LIKE 'Engine task % failed'")"
if [ "$crashed" != "0" ]; then
  psql_q "SELECT summary, left(reason, 200) FROM events WHERE summary LIKE 'Engine task % failed' LIMIT 5"
  fail "$crashed engine task failures"
fi

# Recorded index prices are old, so the stale-feed hard rule must halt those markets.
stale=0
for _ in $(seq 1 20); do      # the Engine's feed check starts after a 30 s grace, then runs every 10 s
  stale="$(psql_q "SELECT count(*) FROM events WHERE category='FEED' AND summary LIKE 'Required feed index:% is stale%HALTED'")"
  [ "${stale:-0}" -gt 0 ] && break
  sleep 3
done
[ "${stale:-0}" -gt 0 ] || fail "stale recorded index data did not halt trading"

# The network is internal-only: the venue must be unreachable from inside the stack.
if "${C[@]}" exec -T api curl -s -m 5 -o /dev/null https://gateway.polymarket.us/v1/markets; then
  fail "the stack reached the internet; it is supposed to be offline"
fi
echo "events by severity:"; psql_q "SELECT severity, count(*) FROM events GROUP BY 1 ORDER BY 1"
echo "non-INFO events:"; psql_q "SELECT category, severity, left(summary, 100), left(reason, 160) FROM events WHERE severity <> 'INFO' ORDER BY ts LIMIT 20"
echo "COMPOSE_SMOKE_OK"
