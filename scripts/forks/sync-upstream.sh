#!/usr/bin/env bash
# Merges upstream into an engine fork's Provenance branch and tags the result.
#
#   sync-upstream.sh <owner/upstream> <mode> <upstream-branch> <tag-pattern> <tag-prefix>
#
# Run from a full clone of the fork, on the Provenance branch, with push rights.
# mode tags:   merge upstream's newest release tag (names matching <tag-pattern>).
# mode branch: merge the tip of <upstream-branch>.
# The fork keeps its own .github/workflows; upstream's are dropped, so a merge never
# needs the `workflows` token permission. A conflict fails the run and pushes nothing:
# resolve it by hand on the Provenance branch, and the next run picks up from there.
# The tag is <tag-prefix><upstream tag or describe>, e.g. pv-1.64 or pv-1.63-241-ge466fef.
# Prints changed=true|false, tag=<tag> and label=<upstream version>.
set -euo pipefail

upstream="${1:?owner/upstream}"
mode="${2:?tags|branch}"
upstream_branch="${3:?upstream branch}"
tag_pattern="${4:?tag pattern}"
prefix="${5:?tag prefix}"
branch="$(git rev-parse --abbrev-ref HEAD)"

git remote remove upstream 2>/dev/null || true
git remote add upstream "https://github.com/$upstream.git"
# Upstream tags go under refs/tags without overwriting any the fork already has.
# Only branch mode needs the branch; diagnostics go to stderr, as stdout is the step output.
refspecs=('refs/tags/*:refs/tags/*')
[[ "$mode" != branch ]] || refspecs+=("+refs/heads/$upstream_branch:refs/upstream/$upstream_branch")
git fetch --quiet upstream "${refspecs[@]}" 2>&1 | grep -v 'would clobber existing tag' >&2 || true
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

case "$mode" in
tags)
    label="$(git ls-remote --tags --refs upstream | sed 's|.*refs/tags/||' | grep -E "$tag_pattern" | sort -V | tail -n 1 || true)"
    [[ -n "$label" ]] || { echo "No upstream tag matches $tag_pattern" >&2; exit 1; }
    target="$(git ls-remote --tags upstream "refs/tags/$label^{}" "refs/tags/$label" | head -n 1 | cut -f1)"
    git fetch --quiet upstream "$target" 2>/dev/null || true
    ;;
branch)
    target="$(git rev-parse "refs/upstream/$upstream_branch")"
    label="$(git describe --tags "$target" 2>/dev/null || git rev-parse --short "$target")"
    ;;
*)
    echo "Unknown mode: $mode" >&2
    exit 2
    ;;
esac
tag="$prefix$label"

changed=false
if git merge-base --is-ancestor "$target" HEAD; then
    echo "Up to date with upstream $label" >&2
else
    if ! git merge --no-ff --no-commit "$target" >&2; then
        echo "Merge stopped; checking whether only upstream workflows conflict" >&2
    fi
    # Keep the fork's workflows exactly as they were.
    git rm -r -q --cached --ignore-unmatch -- .github/workflows
    rm -rf .github/workflows
    if git cat-file -e "HEAD:.github/workflows" 2>/dev/null; then
        git checkout HEAD -- .github/workflows
    fi
    conflicts="$(git diff --name-only --diff-filter=U)"
    if [[ -n "$conflicts" ]]; then
        echo "Upstream $label conflicts with the Provenance patches in:" >&2
        echo "$conflicts" >&2
        git merge --abort
        exit 1
    fi
    git commit --quiet -m "Merge upstream $upstream $label into $branch"
    changed=true
fi

# Tag the branch tip once per upstream version. A tip already carrying a tag with the
# prefix is left alone, and so is a name already used for another commit.
existing="$(git tag --points-at HEAD --list "$prefix*" | head -n 1)"
push=("HEAD:refs/heads/$branch")
if [[ -n "$existing" ]]; then
    tag="$existing"
elif git show-ref --verify --quiet "refs/tags/$tag" || git ls-remote --exit-code --tags origin "refs/tags/$tag" >/dev/null; then
    echo "Tag $tag already names another commit; not tagging" >&2
    tag=""
else
    git tag -a "$tag" -m "Upstream $upstream $label with the Provenance patches"
    push+=("refs/tags/$tag")
fi
if [[ "$changed" == true || ${#push[@]} -gt 1 ]]; then
    git push origin "${push[@]}" >&2
fi

echo "changed=$changed"
echo "tag=$tag"
echo "label=$label"
