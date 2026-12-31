#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
bash deploy/cloud/superpowers.sh

cache="${XDG_CACHE_HOME:-$HOME/.cache}/zateya"
venv="${ZATEYA_VENV:-$cache/venv}"
mkdir -p "$cache"
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT

if ! command -v uv >/dev/null; then
  export PATH="$cache/tools/bin:$PATH"
  if ! command -v uv >/dev/null; then
    python3 -m pip install --target "$cache/tools" uv
  fi
fi
if [[ ! -x "$venv/bin/python" ]]; then
  uv venv --seed --python 3.12 "$venv"
fi
python="$venv/bin/python"
"$python" -c 'import sys; assert sys.version_info[:2] == (3, 12), "Python 3.12 required"'
uv pip install --python "$python" -r backend/requirements.txt pytest

if ! command -v ffmpeg >/dev/null && [[ ! -x "$venv/bin/ffmpeg" ]]; then
  uv pip install --python "$python" imageio-ffmpeg
  ln -s "$("$python" -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')" "$venv/bin/ffmpeg"
fi
if ! "$python" -c 'import ctypes.util; assert ctypes.util.find_library("opus")'; then
  (cd "$tmp" && apt-get download libopus0)
  dpkg-deb -x "$tmp"/libopus0_*.deb "$cache/opus"
  ln -sfn libopus.so.0 "$cache/opus/usr/lib/x86_64-linux-gnu/libopus.so"
fi

path_jdk=""
if command -v javac >/dev/null; then
  path_jdk=$(dirname "$(dirname "$(readlink -f "$(command -v javac)")")")
fi
for jdk in "${JAVA_HOME:-}" "$path_jdk" /usr/lib/jvm/java-17-openjdk-amd64 "$cache/jdk"; do
  if [[ -x "$jdk/bin/javac" && $("$jdk/bin/javac" -version) == "javac 17."* ]]; then
    break
  fi
done
if [[ ! -x "$jdk/bin/javac" ]]; then
  mkdir -p "$jdk"
  release=https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.21.1%2B2
  curl -fsSL --retry 3 "$release/OpenJDK17U-jdk_x64_linux_hotspot_17.0.21.1_2.tar.gz" -o "$tmp/jdk.tar.gz"
  echo "0b0ac5eab6db6abaec68c9913bcddb31321e5da411c45073d520d9c125e6f7b4  $tmp/jdk.tar.gz" | sha256sum -c -
  tar -xzf "$tmp/jdk.tar.gz" --strip-components=1 -C "$jdk"
fi
export JAVA_HOME="$jdk"
export PATH="$JAVA_HOME/bin:$PATH"

if [[ "$PWD" == /workspace/zateya ]] && getent hosts proxy >/dev/null; then
  options="${JAVA_TOOL_OPTIONS:-} ${JDK_JAVA_OPTIONS:-} ${JAVA_OPTS:-} ${GRADLE_OPTS:-} ${_JAVA_OPTIONS:-}"
  for protocol in http https; do
    if [[ "$options" != *"-D$protocol.proxyHost="* && "$options" != *"-D$protocol.proxyPort="* ]]; then
      export JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS:-} -D$protocol.proxyHost=proxy -D$protocol.proxyPort=8080"
    fi
  done
  if [[ -f /etc/ssl/certs/java/cacerts && "$options" != *-Djavax.net.ssl.trustStore=* ]]; then
    export JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS:-} -Djavax.net.ssl.trustStore=/etc/ssl/certs/java/cacerts"
  fi
fi

sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$cache/sdk}}"
if [[ ! -f "$sdk/platforms/android-35/android.jar" || ! -x "$sdk/build-tools/35.0.0/aapt2" ]]; then
  # Install missing components in the user cache, even with a partial system SDK.
  sdk="$cache/sdk"
  manager="$sdk/cmdline-tools/latest/bin/sdkmanager"
  if [[ ! -x "$manager" ]]; then
    curl -fsSL --retry 3 https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip -o "$tmp/tools.zip"
    unzip -q "$tmp/tools.zip" -d "$tmp"
    mkdir -p "$sdk/cmdline-tools"
    mv "$tmp/cmdline-tools" "$sdk/cmdline-tools/latest"
  fi
  yes | "$manager" --sdk_root="$sdk" --licenses >/dev/null || test "${PIPESTATUS[1]}" = 0
  "$manager" --sdk_root="$sdk" 'platforms;android-35' 'build-tools;35.0.0'
fi

{
  printf 'export JAVA_HOME=%q ANDROID_HOME=%q ANDROID_SDK_ROOT=%q\n' "$jdk" "$sdk" "$sdk"
  printf 'export PATH=%q:"$PATH"\n' "$venv/bin:$jdk/bin:$sdk/build-tools/35.0.0"
  if [[ -d "$cache/opus" ]]; then
    printf 'export LD_LIBRARY_PATH=%q${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}\n' "$cache/opus/usr/lib/x86_64-linux-gnu"
  fi
} > "$cache/env"
source "$cache/env"
python -c 'from backend.src.voice_gateway.cues.opus import library; library()'
cd android
./gradlew --no-daemon testDebugUnitTest assembleDebug
./gradlew --no-daemon --offline testDebugUnitTest assembleDebug
