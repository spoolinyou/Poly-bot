#!/usr/bin/env bash
# Writes /etc/ticklock/app.env (service secrets + config) and /etc/ticklock/compose.env
# (values Docker Compose needs). Secrets come from AWS SSM Parameter Store:
#   /ticklock/app/<NAME>        synced from GitHub secrets by "1 · Set up server"
#   /ticklock/generated/<NAME>  generated once by "1 · Set up server" (DB password, session key, ...)
#   /ticklock/config/<NAME>     non-secret values the workflow computes (e.g. PUBLIC_URL)
# --test writes throwaway values (CI container test; no AWS).
set -Eeuo pipefail
ETC=/etc/ticklock
REPO_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd)"
[ -f "$REPO_DIR/config/deploy.env" ] || REPO_DIR=/opt/ticklock/current-src
TEST=0; [ "${1:-}" = "--test" ] && TEST=1
umask 077
install -d -m 0700 "$ETC"
tmp="$(mktemp "$ETC/.app.env.XXXXXX")"

quote() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }
put() { printf '%s=%s\n' "$1" "$(quote "$2")" >> "$tmp"; }

# Non-secret settings checked into the repo
while IFS='=' read -r k v; do
  [[ -z "$k" || "$k" =~ ^# ]] && continue
  put "$k" "$v"
done < "$REPO_DIR/config/deploy.env"
put TICKLOCK_ENV prod
put UPLOADS_DIR /var/lib/ticklock/uploads
put DATA_DIR /var/lib/ticklock/data

if [ "$TEST" = 1 ]; then
  for k in SESSION_SECRET POSTGRES_PASSWORD ORIGIN_SECRET_CLOUDFRONT ORIGIN_SECRET_WORKER BACKUP_KEY; do
    put "$k" "test-$(openssl rand -hex 16)"
  done
  put TICKLOCK_PUBLIC_URL "http://localhost:8080"
else
  if [ -z "${AWS_REGION:-}" ]; then
    tok="$(curl -fsS -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')"
    AWS_REGION="$(curl -fsS -H "X-aws-ec2-metadata-token: $tok" http://169.254.169.254/latest/meta-data/placement/region)"
  fi
  export AWS_REGION AWS_DEFAULT_REGION="$AWS_REGION"
  for path in /ticklock/app/ /ticklock/generated/ /ticklock/config/; do
    aws ssm get-parameters-by-path --path "$path" --recursive --with-decryption --output json \
      --query 'Parameters[].[Name,Value]' | jq -r '.[] | @tsv' | while IFS=$'\t' read -r name value; do
        key="${name##*/}"
        [ "$key" = "PUBLIC_URL" ] && key=TICKLOCK_PUBLIC_URL
        printf '%s=%s\n' "$key" "$(quote "$value")" >> "$tmp"
      done
  done
fi
chmod 600 "$tmp"
mv -f "$tmp" "$ETC/app.env"

# Values Compose itself needs (variable substitution in docker-compose.yml)
get() { grep -m1 "^$1=" "$ETC/app.env" | cut -d= -f2- | sed "s/^'//; s/'$//"; }
commit="$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || echo unknown)"
{
  echo "POSTGRES_PASSWORD=$(get POSTGRES_PASSWORD)"
  echo "TICKLOCK_GIT_COMMIT=$commit"
  echo "TICKLOCK_IMAGE_TAG=${commit:0:12}"
  echo "TICKLOCK_ENV_FILE=$ETC/app.env"
} > "$ETC/compose.env"
chmod 600 "$ETC/compose.env"
get BACKUP_KEY > "$ETC/backup.key"; chmod 600 "$ETC/backup.key"
# DATABASE_URL for the services (compose also sets it; this keeps CLI tools consistent)
if ! grep -q '^DATABASE_URL=' "$ETC/app.env"; then
  printf "DATABASE_URL='postgresql+asyncpg://ticklock:%s@db:5432/ticklock'\n" "$(get POSTGRES_PASSWORD)" >> "$ETC/app.env"
fi
echo "render-env: $(grep -c . "$ETC/app.env") settings written (values not shown)"
