#!/bin/bash
# Local CI: what must pass before anything is pushed. Runs on your machine, not on GitHub.
#
#   tools/ci.sh                 # validate every deal, gate the deals changed since origin/main
#   tools/ci.sh <ref>           # ... changed since <ref>
#   tools/ci.sh --all           # gate every deal
#
# It starts the engine release pinned in gate.yaml in Docker (and stops it again), unless
# GATE_ENGINE names one already running. JOBS sets how many deals are gated at once (default 4).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
PY=${PYTHON:-python3}
JOBS=${JOBS:-4}
since=${1:-origin/main}

"$PY" tools/test_held.py
"$PY" tools/test_class_wal.py
"$PY" tools/test_run.py
"$PY" tools/validate.py

engine=${GATE_ENGINE:-}
if [ -z "$engine" ]; then
  image=$("$PY" -c "import yaml; e=yaml.safe_load(open('gate.yaml'))['engine']; print(f\"{e['image']}:{e['version']}\")")
  port=${GATE_PORT:-5390}
  name="dml-ci-$port"
  docker rm -f "$name" >/dev/null 2>&1 || true
  # The engine listens on loopback inside its container unless told otherwise (graam-flows#233), so
  # it binds every address there, with no token: the port is published to this machine's loopback alone.
  docker run -d --rm --name "$name" --cpus 4 -e PORT=5200 -e DOTNET_PROCESSOR_COUNT=4 \
    -e BIND_ADDRESS=0.0.0.0 -e GRAAMFLOWS_ALLOW_UNAUTHENTICATED=true \
    -p "127.0.0.1:$port:5200" "$image" >/dev/null
  trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
  engine="http://127.0.0.1:$port"
  for _ in $(seq 1 60); do curl -sf "$engine/health" >/dev/null && break; sleep 2; done
  curl -sf "$engine/health" >/dev/null || { docker logs "$name" | tail -20; exit 1; }
fi

if [ "$since" = "--all" ]; then
  "$PY" tools/gate.py --check --jobs "$JOBS" --engine "$engine"
elif git cat-file -e "$since^{commit}" 2>/dev/null; then
  "$PY" tools/gate.py --check --jobs "$JOBS" --engine "$engine" --since "$since"
else
  echo "no commit $since here; gating every deal" >&2
  "$PY" tools/gate.py --check --jobs "$JOBS" --engine "$engine"
fi
