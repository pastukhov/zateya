#!/usr/bin/env bash
set -euo pipefail

pattern='^android-v(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})$'
if [[ $# != 1 || ! $1 =~ $pattern ]]; then
  echo 'Expected a stable android-vMAJOR.MINOR.PATCH tag' >&2
  exit 1
fi

# Reserve 1000 patches per minor, with android-v0.1.0 at the original debug code 1.
code=$((BASH_REMATCH[1] * 1000000 + BASH_REMATCH[2] * 1000 + BASH_REMATCH[3] - 999))
if (( code < 1 || code > 2100000000 )); then
  echo 'Android versionCode out of range' >&2
  exit 1
fi
printf '%s %d\n' "${1#android-v}" "$code"
