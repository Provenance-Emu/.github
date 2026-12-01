#!/usr/bin/env bash
set -euo pipefail

cache="${SWIFTPM_CACHE_PATH:-$HOME/Library/Caches/org.swift.swiftpm}/artifacts"
base="https://github.com/Provenance-Emu/PVDependencies/releases/download/1.0.0"
mkdir -p "$cache"
temp=$(mktemp -d "$cache/.pvdependencies.XXXXXX")
trap 'rm -rf "$temp"' EXIT

cache_archive() {
    local module=$1 checksum=$2 url dest
    url="$base/$module.xcframework.zip"
    # SwiftPM derives the shared archive's filename from the original URL.
    dest="$cache/$(LC_ALL=C printf '%s' "$url" | tr -c 'A-Za-z0-9_' '_')"
    if [[ -f "$dest" && "$(shasum -a 256 "$dest" | cut -d ' ' -f1)" == "$checksum" ]]; then
        return
    fi
    curl --fail --location --silent --show-error --retry 3 --max-time 120 \
        "$url?ci_download=$(uuidgen)" -o "$temp/$module.zip"
    if [[ "$(shasum -a 256 "$temp/$module.zip" | cut -d ' ' -f1)" != "$checksum" ]]; then
        echo "Checksum mismatch for $module" >&2
        return 1
    fi
    mv -f "$temp/$module.zip" "$dest"
}

# The two SHA-256 values from the tagged 1.0.0 SwiftPM binary manifest.
cache_archive SQLite 341c62016621ad56443be795faaabe5f5e587a913675bfb48a662291f3ffae73
cache_archive ZIPFoundation 64a7b048aa2f8471e9f60b78275be5004e248b14836b1e5ca35804c11fc0db28
