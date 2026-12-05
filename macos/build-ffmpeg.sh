#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."

version=9.0.3
sha256=ca9648b3add91f598ae8fecdddc18d8e58adc210efff22fd14a3ed39664aa7da
vendor="$PWD/build/vendor"
archive="ffmpeg-$version.tar.xz"
source_dir="$vendor/ffmpeg-$version"
if [[ "${1:-}" == "--print-source-dir" ]]; then
    printf '%s\n' "$source_dir"
    exit
fi
mkdir -p "$vendor"
if [[ ! -f "$vendor/$archive" ]]; then
    curl --fail --location --retry 2 -o "$vendor/$archive.partial" "https://ffmpeg.org/releases/$archive"
    mv "$vendor/$archive.partial" "$vendor/$archive"
fi
(cd "$vendor" && printf '%s  %s\n' "$sha256" "$archive" | shasum -a 256 -c)
if [[ ! -d "$source_dir" ]]; then
    tar -xf "$vendor/$archive" -C "$vendor"
fi

cd "$source_dir"
if [[ ! -x ffmpeg || ! -x ffprobe ]]; then
    export MACOSX_DEPLOYMENT_TARGET=14.0
    ./configure --arch=arm64 --disable-autodetect --disable-network --disable-doc \
        --disable-ffplay --disable-debug --disable-avdevice --disable-encoders \
        --enable-encoder=flac,pcm_s16le,pcm_f32le --disable-muxers \
        --enable-muxer=flac,pcm_s16le,pcm_f32le,wav,null
    make -j "$(sysctl -n hw.logicalcpu 2>/dev/null || echo 6)" ffmpeg ffprobe
fi
