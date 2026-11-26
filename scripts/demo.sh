#!/usr/bin/env bash
# Full local demo, no Jira/OpenAI/Docker: fake Jira webhook -> plan -> 2 approvals -> real Locust run -> results.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
export DATABASE_URL=sqlite:///./local.db API_KEY=k JIRA_WEBHOOK_SECRET=s FAKE_LLM=${FAKE_LLM-1}
# the demo target needs a bearer token; the secret stays in the environment, never in a plan
export TARGET_ORDERS_API_AUTH_TYPE=bearer TARGET_ORDERS_API_AUTH_ENV=DEMO_ORDERS_TOKEN DEMO_ORDERS_TOKEN=demo-token
if [ "${1:-}" = scenario ]; then
  # login + cart + pay with per-user test accounts; the token comes from the login step, not from config
  export FAKE_SCENARIO=1 TARGET_ORDERS_API_AUTH_TYPE=none TARGET_ORDERS_API_SANDBOX=1 \
         TARGET_ORDERS_API_USERS_FILE=scripts/demo_users.csv
fi
# the plan is checked against this OpenAPI document (unknown endpoints rejected, missing bodies filled in)
export TARGET_ORDERS_API_OPENAPI_URL=scripts/demo_openapi.json
# small limits so a laptop can run whatever plan the LLM proposes
export TARGET_ORDERS_API_MAX_TPS=${TARGET_ORDERS_API_MAX_TPS-20} TARGET_ORDERS_API_MAX_DURATION_SECONDS=${TARGET_ORDERS_API_MAX_DURATION_SECONDS-90}
for port in 8000 9000 9090 9100; do
  if lsof -nP -iTCP:$port -sTCP:LISTEN >/dev/null 2>&1; then
    echo "port $port is busy (another demo still running?). Stop it first." >&2; exit 1
  fi
done
rm -f local.db
PROMDIR=$(mktemp -d)
cleanup() {
  kill "$API" "$TGT" ${PROM:+"$PROM"} 2>/dev/null || true
  wait "$API" "$TGT" ${PROM:+"$PROM"} 2>/dev/null || true   # so the ports are free when this returns (a second demo right after starts cleanly)
  rm -rf local.db "$PROMDIR"
}
trap cleanup EXIT
$PY scripts/dummy_target.py & TGT=$!
if command -v prometheus >/dev/null; then
  prometheus --config.file=infrastructure/prometheus/prometheus.yml --storage.tsdb.path="$PROMDIR" \
    --web.listen-address=127.0.0.1:9090 >/tmp/prometheus.log 2>&1 & PROM=$!
  export PROMETHEUS_URL=http://localhost:9090
else
  echo "prometheus not installed (brew install prometheus): infrastructure metrics skipped"
fi
.venv/bin/uvicorn app.main:app --port 8000 >/tmp/aipts.log 2>&1 & API=$!
sleep 5
$PY scripts/fake_jira.py PERF-1; echo
B=localhost:8000/api/v1/test-runs/perf-PERF-1
call() { curl -s -H "X-API-Key: k" -H "Content-Type: application/json" "$@"; echo; }
for i in $(seq 30); do
  s=$(call $B | $PY -c "import sys,json;print(json.load(sys.stdin)['status'])")
  [ "$s" != created ] && break; sleep 2
done
echo "status after planning: $s"
for step in approve-plan approve-execution start; do
  echo "== $step"; call -X POST -d '{"approved_by":"mike"}' $B/$step | cut -c1-120
done
DUR=$(call $B/plan | $PY -c "import sys,json;d=json.load(sys.stdin);print(sum(x['duration_seconds'] for x in d['stages']), max(x['target_tps'] for x in d['stages']))")
echo "== plan: total seconds / peak TPS = $DUR (run waits that long + 60s)"
WAIT=$(( ${DUR% *} + 60 ))
for i in $(seq $(( WAIT / 3 ))); do
  s=$(call $B | $PY -c "import sys,json;print(json.load(sys.stdin)['status'])")
  [ "$s" = finished ] || [ "$s" = failed ] && break; sleep 3
done
echo "final status: $s"; echo "== results"; call $B/results
echo "== report"; curl -s -H "X-API-Key: k" $B/report
