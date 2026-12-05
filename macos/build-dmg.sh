#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD"
version="${1:-$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' macos/Info.plist)}"
python="${PYTHON:-python3}"
minimum_os=14.0
identity="${MACOS_SIGN_IDENTITY:--}"
destination="${DIST_DIR:-$root/dist}"

[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "Use a version such as 1.0.0." >&2; exit 1; }
[[ "$(uname -m)" == arm64 ]] || { echo "Build on an Apple Silicon Mac." >&2; exit 1; }
mkdir -p build "$destination"
build="$(mktemp -d "${TMPDIR:-/tmp}/transcribo-build.XXXXXX")"
trap 'rm -rf "$build"' EXIT

bash macos/build-ffmpeg.sh
ffmpeg_dir="$(bash macos/build-ffmpeg.sh --print-source-dir)"
export MACOSX_DEPLOYMENT_TARGET="$minimum_os"
export PYINSTALLER_CONFIG_DIR="$root/build/pyinstaller-cache"
"$python" -m PyInstaller --noconfirm --distpath "$build/frozen" --workpath "$root/build/pyinstaller" macos/backend.spec

app="$build/disk/Transcribo.app"
contents="$app/Contents"
resources="$contents/Resources"
mkdir -p "$build/disk"
ditto --norsrc --noextattr --noqtn "$build/frozen/Transcribo.app" "$app"
mkdir -p "$contents/Helpers"
cp macos/Info.plist "$contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $version" "$contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion $version" "$contents/Info.plist"
iconset="$build/Transcribo.iconset"
mkdir -p "$iconset"
for size in 16 32 128 256 512; do
    retina=$((size * 2))
    sips -z "$size" "$size" macos/Resources/Transcribo.png --out "$iconset/icon_${size}x${size}.png" >/dev/null
    sips -z "$retina" "$retina" macos/Resources/Transcribo.png --out "$iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns -o "$resources/Transcribo.icns" "$iconset"
swift_options=(--package-path macos --scratch-path "$root/build/swift-package" --cache-path "$root/build/swift-package-cache" --disable-keychain -c release)
swift build "${swift_options[@]}" --product Transcribo
swift_bin="$(swift build "${swift_options[@]}" --show-bin-path)"
cp "$swift_bin/Transcribo" "$contents/MacOS/Transcribo"
sparkle="$contents/Frameworks/Sparkle.framework"
ditto --norsrc --noextattr --noqtn "$swift_bin/Sparkle.framework" "$sparkle"
# Transcribo runs outside the App Sandbox and does not use these services.
rm -rf "$sparkle/XPCServices" "$sparkle/Versions/Current/XPCServices"
cp "$ffmpeg_dir/ffmpeg" "$ffmpeg_dir/ffprobe" "$contents/Helpers/"
"$python" macos/collect-licenses.py "$resources/Licenses"
cp "$ffmpeg_dir/COPYING.LGPLv2.1" "$resources/Licenses/FFmpeg-LGPL-2.1.txt"
cp assets/rnnoise/README.md "$resources/Licenses/RNNoise-model.md"
install -m 644 "$root/build/swift-package/checkouts/FluidAudio/LICENSE" "$resources/Licenses/FluidAudio.txt"
install -m 644 "$root/build/swift-package/checkouts/Sparkle/LICENSE" "$resources/Licenses/Sparkle.txt"
install -m 644 static/i18n.it.json "$resources/i18n.it.json"
xattr -cr "$app"

sign_options=()
if [[ "$identity" != "-" ]]; then
    sign_options=(--options runtime --timestamp)
fi
while IFS= read -r -d '' binary; do
    if [[ "$binary" != "$contents/MacOS/Transcribo" && "$(file -b "$binary")" == *Mach-O* ]]; then
        codesign --force --sign "$identity" ${sign_options[@]+"${sign_options[@]}"} "$binary"
    fi
done < <(find "$contents" -type f -print0)
xattr -crs "$app"
codesign --force --sign "$identity" ${sign_options[@]+"${sign_options[@]}"} "$sparkle/Versions/Current/Updater.app"
while IFS= read -r -d '' framework; do
    codesign --force --sign "$identity" ${sign_options[@]+"${sign_options[@]}"} "$framework"
done < <(find "$contents/Frameworks" -type d -name '*.framework' -print0)
codesign --verbose=2 --force --sign "$identity" ${sign_options[@]+"${sign_options[@]}"} \
    --entitlements macos/Transcribo.entitlements "$app"
codesign --verify --deep --strict "$app"

"$python" macos/verify-bundle.py "$app" "$minimum_os"
ln -s /Applications "$build/disk/Applications"
dmg="$build/Transcribo-macOS-arm64.dmg"
hdiutil create -fs HFS+ -volname Transcribo -srcfolder "$build/disk" -format UDZO "$dmg"
if [[ "$identity" != "-" ]]; then
    codesign --force --sign "$identity" --timestamp "$dmg"
fi
hdiutil verify "$dmg"
mv -f "$dmg" "$destination/"
cp "$ffmpeg_dir.tar.xz" "$destination/"
