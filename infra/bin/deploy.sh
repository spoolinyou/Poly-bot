#!/usr/bin/env bash
# Deploy a git ref without losing data: fetch → build → migrate → restart → health check.
# On a failed health check it rolls back to the last good commit automatically.
#   deploy.sh <ref>     fetch <ref> from GitHub (token from SSM /ticklock/deploy/git-token)
#   deploy.sh --local   deploy what is checked out (install.sh)
set -Eeuo pipefail
ETC=/etc/ticklock
STATE=/var/lib/ticklock
SRC="$(readlink -f /opt/ticklock/current-src)"
COMPOSE=(docker compose --env-file "$ETC/compose.env" -f "$SRC/infra/docker-compose.yml")
REF="${1:---local}"
mkdir -p "$STATE"
prev="$(cat "$STATE/current_commit" 2>/dev/null || true)"
log() { printf '[deploy %s] %s\n' "$(date -u +%T)" "$*"; }

fetch_ref() {
  local ref="$1" token region
  # A commit that is already here (every earlier deploy is) needs no network: rollbacks work offline.
  if git -C "$SRC" cat-file -e "${ref}^{commit}" 2>/dev/null; then
    git -C "$SRC" checkout --force --detach "$ref"
    return 0
  fi
  region="${AWS_REGION:-$(curl -fsS -H "X-aws-ec2-metadata-token: $(curl -fsS -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')" http://169.254.169.254/latest/meta-data/placement/region)}"
  token="$(aws ssm get-parameter --region "$region" --name /ticklock/deploy/git-token --with-decryption --query Parameter.Value --output text 2>/dev/null || true)"
  if [ -n "$token" ]; then
    git -C "$SRC" -c "http.extraheader=AUTHORIZATION: basic $(printf 'x-access-token:%s' "$token" | base64 -w0)" fetch --force --depth 50 origin "$ref"
  else
    git -C "$SRC" fetch --force --depth 50 origin "$ref"
  fi
  git -C "$SRC" checkout --force --detach FETCH_HEAD
}

healthy() {
  local i
  for i in $(seq 1 45); do
    if curl -fsS http://127.0.0.1:8080/api/health >/dev/null 2>&1; then
      hb="$("${COMPOSE[@]}" exec -T redis redis-cli get ticklock:engine:heartbeat 2>/dev/null | tr -d '\r' || true)"
      now_ms=$(( $(date +%s%N) / 1000000 ))
      if [ -n "$hb" ] && [ $(( now_ms - hb )) -lt 15000 ]; then return 0; fi
    fi
    sleep 4
  done
  return 1
}

roll_out() {
  bash /opt/ticklock/bin/render-env.sh
  log "building images for $(git -C "$SRC" rev-parse --short HEAD)"
  "${COMPOSE[@]}" build --pull=false
  log "running database migrations"
  "${COMPOSE[@]}" up -d db redis
  "${COMPOSE[@]}" run --rm migrate
  log "restarting services"
  "${COMPOSE[@]}" up -d --remove-orphans api engine watchdog research
}

if [ "$REF" != "--local" ]; then
  log "fetching $REF"
  fetch_ref "$REF"
fi
target="$(git -C "$SRC" rev-parse HEAD)"
log "deploying $target (previous: ${prev:-none})"
if roll_out && healthy; then
  echo "$target" > "$STATE/current_commit"
  printf '%s %s ok\n' "$(date -u +%FT%TZ)" "$target" >> "$STATE/deploys.log"
  "${COMPOSE[@]}" image prune -f >/dev/null 2>&1 || true
  log "DEPLOY_OK $target"
  exit 0
fi
log "health check failed for $target"
printf '%s %s failed\n' "$(date -u +%FT%TZ)" "$target" >> "$STATE/deploys.log"
if [ -n "$prev" ] && [ "$prev" != "$target" ]; then
  log "rolling back to $prev"
  git -C "$SRC" checkout --force --detach "$prev" 2>/dev/null || fetch_ref "$prev"
  if roll_out && healthy; then
    printf '%s %s rollback-ok\n' "$(date -u +%FT%TZ)" "$prev" >> "$STATE/deploys.log"
    log "ROLLBACK_OK $prev"
  else
    log "ROLLBACK_FAILED $prev"
  fi
fi
"${COMPOSE[@]}" ps
"${COMPOSE[@]}" logs --tail 60 api engine 2>&1 | tail -120
exit 1
