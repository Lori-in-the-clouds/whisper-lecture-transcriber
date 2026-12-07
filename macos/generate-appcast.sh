#!/bin/bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
destination="$(cd "${1:?Pass the DMG directory.}" && pwd)"
download_url="${2:?Pass the release download URL prefix.}"
generator="$root/build/swift-package/artifacts/sparkle/Sparkle/bin/generate_appcast"
archive="${3:-Transcribo-macOS-arm64.dmg}"

staging="$(mktemp -d)"
trap 'rm -rf "$staging"' EXIT
cp "$destination/$archive" "$staging/"

options=(--maximum-deltas 0 --download-url-prefix "$download_url" -o "$staging/appcast.xml")
if [[ -n "${SPARKLE_PRIVATE_ED_KEY:-}" ]]; then
    printf '%s\n' "$SPARKLE_PRIVATE_ED_KEY" | "$generator" "${options[@]}" --ed-key-file - "$staging"
else
    "$generator" "${options[@]}" --account io.github.lori-in-the-clouds.transcribo "$staging"
fi

if ! grep -q 'sparkle:edSignature="' "$staging/appcast.xml" ||
   ! grep -q '<!-- sparkle-signatures:' "$staging/appcast.xml"; then
    echo "The Sparkle signing key must match SUPublicEDKey in the packaged app." >&2
    exit 1
fi
mv "$staging/appcast.xml" "$destination/"
