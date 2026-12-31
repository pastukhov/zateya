#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
scratch=$(mktemp -d /tmp/zateya-worker-smoke.XXXXXXXX)
project="zateya-worker-smoke-${scratch##*.}"
project=${project,,}
export ZATEYA_INDEX_SMOKE_IMAGE="${ZATEYA_INDEX_SMOKE_IMAGE:-zateya-voice-gateway:latest}"

# Disposable passwords, independent from the invoking shell and production.
export ZATEYA_PG_BACKEND_PASSWORD=$(printf 'x%.0s' {1..64})
export ZATEYA_PG_SEMANTIC_PASSWORD=$(printf 'z%.0s' {1..64})
export ZATEYA_PG_WORKER_A=$(printf 'a%.0s' {1..32})
export ZATEYA_PG_WORKER_B=$(printf 'b%.0s' {1..32})

# Reuse the production service definition with isolated paths and a fresh volume.
cp "$root/docker-compose.yml" "$scratch/docker-compose.yml"
cat > "$scratch/override.yml" <<'YAML'
services:
  backend:
    environment:
      ZATEYA_DISPOSABLE_TEST: "1"
    image: ${ZATEYA_INDEX_SMOKE_IMAGE}
    network_mode: none
    ports: !reset []
  postgres:
    image: ${ZATEYA_INDEX_SMOKE_IMAGE}
  knowledge-semantic:
    environment:
      ZATEYA_DISPOSABLE_TEST: "1"
    image: ${ZATEYA_INDEX_SMOKE_IMAGE}
    network_mode: none
  knowledge-worker:
    image: ${ZATEYA_INDEX_SMOKE_IMAGE}
YAML
compose=(docker compose --env-file /dev/null -p "$project" -f "$scratch/docker-compose.yml" -f "$scratch/override.yml")

cleanup() {
  local status=$?
  if [[ "$status" != 0 ]]; then "${compose[@]}" logs --tail 15 postgres knowledge-worker; fi
  "${compose[@]}" down --volumes || status=1
  rm -rf -- "$scratch"
  exit "$status"
}
trap cleanup EXIT

vault="$scratch/data/obsidian"
mkdir -p "$vault/Затея/ideas" "$scratch/data/"{archive,ssh,firmware}
chmod 1777 "$scratch/data/archive"
chmod 755 "$scratch" "$scratch/data" "$vault" "$vault/Затея" "$vault/Затея/ideas"
printf '# Контрольная запись\n\nТестовая идея автономного индекса.\n' > "$vault/Затея/ideas/Идея.md"
chmod 644 "$vault/Затея/ideas/Идея.md"

worker=("${compose[@]}" exec -T knowledge-worker python -m backend.src.voice_gateway.knowledge.worker)
wait_for_status() {
  local mode=$1
  local report="$scratch/$mode.json"
  for ((attempt=0; attempt<60; attempt++)); do
    if "${worker[@]}" status > "$report" 2>/dev/null && python3 - "$mode" "$report" <<'PY'
import json
import sys
from pathlib import Path

mode, path = sys.argv[1:]
status = json.loads(Path(path).read_text())
assert status["documents"] == 1, status
assert status["pending"] == 0, status
assert not status["truncated"], status
if mode == "first":
    assert status["created"] == 1 and status["processed"] == 1, status
else:
    assert status["created"] == 0 and status["reused"] == 1, status
    assert status["processed"] == 0, status
PY
    then
      return 0
    fi
    sleep 2
  done
  return 1
}

"${compose[@]}" up -d --wait --wait-timeout 120 knowledge-worker
wait_for_status first
"${compose[@]}" exec -T knowledge-worker python -c '
import os, pathlib
assert os.geteuid() != 0
assert not os.access("/vault", os.W_OK)
assert os.access("/data/index", os.W_OK)
'
"${compose[@]}" stop knowledge-worker
"${compose[@]}" rm -f knowledge-worker
"${compose[@]}" up -d --wait --wait-timeout 120 knowledge-worker
wait_for_status second
printf '# Настройки шлюза диктофона\n\nПорт: 7070.\n' > "$vault/Затея/ideas/A.md"
printf '# Настройки шлюза диктофона\n\nПорт: 8080.\n' > "$vault/Затея/ideas/B.md"
chmod 644 "$vault/Затея/ideas/"{A,B}.md
"${worker[@]}" once > /dev/null
"${worker[@]}" shortlist --counts-only | python3 -c '
import json, sys
report = json.load(sys.stdin)
assert all(type(value) in (int, bool) for value in report.values())
assert report["returned"] == report["eligible"] == 1, report
'
"${compose[@]}" exec -T knowledge-worker python -m backend.src.voice_gateway.knowledge.semantic | python3 -c '
import json, sys
report = json.load(sys.stdin)
assert report["mode"] == "local" and report["selected"] == 1, report
assert set(report) == {"mode", "selected", "skipped", "pending", "truncated"}
'
"${compose[@]}" run --rm --no-deps -T backend python -c '
from backend.src.voice_gateway.postgres.check import backend
backend()
'
"${compose[@]}" run --rm --no-deps -T --entrypoint python knowledge-semantic -c '
from backend.src.voice_gateway.postgres.check import seed
seed()
'
ZATEYA_AUDIT_OPENAI_KEY=synthetic "${compose[@]}" --profile semantic run --rm --no-deps -T knowledge-semantic python -c '
import os
from pathlib import Path
from backend.src.voice_gateway.knowledge.semantic import run
assert os.geteuid() != 0 and not os.access("/vault", os.W_OK)
assert os.environ["ZATEYA_AUDIT_OPENAI_KEY"] == "synthetic"
from backend.src.voice_gateway.knowledge.review_exchange import Exchange
from backend.src.voice_gateway.knowledge.live_review import cycle
from backend.src.voice_gateway.postgres.check import audit_import, semantic
audit_import()
semantic()
assert Exchange.available() and Exchange().receipt("turn") == "manual"
assert not os.path.ismount("/data/archive")
assert run(Path("/vault"), Path("/data/index"), 5)["selected"] == 1
'
"${compose[@]}" exec -T knowledge-worker python -m backend.src.voice_gateway.knowledge.full_audit | python3 -c '
import json, sys
r = json.load(sys.stdin)
assert r["stage"] == "preview" and r["documents"] == 3 and r["chunks"] == 3, r
'
"${compose[@]}" run --rm --no-deps -T knowledge-semantic python -c '
from backend.src.voice_gateway.postgres.db import session
with session() as db:
    assert db.execute("SELECT count(*) FROM audit.audit_claims").fetchone() == (3,)
'
"${compose[@]}" exec -T postgres python - <<'PY'
from backend.src.voice_gateway.postgres.backup import admin
from backend.src.voice_gateway.postgres.server import install
with admin() as db:
    db.execute("CREATE DATABASE upgrade_check")
with admin("upgrade_check") as db:
    db.execute("CREATE SCHEMA audit")
    db.execute("CREATE SCHEMA queue")
    db.execute("CREATE TABLE queue.voice_jobs(turn_id text PRIMARY KEY)")
    db.execute("INSERT INTO queue.voice_jobs VALUES ('retained')")
    db.execute("CREATE TABLE public.version(number integer PRIMARY KEY)")
    db.execute("INSERT INTO public.version VALUES(1)")
    install(db)
    install(db)
    assert db.execute("SELECT number FROM public.version").fetchall() == [(5,)]
    for role in ("worker", "semantic"):
        assert not db.execute(f"SELECT has_table_privilege('{role}','accounts.users','SELECT')").fetchone()[0]
    assert db.execute("SELECT turn_id FROM queue.voice_jobs").fetchall() == [("retained",)]
    assert db.execute("SELECT has_table_privilege('backend','queue.mobile_turns','INSERT')").fetchone()[0]
    assert db.execute("SELECT has_table_privilege('semantic','audit.live_revisions','INSERT')").fetchone()[0]
PY
"${compose[@]}" exec -T postgres python -m backend.src.voice_gateway.postgres.backup
echo "Knowledge worker smoke passed"
