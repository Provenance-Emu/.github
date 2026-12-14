#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 3 ]]; then
    echo "usage: $0 OWNER/REPO TAG ARTIFACT_DIRECTORY" >&2
    exit 2
fi
repo=$1
tag=$2
artifact_dir=$3
module=$(jq -r .module engine.json)
# A vendored engine (no `revision`) is pinned by the manifest commit itself.
revision=$(jq -r '.revision // empty' engine.json)
asset="$module.xcframework.zip"
checksum=$(swift package compute-checksum "$artifact_dir/$asset")
url="https://github.com/$repo/releases/download/$tag/$asset"

[[ $checksum == "$(cat "$artifact_dir/checksum.txt")" ]]
swift package dump-package | jq -e --arg module "$module" --arg url "$url" --arg checksum "$checksum" \
    'any(.targets[]; .name == $module and .url == $url and .checksum == $checksum)' >/dev/null
manifest_commit=$(git rev-parse HEAD)
revision=${revision:-$manifest_commit}
remote_commit=$(git ls-remote "https://github.com/$repo.git" "refs/tags/$tag" "refs/tags/$tag^{}" | tail -1 | cut -f1)
if [[ $manifest_commit != "$remote_commit" ]]; then
    echo "The remote tag must identify the checked-out manifest commit." >&2
    exit 1
fi
# Reading the setting needs administration access, which the Actions token cannot
# have. There the published release is still required to be immutable below.
if [[ -z "${GITHUB_ACTIONS:-}" ]]; then
    gh api "repos/$repo/immutable-releases" --jq .enabled | grep -qx true
fi
notes=$(mktemp)
trap 'rm -f "$notes"' EXIT
{
    printf 'Engine revision: `%s`\n\n' "$revision"
    printf '| Platform | Minimum OS |\n| --- | --- |\n'
    swift package dump-package | jq -er '
        {"ios":"iOS","tvos":"tvOS","macos":"macOS","maccatalyst":"Mac Catalyst",
         "visionos":"visionOS","watchos":"watchOS"} as $names |
        .platforms[] | "| \($names[.platformName] // .platformName) | \(.version)+ |"'
} > "$notes"
gh release create "$tag" "$artifact_dir/$asset" "$artifact_dir/checksum.txt" \
    --repo "$repo" --verify-tag --draft --title "$tag" --notes-file "$notes"
gh release edit "$tag" --repo "$repo" --draft=false
release=$(gh release view "$tag" --repo "$repo" --json isImmutable,assets)
if ! jq -e '.isImmutable' <<<"$release" >/dev/null; then
    echo "::error::$tag was published but is not immutable: turn on immutable releases in https://github.com/$repo/settings (General > Releases). This release stays mutable; the next one will be immutable." >&2
    exit 1
fi
jq -e --arg asset "$asset" --arg digest "sha256:$checksum" \
    'any(.assets[]; .name == $asset and .digest == $digest)' <<<"$release" >/dev/null ||
    { echo "::error::$tag is missing $asset with digest sha256:$checksum" >&2; exit 1; }
