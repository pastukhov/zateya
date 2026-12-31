#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
source "${XDG_CACHE_HOME:-$HOME/.cache}/zateya/env"
python -m pytest -q backend deploy/github
cd android
./gradlew --no-daemon --offline testDebugUnitTest assembleDebug
