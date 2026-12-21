#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$project_root"

if [[ -L data ]]; then
  echo "Refusing symlink: data" >&2
  exit 1
fi
mkdir -p data

# Compose interpolation may contain secrets; parse its JSON without printing it.
container_user="$(docker compose config --format json | python3 -c '
import json, sys
try:
    services = json.load(sys.stdin)["services"]
    raw = services["backend"]["user"]
    uid, gid = raw.split(":", 1)
    if not uid.isdecimal() or not gid.isdecimal() or int(uid) == 0:
        raise ValueError
except (KeyError, TypeError, ValueError, json.JSONDecodeError):
    print("Compose backend must use a numeric non-root UID:GID", file=sys.stderr)
    raise SystemExit(1)
print(uid + ":" + gid)
')"
uid="${container_user%%:*}"
gid="${container_user##*:}"

trees=(data/archive data/obsidian data/ssh data/firmware data/pio data/firmware-signing)
for path in "${trees[@]}"; do
  if [[ -L "$path" ]]; then
    echo "Refusing symlink: $path" >&2
    exit 1
  fi
  if [[ -e "$path" ]]; then
    symlink="$(find -P "$path" -type l -print -quit)"
    if [[ -n "$symlink" ]]; then
      echo "Refusing symlink below $path" >&2
      exit 1
    fi
  fi
done
mkdir -p "${trees[@]}"

# Chown only known data trees, after symlink checks; never delete or replace data.
find -P "${trees[@]}" \( ! -uid "$uid" -o ! -gid "$gid" \) \
  -exec chown --no-dereference "$uid:$gid" -- {} +
find -P data/ssh data/firmware-signing -maxdepth 0 ! -perm 0700 -exec chmod 00700 -- {} +
for secret_file in data/ssh/id_ed25519 data/ssh/known_hosts; do
  if [[ -e "$secret_file" ]]; then
    find -P "$secret_file" -maxdepth 0 ! -perm 0600 -exec chmod 00600 -- {} +
  fi
done
if [[ -f data/firmware-signing/ota-p256.pem ]]; then
  find -P data/firmware-signing/ota-p256.pem -maxdepth 0 ! -perm 0600 -exec chmod 00600 -- {} +
fi

printf 'Prepared data for container UID:GID %s:%s\n' "$uid" "$gid"
if [[ ! -f data/ssh/id_ed25519 || ! -f data/ssh/known_hosts ]]; then
  echo "SSH key or known_hosts is missing; configure Git publishing before expecting pushes." >&2
fi
