#!/usr/bin/env bash
# Print a server script for the edge research job (output goes to ssm_run.sh).
#   edge_job.sh <git-ref> run [--days N] [--rebuild] [--no-perp]
#   edge_job.sh <git-ref> show <section> [<section> ...]
# The server script checks <git-ref> out into /opt/ticklock/edge-src (separate from the checkout the
# running services use) and runs `python -m ticklock.research.edge` from it in a throwaway container
# (infra/docker-compose.edge.yml). Arguments are checked against a fixed list here, so a request
# file cannot smuggle a command in.
set -Eeuo pipefail
ref="$1"; mode="$2"; shift 2
[[ "$ref" =~ ^[0-9a-f]{40}$ ]] || { echo "ref must be a full commit id" >&2; exit 2; }
args=()
case "$mode" in
  run)
    while [ $# -gt 0 ]; do
      case "$1" in
        --days) [[ "${2:-}" =~ ^[0-9]{1,3}$ ]] || { echo "bad --days" >&2; exit 2; }; args+=(--days "$2"); shift 2 ;;
        --rebuild|--no-perp) args+=("$1"); shift ;;
        *) echo "unknown run option: $1" >&2; exit 2 ;;
      esac
    done ;;
  show)
    [ $# -ge 1 ] || { echo "show needs a section" >&2; exit 2; }
    for s in "$@"; do [[ "$s" =~ ^[a-z0-9_]{2,16}$ ]] || { echo "bad section: $s" >&2; exit 2; }; done
    args=("$@") ;;
  *) echo "mode must be run or show" >&2; exit 2 ;;
esac

cat <<HEAD
set -Eeuo pipefail
REF=$ref
MODE=$mode
ARGS=(${args[*]:-})
HEAD
cat <<'BODY'
tok="$(curl -fsS -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')"
AWS_REGION="$(curl -fsS -H "X-aws-ec2-metadata-token: $tok" http://169.254.169.254/latest/meta-data/placement/region)"
export AWS_REGION AWS_DEFAULT_REGION="$AWS_REGION"
CUR="$(readlink -f /opt/ticklock/current-src)"
SRC=/opt/ticklock/edge-src
if [ ! -d "$SRC/.git" ]; then
  git init --quiet "$SRC"
  git -C "$SRC" remote add origin "$(git -C "$CUR" remote get-url origin)"
fi
if ! git -C "$SRC" cat-file -e "${REF}^{commit}" 2>/dev/null; then
  token="$(aws ssm get-parameter --name /ticklock/deploy/git-token --with-decryption --query Parameter.Value --output text 2>/dev/null || true)"
  if [ -n "$token" ]; then
    git -C "$SRC" -c "http.extraheader=AUTHORIZATION: basic $(printf 'x-access-token:%s' "$token" | base64 -w0)" fetch --quiet --force --depth 50 origin "$REF"
  else
    git -C "$SRC" fetch --quiet --force --depth 50 origin "$REF"
  fi
fi
git -C "$SRC" checkout --quiet --force --detach "$REF"
chmod -R a+rX "$SRC/backend/ticklock" "$SRC/infra"
export EDGE_SRC="$SRC"
EDGE=(docker compose --env-file /etc/ticklock/compose.env -f "$CUR/infra/docker-compose.yml"
      -f "$SRC/infra/docker-compose.edge.yml" --profile edge run --rm --no-deps -T edge
      python -m ticklock.research.edge)
if [ "$MODE" = run ]; then
  exec 9>/var/lock/ticklock-edge.lock
  flock -n 9 || { echo "another edge research run is in progress"; exit 1; }
  echo "edge research: commit ${REF:0:12}, options: ${ARGS[*]:-none}"
  "${EDGE[@]}" run "${ARGS[@]}"
else
  for s in "${ARGS[@]}"; do
    echo "=== $s ==="
    "${EDGE[@]}" show "$s" | cut -c1-900
  done
fi
BODY
