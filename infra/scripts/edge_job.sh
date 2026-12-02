#!/usr/bin/env bash
# Print a server script for the edge research job (output goes to ssm_run.sh).
#   edge_job.sh <git-ref> run [--days N] [--rebuild] [--no-perp]
#   edge_job.sh <git-ref> show <section> [<section> ...]
#   edge_job.sh <git-ref> dips [--days N]
#   edge_job.sh <git-ref> flips [--days N]
#   edge_job.sh <git-ref> audit [--days N]
#   edge_job.sh <git-ref> exits [--days N]
#   edge_job.sh <git-ref> squawk [--days N] [--sweep] [--show]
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
  dips)
    while [ $# -gt 0 ]; do
      case "$1" in
        --days) [[ "${2:-}" =~ ^[0-9]{1,3}$ ]] || { echo "bad --days" >&2; exit 2; }; args+=(--days "$2"); shift 2 ;;
        --show) [[ " 5m 15m 1h 5m-model 5m-price flip " == *" ${2:-x} "* ]] || { echo "bad --show" >&2; exit 2; }; args+=(--show "$2"); shift 2 ;;
        *) echo "unknown dips option: $1" >&2; exit 2 ;;
      esac
    done ;;
  flips|audit|exits)
    while [ $# -gt 0 ]; do
      case "$1" in
        --days) [[ "${2:-}" =~ ^[0-9]{1,2}$ ]] || { echo "bad --days" >&2; exit 2; }; args+=(--days "$2"); shift 2 ;;
        *) echo "unknown $mode option: $1" >&2; exit 2 ;;
      esac
    done ;;
  squawk)
    while [ $# -gt 0 ]; do
      case "$1" in
        --days) [[ "${2:-}" =~ ^[0-9]{1,3}$ ]] || { echo "bad --days" >&2; exit 2; }; args+=(--days "$2"); shift 2 ;;
        --sweep|--show) args+=("$1"); shift ;;
        *) echo "unknown squawk option: $1" >&2; exit 2 ;;
      esac
    done ;;
  show)
    [ $# -ge 1 ] || { echo "show needs a section" >&2; exit 2; }
    SECTIONS=" summary coverage baselines lag rank_all rank_5m rank_15m rank_1h fifths models rules cheap edges edges_wf algos gaps "
    for s in "$@"; do [[ "$SECTIONS" == *" $s "* ]] || { echo "bad section: $s" >&2; exit 2; }; done
    args=("$@") ;;
  *) echo "mode must be run, show, dips, flips, audit, exits or squawk" >&2; exit 2 ;;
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
DC=(docker compose --env-file /etc/ticklock/compose.env -f "$CUR/infra/docker-compose.yml")
ROOT=/opt/ticklock/edge-src
SRC="$ROOT/${REF:0:12}"                 # one folder per commit: a running job's code is never swapped
mkdir -p "$ROOT"
exec 8>/var/lock/ticklock-edge-src.lock
flock -w 600 8 || { echo "timed out waiting to prepare the research code"; exit 1; }
if [ ! -d "$SRC/backend/ticklock" ]; then
  REPO="$ROOT/.repo"
  if [ ! -d "$REPO/.git" ]; then
    git init --quiet "$REPO"
    git -C "$REPO" remote add origin "$(git -C "$CUR" remote get-url origin)"
  fi
  if ! git -C "$REPO" cat-file -e "${REF}^{commit}" 2>/dev/null; then
    token="$(aws ssm get-parameter --name /ticklock/research/git-token --with-decryption --query Parameter.Value --output text 2>/dev/null || true)"
    if [ -n "$token" ]; then
      GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraheader \
        GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$token" | base64 -w0)" \
        git -C "$REPO" fetch --quiet --force --depth 50 origin "$REF"
    else
      git -C "$REPO" fetch --quiet --force --depth 50 origin "$REF"
    fi
  fi
  tmp="$SRC.tmp.$$"; rm -rf "$tmp"; mkdir -p "$tmp"
  git -C "$REPO" archive "$REF" backend/ticklock | tar -x -C "$tmp"
  chmod -R a+rX "$tmp"
  mv "$tmp" "$SRC"
  # keep the five newest commits' code; the shared history is compacted now and then
  ls -1dt "$ROOT"/*/ 2>/dev/null | tail -n +6 | xargs -r rm -rf
  git -C "$REPO" gc --quiet --prune=now 2>/dev/null || true
fi
flock -u 8
export EDGE_SRC="$SRC"
# The research container signs in as a role that can only read (SELECT, read-only by default), with a
# password made for this run alone: a bug in research code cannot write to the live database.
RO_PW="$(openssl rand -hex 24)"
"${DC[@]}" exec -T db psql -U ticklock -d ticklock -q -v ON_ERROR_STOP=1 -v pw="$RO_PW" <<'SQL' >/dev/null
SELECT format('CREATE ROLE ticklock_research LOGIN PASSWORD %L', :'pw')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ticklock_research') \gexec
SELECT format('ALTER ROLE ticklock_research LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE', :'pw') \gexec
ALTER ROLE ticklock_research SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE ticklock TO ticklock_research;
GRANT USAGE ON SCHEMA public TO ticklock_research;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO ticklock_research;
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = '_timescaledb_internal') THEN
    EXECUTE 'GRANT USAGE ON SCHEMA _timescaledb_internal TO ticklock_research';
    EXECUTE 'GRANT SELECT ON ALL TABLES IN SCHEMA _timescaledb_internal TO ticklock_research';
  END IF;
END $$;
SQL
export EDGE_DATABASE_URL="postgresql+asyncpg://ticklock_research:${RO_PW}@db:5432/ticklock"
# The container definition always comes from the deployed checkout, never from the commit studied.
EDGE=("${DC[@]}" -f "$CUR/infra/docker-compose.edge.yml" --profile edge run --rm --no-deps -T -e EDGE_DATABASE_URL edge
      python -m ticklock.research.edge)
lock_password() {
  "${DC[@]}" exec -T db psql -U ticklock -d ticklock -q -c "ALTER ROLE ticklock_research NOLOGIN" >/dev/null 2>&1 || true
}
trap lock_password EXIT
if [ "$MODE" = run ]; then
  echo "edge research: commit ${REF:0:12}, options: ${ARGS[*]:-none}"
  "${EDGE[@]}" run "${ARGS[@]}"
elif [ "$MODE" = squawk ]; then
  echo "SquawkBot backtest: commit ${REF:0:12}, options: ${ARGS[*]:-none}"
  "${EDGE[@]}" squawk "${ARGS[@]}" | fold -w 900
elif [ "$MODE" = dips ]; then
  echo "dips after calls: commit ${REF:0:12}, options: ${ARGS[*]:-none}"
  "${EDGE[@]}" dips "${ARGS[@]}" | fold -w 900
elif [ "$MODE" = exits ]; then
  echo "exit study: commit ${REF:0:12}, options: ${ARGS[*]:-none}"
  "${EDGE[@]}" exits "${ARGS[@]}" | fold -w 900
elif [ "$MODE" = audit ]; then
  echo "paper-fill audit: commit ${REF:0:12}, options: ${ARGS[*]:-none}"
  "${EDGE[@]}" audit "${ARGS[@]}" | fold -w 900
elif [ "$MODE" = flips ]; then
  echo "flip study: commit ${REF:0:12}, options: ${ARGS[*]:-none}"
  "${EDGE[@]}" flips "${ARGS[@]}" | fold -w 900
else
  for s in "${ARGS[@]}"; do
    echo "=== $s ==="
    "${EDGE[@]}" show "$s" | fold -w 900
  done
fi
BODY
