#!/usr/bin/env bash
set -euo pipefail

previous=$1
version="$(dirname "$0")/version.sh"
if [[ -n $previous ]]; then
  "$version" "$previous" >/dev/null
  ref="refs/tags/$previous"
  if ! git merge-base --is-ancestor "$ref" HEAD; then
    echo "$previous is missing or outside the current history" >&2
    exit 1
  fi
  if git diff --quiet "$ref" HEAD -- android/app android/gradle android/gradlew \
      android/gradle.properties 'android/*.gradle' 'android/*.gradle.kts'; then
    exit 0
  else
    status=$?
    (( status == 1 )) || exit "$status"
  fi
else
  previous=android-v0.1.0
fi

IFS=. read -r major minor patch <<< "${previous#android-v}"
# GitHub can reserve a release name before its Git tag exists.
reserved=$'\n'"${2-}"$'\n'
while true; do
  patch=$((patch + 1))
  if (( patch == 1000 )); then
    patch=0
    minor=$((minor + 1))
  fi
  if (( minor == 1000 )); then
    minor=0
    major=$((major + 1))
  fi
  next="android-v$major.$minor.$patch"
  "$version" "$next" >/dev/null
  existing=$(git tag --list "$next")
  if [[ -z $existing && $reserved != *$'\n'"$next"$'\n'* ]]; then
    echo "$next"
    exit 0
  fi
done
