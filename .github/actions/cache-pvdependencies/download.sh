#!/usr/bin/env bash
set -euo pipefail

cache="${SWIFTPM_CACHE_PATH:-$HOME/Library/Caches/org.swift.swiftpm}/artifacts"
repo="https://github.com/Provenance-Emu/PVDependencies"
version_pattern='^[0-9]+\.[0-9]+\.[0-9]+$'
version="${PVDEPENDENCIES_VERSION:-}"
# No version asked for: take the newest release, which is what a package with no
# lockfile resolves.
if [[ -z "$version" ]]; then
    version="$(git ls-remote --tags --refs "$repo.git" | sed 's|.*refs/tags/||' \
        | grep -E "$version_pattern" | sort -t. -k1,1n -k2,2n -k3,3n | tail -n 1)"
fi
[[ "$version" =~ $version_pattern ]] || { echo "No PVDependencies release: '$version'" >&2; exit 1; }
# The checksums come from the tag's manifest, the same ones SwiftPM checks against.
manifest="$(curl --fail --location --silent --show-error --retry 3 --max-time 60 \
    "https://raw.githubusercontent.com/Provenance-Emu/PVDependencies/$version/Package.swift")"
checksum() {
    local value
    value="$(sed -nE "s/.*\"$1\": \"([0-9a-f]{64})\".*/\1/p" <<<"$manifest" | head -n 1)"
    [[ -n "$value" ]] || { echo "PVDependencies $version lists no checksum for $1" >&2; exit 1; }
    echo "$value"
}
sqlite="$(checksum SQLite)"
zipfoundation="$(checksum ZIPFoundation)"
echo "Caching PVDependencies $version"
base="$repo/releases/download/$version"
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
