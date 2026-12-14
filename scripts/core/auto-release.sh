#!/usr/bin/env bash
# Decides whether a merge needs a release, which version it gets, and stamps the manifest.
#
#   auto-release.sh plan <repo> <commit>   prints release=true|false and reason=<text>
#   auto-release.sh next-version <repo>    prints the patch tag after origin's newest vX.Y.Z
#   auto-release.sh stamp <repo> <owner/name> <tag> <artifact directory>
#
# `plan` needs the repository's history and tags. `stamp` points Package.swift at the
# tag's archive; the workflow commits that on the tag only, never on a branch.
set -euo pipefail

tag_pattern='^v[0-9]+\.[0-9]+\.[0-9]+$'
# Paths that change no byte of the archive.
ignored_pattern='^(\.github/|smoke/|\.gitignore$|LICENSE)|\.md$'

newest_tag() {
    grep -E "$tag_pattern" | sort -t. -k1.2,1n -k2,2n -k3,3n | tail -n 1
}

command="${1:-}"
repo="${2:-}"
[[ -n "$command" && -d "$repo" ]] || { sed -n '2,6p' "$0" >&2; exit 2; }

case "$command" in
plan)
    commit="${3:?commit}"
    latest="$(git -C "$repo" tag --list | newest_tag || true)"
    if [[ -z "$latest" ]]; then
        echo "release=false"
        echo "reason=no released version yet; cut the first one by hand"
        exit 0
    fi
    # A tag made here sits one commit off the branch; an older one is on it.
    released="$(git -C "$repo" merge-base "$latest" "$commit")"
    changed="$(git -C "$repo" diff --name-only "$released" "$commit")"
    # The engine.json `license` files go into the archive whatever their names.
    licenses="$(git -C "$repo" show "$commit:engine.json" | jq -r '.license | if type == "array" then .[] else . end')"
    shipped="$( (grep -Ev "$ignored_pattern" <<<"$changed"; grep -Fx -f <(printf '%s\n' "$licenses") <<<"$changed") | sort -u | sed '/^$/d' || true)"
    if [[ -z "$shipped" ]]; then
        echo "release=false"
        echo "reason=nothing that ships changed since $latest"
        exit 0
    fi
    echo "release=true"
    echo "reason=$(wc -l <<<"$shipped" | tr -d ' ') shipped file(s) changed since $latest"
    ;;
next-version)
    latest="$(git -C "$repo" ls-remote --tags --refs origin | sed 's|.*refs/tags/||' | newest_tag || true)"
    [[ -n "$latest" ]] || { echo "No released version to bump" >&2; exit 1; }
    IFS=. read -r major minor patch <<<"${latest#v}"
    echo "v$major.$minor.$((patch + 1))"
    ;;
stamp)
    slug="${3:?owner/name}"
    tag="${4:?tag}"
    artifacts="${5:?artifact directory}"
    [[ "$tag" =~ $tag_pattern ]] || { echo "Bad tag: $tag" >&2; exit 1; }
    module="$(jq -er .module "$repo/engine.json")"
    checksum="$(tr -d '[:space:]' < "$artifacts/checksum.txt")"
    [[ "$checksum" =~ ^[0-9a-f]{64}$ ]] || { echo "Bad checksum" >&2; exit 1; }
    manifest="$repo/Package.swift"
    url="https://github.com/$slug/releases/download/$tag/$module.xcframework.zip"
    URL="$url" CHECKSUM="$checksum" MODULE="$module" perl -0pi -e '
        my $count = s{(url:\s*")[^"]*/\Q$ENV{MODULE}\E\.xcframework\.zip("\s*,\s*checksum:\s*")[0-9a-f]{64}(")}
                     {$1$ENV{URL}$2$ENV{CHECKSUM}$3}g;
        $count == 1 or die "expected one binary target for $ENV{MODULE}, found $count\n";
    ' "$manifest"
    ;;
*)
    echo "Unknown command: $command" >&2
    exit 2
    ;;
esac
