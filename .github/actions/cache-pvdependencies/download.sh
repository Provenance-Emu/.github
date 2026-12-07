#!/usr/bin/env bash
set -euo pipefail

cache="${SWIFTPM_CACHE_PATH:-$HOME/Library/Caches/org.swift.swiftpm}/artifacts"
version="${PVDEPENDENCIES_VERSION:-1.0.0}"
# SHA-256 values from the respective tagged SwiftPM binary manifests.
case "$version" in
    1.0.0)
        sqlite=341c62016621ad56443be795faaabe5f5e587a913675bfb48a662291f3ffae73
        zipfoundation=64a7b048aa2f8471e9f60b78275be5004e248b14836b1e5ca35804c11fc0db28
        ;;
    1.0.1)
        sqlite=c8da44cdfa8a1533d2bee204cbe85fc2dffd662a8f176c6ec0b18c4e14cff428
        zipfoundation=22262aaffc6122b446fb641c382c220f44b2e9cc49b0852af0250be352f06b9d
        ;;
    1.0.2)
        sqlite=2e7d8dad24e19279a4b7d4dfccf393c0de22c9001c9a9d84679ea0230e2cf0bd
        zipfoundation=a2dcbdca38ea015e33ff45c888f4a73afcaa8628a36934805c617c8287a8910f
        ;;
    *) echo "Unsupported PVDependencies release: $version" >&2; exit 1 ;;
esac
base="https://github.com/Provenance-Emu/PVDependencies/releases/download/$version"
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

cache_archive SQLite "$sqlite"
cache_archive ZIPFoundation "$zipfoundation"
