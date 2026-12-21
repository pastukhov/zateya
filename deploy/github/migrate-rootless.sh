#!/usr/bin/env bash
# Run once from an administrator-controlled checkout. Keep /opt/zateya intact.
set -euo pipefail

runner=zateya-runner
runner_home=/var/lib/zateya-runner
checkout=$runner_home/gateway
source_dir=/opt/zateya
state=$runner_home/.local/state/zateya
upstream=https://github.com/pastukhov/zateya.git
sudoers=/etc/sudoers.d/zateya-runner
delivery_key=/etc/zateya-delivery.key
trees=(archive obsidian ssh firmware)
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

fail() { echo "$*" >&2; exit 1; }

as_runner() {
  runuser -u "$runner" -- env -i HOME="$runner_home" USER="$runner" \
    PATH="$PATH" XDG_RUNTIME_DIR=/run/user/996 \
    DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/996/bus \
    DOCKER_HOST=unix:///run/user/996/docker.sock "$@"
}

validate_tree() {
  local path=$1 bad
  [[ -d "$path" && ! -L "$path" ]] || fail "Invalid directory: $path"
  bad=$(find -P "$path" ! -type d ! -type f -print -quit)
  [[ -z "$bad" ]] || fail "Unexpected file type in $path"
}

validate_file() {
  [[ -f "$1" && ! -L "$1" ]] || fail "Expected regular file: $1"
}

mapped_id() {
  awk -F: '$1=="zateya-runner" && $3>=1000 { n++; id=$2+999 }
    END { if (n!=1) exit 1; print id }' "$1"
}

mapped_container_id() {
  awk '$1<=1000 && $1+$3>1000 { n++; id=$2+1000-$1 }
    END { if (n!=1) exit 1; print id }'
}

preflight() {
  [[ $EUID = 0 ]] || fail "Run as administrator"
  [[ $(id -u "$runner") = 996 && $(id -g "$runner") = 993 ]] ||
    fail "Unexpected runner UID/GID"
  [[ $(getent passwd "$runner" | cut -d: -f6) = "$runner_home" ]] ||
    fail "Unexpected runner home"
  mapped_uid=$(mapped_id /etc/subuid) || fail "Missing or ambiguous subordinate UID range"
  mapped_gid=$(mapped_id /etc/subgid) || fail "Missing or ambiguous subordinate GID range"
  [[ $(loginctl show-user "$runner" -p Linger --value) = yes ]] ||
    fail "Runner must have linger enabled"
  as_runner docker info --format '{{json .SecurityOptions}}' |
    python3 -c 'import json,sys; sys.exit("name=rootless" not in json.load(sys.stdin))' ||
    fail "Runner Docker is not rootless"
  [[ $(as_runner docker info --format "{{.Driver}}") = overlay2 ]] ||
    fail "Runner Docker must use overlay2"
  as_runner docker pull nginx:stable-alpine
  local kind expected actual
  for kind in uid gid; do
    if [[ $kind = uid ]]; then expected=$mapped_uid; else expected=$mapped_gid; fi
    actual=$(as_runner docker run --rm --network none --entrypoint cat nginx:stable-alpine "/proc/self/${kind}_map" | mapped_container_id)
    [[ $actual = "$expected" ]] || fail "Unexpected container $kind mapping"
  done
  [[ $(as_runner systemctl --user is-active docker.service) = active ]] ||
    fail "Runner Docker service is inactive"
}

check_checkout() {
  [[ $(as_runner git -C "$checkout" rev-parse --abbrev-ref HEAD) = main ]] ||
    fail "Runner checkout must be on main"
  [[ $(as_runner git -C "$checkout" remote get-url origin) = "$upstream" ]] ||
    fail "Unexpected checkout origin"
  [[ -z $(as_runner git -C "$checkout" status --porcelain) ]] ||
    fail "Runner checkout must be clean"
  as_runner git -C "$checkout" fetch origin main
  as_runner git -C "$checkout" merge --ff-only origin/main
  [[ $(as_runner git -C "$checkout" rev-parse HEAD) = \
     $(as_runner git -C "$checkout" rev-parse origin/main) ]] ||
    fail "Runner checkout must match origin/main"
}

validate_source() {
  [[ -d "$source_dir" && ! -L "$source_dir" ]] || fail "Invalid source checkout"
  [[ -d "$source_dir/data" && ! -L "$source_dir/data" ]] || fail "Invalid source data"
  validate_file "$source_dir/.env"
  validate_file "$delivery_key"
  local tree
  for tree in "${trees[@]}"; do
    if [[ -e "$source_dir/data/$tree" || -L "$source_dir/data/$tree" ]]; then
      validate_tree "$source_dir/data/$tree"
    else
      fail "Missing source data/$tree"
    fi
  done
  [[ -d "$source_dir/data/obsidian/.git" ]] || fail "Missing Obsidian Git checkout"
}

validate_sudoers() {
  validate_file "$sudoers"
  cmp -s "$sudoers" <(printf '%s\n' 'zateya-runner ALL=(root) NOPASSWD: NOSETENV: /usr/local/libexec/zateya-apply ""') ||
    fail "Unexpected legacy sudoers rule"
}

prep() {
  preflight
  validate_source
  validate_sudoers
  if as_runner test -e "$checkout"; then
    check_checkout
  else
    as_runner git clone --branch main --single-branch "$upstream" "$checkout"
    check_checkout
  fi
  echo "Rootless checkout prepared. Old service remains running."
}

cutover() {
  preflight
  validate_source
  validate_sudoers
  check_checkout
  local unit staging tree
  unit="$(dirname -- "${BASH_SOURCE[0]}")/zateya-rootless.service"
  validate_file "$unit"
  as_runner bash -eu -c '
    for target in "$@"; do
      [[ ! -e "$target" && ! -L "$target" ]] || exit 1
    done
  ' bash "$checkout/.env" "$checkout/data" "$state/delivery.key" ||
    fail "Migration destinations must be absent"
  getent passwd artem >/dev/null || fail "Missing Obsidian owner"
  command -v setfacl >/dev/null || fail "ACL support required"
  # Keep staging root-owned until all privileged filesystem work is complete.
  [[ $(stat -c %d /var/lib) = "$(as_runner stat -c %d "$checkout")" ]] ||
    fail "Migration staging and gateway must share a filesystem"
  local required available
  required=$(du -sc --block-size=1 "${trees[@]/#/$source_dir/data/}" | tail -1 | cut -f1)
  available=$(df --output=avail --block-size=1 /var/lib | tail -1)
  (( available > required )) || fail "Insufficient staging space"
  staging=$(mktemp -d /var/lib/zateya-migration.XXXXXXXX)
  install -m 0600 "$unit" "$staging/zateya.service"
  echo "Migration staging: $staging"
  # Halt delivery jobs before revoking their old root grant.
  validate_file /usr/local/libexec/zateya-apply
  trap 'echo "Cutover interrupted. Keep the new gateway stopped; inspect staging and original service before rollback: $staging" >&2' ERR
  systemctl stop zateya-runner.service
  mv -T -- "$sudoers" "$staging/legacy-sudoers"
  chmod 0600 "$staging/legacy-sudoers"
  mv -T -- /usr/local/libexec/zateya-apply "$staging/legacy-apply"
  chmod 0600 "$staging/legacy-apply"
  systemctl stop zateya.service
  systemctl disable zateya.service
  validate_source
  # The backup stays root-owned and inaccessible to the runner.
  install -d -m 0700 "$staging/import"
  install -m 0600 -o 996 -g 993 "$source_dir/.env" "$staging/import/.env"
  install -m 0600 -o 996 -g 993 "$delivery_key" "$staging/import/delivery.key"
  install -m 0644 -o 996 -g 993 "$staging/zateya.service" "$staging/import/zateya.service"
  install -d -m 0755 -o 996 -g 993 "$staging/import/data"
  for tree in "${trees[@]}"; do
    if [[ -d "$source_dir/data/$tree" ]]; then
      cp -a --no-preserve=links -- "$source_dir/data/$tree" "$staging/import/data/$tree"
    else
      mkdir "$staging/import/data/$tree"
    fi
    validate_tree "$staging/import/data/$tree"
    chown -R --no-dereference "$mapped_uid:$mapped_gid" "$staging/import/data/$tree"
  done
  chmod 0700 "$staging/import/data/ssh"
  setfacl -Rm u:artem:rwX "$staging/import/data/obsidian"
  find "$staging/import/data/obsidian" -type d -exec setfacl -m d:u:artem:rwx,d:u:"$mapped_uid":rwx {} +
  chown 996:993 "$staging/import"
  # Grant traversal only; all subsequent changes to the import are unprivileged.
  setfacl -m u:"$runner":--x "$staging"
  as_runner bash -eu -c '
    umask 077
    cd "$1"
    mkdir -p "$2" "$HOME/.config/systemd/user"
    mv -T --no-clobber "$3/.env" .env
    mv -T --no-clobber "$3/data" data
    mv -T --no-clobber "$3/delivery.key" "$2/delivery.key"
    [[ ! -e "$3/.env" && ! -e "$3/data" && ! -e "$3/delivery.key" ]]
    install -m 0644 "$3/zateya.service" "$HOME/.config/systemd/user/zateya.service"
    setfacl -m u:artem:--x "$HOME" "$1" "$1/data"
    systemctl --user daemon-reload
  ' bash "$checkout" "$state" "$staging/import"
  systemctl start zateya-runner.service
  trap - ERR
  echo "Cutover prepared. User service installed, awaiting CI delivery."
  echo "Legacy sudoers backup: $staging/legacy-sudoers"
}

if [[ ${BASH_SOURCE[0]} = "$0" ]]; then
  case "${1:-}" in
    prep) prep ;;
    cutover) cutover ;;
    *) fail "Usage: $0 prep|cutover" ;;
  esac
fi
