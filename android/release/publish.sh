#!/usr/bin/env bash
set -euo pipefail

repo=$1
tag=$2
"$(dirname "$0")/version.sh" "$tag" >/dev/null
cd "$3"
assets=(Zateya.apk SHA256SUMS revision.txt)
revision=$(cat revision.txt)
[[ $revision =~ ^[0-9a-f]{40}$ ]]
[[ $(cat SHA256SUMS) == "$(sha256sum Zateya.apk)" ]]

check_tag() {
  [[ $(gh api "repos/$repo/git/ref/tags/$tag" --jq .object.sha) == "$revision" ]]
}

if gh release view "$tag" -R "$repo" --json isDraft >/dev/null; then
  echo "Release already exists for $tag" >&2
  exit 1
fi

# A previous attempt may already have created the immutable tag.
if ! gh api "repos/$repo/git/refs" --method POST -f "ref=refs/tags/$tag" -f "sha=$revision" --silent; then
  echo "Checking existing tag $tag" >&2
fi
check_tag
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
gh release create "$tag" -R "$repo" --verify-tag --draft \
  --title "Затея ${tag#android-v}" --generate-notes "${assets[@]}"
gh release download "$tag" -R "$repo" -D "$tmp" -p Zateya.apk -p SHA256SUMS -p revision.txt
for asset in "${assets[@]}"; do
  cmp "$asset" "$tmp/$asset"
done
check_tag
gh release edit "$tag" -R "$repo" --draft=false --prerelease=false --latest
