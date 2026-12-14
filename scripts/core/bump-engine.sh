#!/usr/bin/env bash
# Moves a Core-<Name> repo's engine submodule to the tip of its fork and records it.
#
#   bump-engine.sh <repo>
#
# Follows the submodule's `branch` in .gitmodules, or the fork's default branch, which
# sync-fork.yml keeps merged with upstream. Updates engine.json `revision`, commits the
# submodule and engine.json, and prints changed=true|false and describe=<version>.
# A vendored engine (no `revision`) has nothing to follow and prints changed=false.
set -euo pipefail

repo="${1:?repo}"
cd "$repo"
engine="$(jq -er .engine engine.json)"
old="$(jq -r '.revision // empty' engine.json)"
if [[ -z "$old" ]]; then
    echo "Vendored engine: nothing to follow" >&2
    echo "changed=false"
    exit 0
fi

git submodule update --init --remote --no-recommend-shallow -- "$engine" >&2
new="$(git -C "$engine" rev-parse HEAD)"
git -C "$engine" fetch --quiet --tags origin || true
describe="$(git -C "$engine" describe --tags --always "$new")"
# A fork commit that touches only its own CI ships nothing new.
if [[ "$new" != "$old" ]] && git -C "$engine" cat-file -e "$old^{commit}" 2>/dev/null \
    && git -C "$engine" diff --quiet "$old" "$new" -- . ':(exclude).github'; then
    echo "Fork moved to $describe with CI changes only; keeping $old" >&2
    git submodule update --quiet -- "$engine"
    new="$old"
    describe="$(git -C "$engine" describe --tags --always "$old")"
fi
if [[ "$new" == "$old" ]]; then
    echo "Engine $engine already at $describe" >&2
    echo "changed=false"
    echo "describe=$describe"
    exit 0
fi

# Rewrite only the revision string, so engine.json keeps its layout.
OLD="$old" NEW="$new" perl -0pi -e '
    my $count = s{("revision"\s*:\s*")\Q$ENV{OLD}\E(")}{$1$ENV{NEW}$2}g;
    $count == 1 or die "expected one revision, found $count\n";
' engine.json
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add engine.json "$engine"
git commit --quiet -m "build(engine): bump $engine to $describe" \
    -m "$(git -C "$engine" log --oneline --no-merges "$old..$new" 2>/dev/null | head -n 50 || true)"
echo "changed=true"
echo "describe=$describe"
