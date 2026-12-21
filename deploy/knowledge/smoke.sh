#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
scratch=$(mktemp -d /tmp/zateya-index-smoke.XXXXXXXX)
project="zateya-index-smoke-${scratch##*.}"
project=${project,,}
export ZATEYA_INDEX_VAULT="$scratch/Синтетическое хранилище"
export ZATEYA_INDEX_NAME="Синтетическое хранилище"
scope="Тестовая папка"
compose=(docker compose --env-file /dev/null -p "$project" -f "$script_dir/compose.yml")

if [[ -n ${ZATEYA_INDEX_SMOKE_IMAGE:-} ]]; then
  export ZATEYA_INDEX_SMOKE_IMAGE
  cat > "$scratch/image.yml" <<'YAML'
services:
  index:
    image: ${ZATEYA_INDEX_SMOKE_IMAGE:?Specify an already built test image}
YAML
  compose+=(-f "$scratch/image.yml")
fi

cleanup() {
  local status=$?
  "${compose[@]}" down --volumes || status=1
  rm -rf -- "$scratch"
  exit "$status"
}
trap cleanup EXIT

mkdir -p "$ZATEYA_INDEX_VAULT/$scope"
chmod 755 "$scratch" "$ZATEYA_INDEX_VAULT" "$ZATEYA_INDEX_VAULT/$scope"
note="$ZATEYA_INDEX_VAULT/$scope/Запись.md"
printf '# Синтетическая запись\n\nКонтрольный фрагмент индекса.\n' > "$note"
chmod 644 "$note"

for run in first second; do
  "${compose[@]}" run --rm --no-deps -T index --scope "$scope" \
    --query "контрольный фрагмент" > "$scratch/$run.json"
done

python3 - "$scratch/first.json" "$scratch/second.json" <<'PY'
import json
import sys
from pathlib import Path

first, second = [json.loads(Path(path).read_text()) for path in sys.argv[1:]]
assert first["created"] == 1 and first["reused"] == 0, first
assert second["created"] == 0 and second["reused"] == 1, second
for report in (first, second):
    assert report["results"][0]["quote"] == "Контрольный фрагмент индекса.", report
print("Offline index smoke passed")
PY
