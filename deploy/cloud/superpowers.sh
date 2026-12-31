#!/usr/bin/env bash
set -euo pipefail
revision=522986dabe61efd8bee711a6ffe30df679cf6195
cache="${XDG_CACHE_HOME:-$HOME/.cache}/zateya"
target="$cache/superpowers-$revision"
mkdir -p "$cache" "$HOME/.agents/skills"
if [[ ! -f "$target/skills/using-superpowers/SKILL.md" ]]; then
  tmp=$(mktemp -d "$cache/sp.XXXXXXXX")
  trap 'rm -rf -- "$tmp"' EXIT
  curl -fsSL --retry 3 "https://codeload.github.com/obra/superpowers/tar.gz/$revision" -o "$tmp/sp"
  echo "b45c9fc95dcee3f1bbad6b102cacc344e75e019aad38ed1452913193a9ce2cd7  $tmp/sp" | sha256sum -c -
  tar -xzf "$tmp/sp" -C "$tmp" "superpowers-$revision/skills" "superpowers-$revision/LICENSE"
  mv -T "$tmp/superpowers-$revision" "$target"
fi
for skill in "$target"/skills/*/SKILL.md; do
  dir=${skill%/*}
  link="$HOME/.agents/skills/${dir##*/}"
  if [[ ! -e "$link" && ! -L "$link" ]]; then
    ln -s "$dir" "$link"
  fi
done
