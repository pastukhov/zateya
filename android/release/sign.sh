#!/usr/bin/env bash
set -euo pipefail

unsigned=$1
dest=$2
tag=$3
revision=$4
sdk="${ANDROID_HOME:?}/build-tools/35.0.0"
version=$("$(dirname "$0")/version.sh" "$tag")
read -r name code <<<"$version"
[[ $revision =~ ^[0-9a-f]{40}$ ]]
fingerprint=${ZATEYA_CERT_SHA256:?}
fingerprint=${fingerprint//:/}
[[ $fingerprint =~ ^[[:xdigit:]]{64}$ ]]
badging=$("$sdk/aapt" dump badging "$unsigned")
[[ $badging == "package: name='org.zateya.mobile' versionCode='$code' versionName='$name' "* ]]
[[ $badging != *application-debuggable* ]]

umask 077
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
"$sdk/zipalign" -P 16 4 "$unsigned" "$tmp/aligned.apk"
printf '%s' "${ZATEYA_KEYSTORE_BASE64:?}" | base64 --decode > "$tmp/key"
unset ZATEYA_KEYSTORE_BASE64
"$sdk/apksigner" sign --ks "$tmp/key" --ks-key-alias zateya \
  --ks-pass env:ZATEYA_KS_PASSWORD --key-pass env:ZATEYA_KS_PASSWORD \
  --v4-signing-enabled false --out "$tmp/Zateya.apk" "$tmp/aligned.apk"
unset ZATEYA_KS_PASSWORD
"$sdk/zipalign" -c -P 16 4 "$tmp/Zateya.apk"
certs=$("$sdk/apksigner" verify --print-certs "$tmp/Zateya.apk")
grep -Fxq "Signer #1 certificate SHA-256 digest: ${fingerprint,,}" <<<"$certs"
mkdir -p "$dest"
mv "$tmp/Zateya.apk" "$dest/"
cd "$dest"
printf '%s\n' "$revision" > revision.txt
sha256sum Zateya.apk > SHA256SUMS
