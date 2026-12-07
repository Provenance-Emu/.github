#!/usr/bin/env bash
# Decides whether a merge to a shared package needs a release, and which version it gets.
#
#   auto-release.sh plan <repo> <commit>   prints release=true|false and reason=<text>
#   auto-release.sh next-version <repo>    prints the patch version after origin's newest tag
#
# `plan` needs the repository's history and tags. A release tag is one commit on top of
# the commit it was built from, so that parent is what the new commit is compared with.
# Changes that reach no consumer (CI, docs, tests) do not release.
set -euo pipefail

version_pattern='^[0-9]+\.[0-9]+\.[0-9]+$'
ignored_pattern='^(\.github/|docs/|Tests/|\.gitignore$|LICENSE)|\.md$'

newest_version() {
    grep -E "$version_pattern" | sort -t. -k1,1n -k2,2n -k3,3n | tail -n 1
}

command="${1:-}"
repo="${2:-}"
[[ -n "$command" && -d "$repo" ]] || { echo "usage: $0 plan <repo> <commit> | next-version <repo>" >&2; exit 2; }

case "$command" in
plan)
    commit="${3:?commit}"
    latest="$(git -C "$repo" tag --list | newest_version || true)"
    if [[ -z "$latest" ]]; then
        echo "release=false"
        echo "reason=no released version yet; cut the first one by hand"
        exit 0
    fi
    released="$(git -C "$repo" rev-parse "$latest^")"
    if [[ "$released" == "$(git -C "$repo" rev-parse "$commit")" ]]; then
        echo "release=false"
        echo "reason=$latest already releases this commit"
        exit 0
    fi
    shipped="$(git -C "$repo" diff --name-only "$released" "$commit" | grep -Ev "$ignored_pattern" || true)"
    if [[ -z "$shipped" ]]; then
        echo "release=false"
        echo "reason=only CI, docs or tests changed since $latest"
        exit 0
    fi
    echo "release=true"
    echo "reason=$(wc -l <<<"$shipped" | tr -d ' ') shipped file(s) changed since $latest"
    ;;
next-version)
    latest="$(git -C "$repo" ls-remote --tags --refs origin | sed 's|.*refs/tags/||' | newest_version || true)"
    [[ -n "$latest" ]] || { echo "No released version to bump" >&2; exit 1; }
    IFS=. read -r major minor patch <<<"$latest"
    echo "$major.$minor.$((patch + 1))"
    ;;
*)
    echo "Unknown command: $command" >&2
    exit 2
    ;;
esac
