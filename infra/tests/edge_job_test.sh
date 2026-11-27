#!/usr/bin/env bash
# The edge research button builds a server script from a commit id and a fixed list of options.
# These checks prove a request can't smuggle anything else in, and that what it prints is valid bash.
set -Eeuo pipefail
cd "$(dirname "$0")/../.."
J=infra/scripts/edge_job.sh
REF=0123456789abcdef0123456789abcdef01234567
fail() { echo "FAIL: $*" >&2; exit 1; }

bash "$J" "$REF" run --days 30 --rebuild > /tmp/edge_run.sh
bash -n /tmp/edge_run.sh || fail "run script is not valid bash"
grep -qx "ARGS=(--days 30 --rebuild)" /tmp/edge_run.sh || fail "run options not passed through"
grep -q "flock -w 600 8" /tmp/edge_run.sh || fail "code preparation is not locked"
grep -q 'SRC="$ROOT/${REF:0:12}"' /tmp/edge_run.sh || fail "each commit must get its own code folder"
grep -q "ticklock_research" /tmp/edge_run.sh || fail "the job must sign in as the read-only role"
grep -q '"$CUR/infra/docker-compose.edge.yml"' /tmp/edge_run.sh || fail "container definition must come from the deployed checkout"
if grep -q 'SRC/infra/docker-compose.edge.yml' /tmp/edge_run.sh; then fail "container definition taken from the studied commit"; fi
if grep -q "POSTGRES_PASSWORD" infra/docker-compose.edge.yml; then fail "the research container must not get the main database password"; fi
grep -q "fcntl.flock" backend/ticklock/research/edge/pipeline.py || fail "a run must be locked against a second run"
grep -q -- "--profile edge run --rm --no-deps" /tmp/edge_run.sh || fail "job must run in the throwaway container"
bash "$J" "$REF" run > /tmp/edge_run0.sh && bash -n /tmp/edge_run0.sh || fail "run without options"
bash "$J" "$REF" show summary rank_all > /tmp/edge_show.sh
bash -n /tmp/edge_show.sh || fail "show script is not valid bash"
grep -qx "ARGS=(summary rank_all)" /tmp/edge_show.sh || fail "show sections not passed through"

bash "$J" "$REF" dips --days 20 > /tmp/edge_dips.sh
bash -n /tmp/edge_dips.sh || fail "dips script is not valid bash"
grep -qx "ARGS=(--days 20)" /tmp/edge_dips.sh || fail "dips options not passed through"
grep -q "ticklock_research" /tmp/edge_dips.sh || fail "dips must sign in as the read-only role"

rejects() { if bash "$J" "$@" >/dev/null 2>&1; then fail "accepted: $*"; fi; }
rejects main run
rejects "$REF" nope
rejects "$REF" run --days x
rejects "$REF" run --days "30;id"
rejects "$REF" run --days 30 ";id"
rejects "$REF" run --rm
rejects "$REF" show
rejects "$REF" show "summary;id"
rejects "$REF" show notasection
rejects "$REF" show '$(id)'
rejects "${REF}0" run
rejects "$REF" run "; rm -rf /"
rejects "$REF" dips --rebuild
rejects "$REF" dips --days '1;id'
rejects "$REF" dips summary
rejects "$REF" dips --show '1h;id'
bash "$J" "$REF" dips --show 5m-model > /tmp/edge_dshow.sh && grep -qx "ARGS=(--show 5m-model)" /tmp/edge_dshow.sh || fail "dips --show not passed through"
if grep -q "env_file" infra/docker-compose.edge.yml; then fail "the research container must not get app.env"; fi
echo "edge_job_test: ok"
