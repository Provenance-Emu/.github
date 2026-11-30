#!/usr/bin/env bash
# Print one xcodebuild destination per line from a SwiftPM JSON manifest on stdin.
set -euo pipefail
manifest="$(cat)"
destinations=()
while read -r platform; do
    case "$platform" in
        ios) destinations+=('iOS' 'iOS Simulator') ;;
        tvos) destinations+=('tvOS' 'tvOS Simulator') ;;
        watchos) destinations+=('watchOS' 'watchOS Simulator') ;;
        visionos) destinations+=('visionOS' 'visionOS Simulator') ;;
        macos) destinations+=('macOS') ;;
        maccatalyst) destinations+=('macOS,variant=Mac Catalyst') ;;
        *) echo "Unknown platform in manifest: $platform" >&2; exit 1 ;;
    esac
done < <(jq -r '.platforms[].platformName' <<<"$manifest")
# Mac Catalyst comes with iOS: a source package that declares iOS builds for Catalyst
# whether or not its manifest lists it, and apps with a Catalyst target rely on that.
if [[ " ${destinations[*]} " == *" iOS "* && " ${destinations[*]} " != *"Mac Catalyst"* ]]; then
    destinations+=('macOS,variant=Mac Catalyst')
fi
printf '%s\n' "${destinations[@]}"
