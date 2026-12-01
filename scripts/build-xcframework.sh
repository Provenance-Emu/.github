#!/usr/bin/env bash
# Builds <Module>.xcframework.zip and its SwiftPM checksum from a Swift package.
#
#   build-xcframework.sh <package dir> <output dir> <module> [<module> ...]
#
# One dynamic framework per module, one slice per platform the package declares
# (device and simulator), with the Swift interface and the module's resource bundle.
# The package's manifest must make its library products dynamic when
# PV_XCFRAMEWORK_BUILD is set; see docs/xcframework-releases.md.
#
# Modules are built in the order given. Each finished one is left in
# <package dir>/.xcframework-build and named in PV_XCFRAMEWORK_PREBUILT, so a manifest
# can hand it to the modules after it as a binary target. List a module after the
# modules it imports, or their code is linked into it a second time.
#
# Interfaces name modules through aliases, so a module that declares a type of its own
# name (PVWebServer) still reads in compilers before Swift 6.3.
#
# Each module is compiled under its own package name: Swift will not load a prebuilt
# module that claims the package of the code importing it. `package` access therefore
# cannot cross modules in a released package.
set -euo pipefail

script_dir="$(cd "$(dirname "$0")" && pwd)"
package_dir="$(cd "$1" && pwd)"
mkdir -p "$2"
output="$(cd "$2" && pwd)"
shift 2
modules=("$@")
[[ ${#modules[@]} -gt 0 ]] || { echo "No modules given" >&2; exit 1; }

cd "$package_dir"
export PV_XCFRAMEWORK_BUILD=1
manifest="$(xcrun swift package dump-package)"
package_name="$(jq -r .name <<<"$manifest")"

destinations=()
destination_list="$("$script_dir/xcframework-destinations.sh" <<<"$manifest")"
while IFS= read -r platform; do
    [[ -z "$platform" ]] || destinations+=("$platform")
done <<<"$destination_list"
# PV_XCFRAMEWORK_PLATFORMS narrows the list for a quick local check, e.g. "iOS Simulator".
if [[ -n "${PV_XCFRAMEWORK_PLATFORMS:-}" ]]; then
    IFS='|' read -r -a destinations <<<"$PV_XCFRAMEWORK_PLATFORMS"
fi

scratch="$(mktemp -d)"
prebuilt_dir="$package_dir/.xcframework-build"
rm -rf "$prebuilt_dir"
trap 'rm -rf "$scratch" "$prebuilt_dir"' EXIT
export PV_XCFRAMEWORK_PREBUILT=""

for module in "${modules[@]}"; do
    framework_args=()
    for platform in "${destinations[@]}"; do
        slice="$scratch/$module/${platform//[^a-zA-Z]/_}"
        # The distributed module needs a resilient ABI. Private, statically linked
        # dependencies may contain valid source that cannot emit a stable interface.
        xcodebuild archive -quiet -scheme "$module" \
            -destination "generic/platform=$platform" \
            -archivePath "$slice/archive" -derivedDataPath "$slice/derived" \
            -skipPackagePluginValidation -skipMacroValidation \
            DEBUG_INFORMATION_FORMAT=dwarf-with-dsym SKIP_INSTALL=NO "PV_DISTRIBUTE_${module}=YES" \
            'BUILD_LIBRARY_FOR_DISTRIBUTION=$(PV_DISTRIBUTE_$(PRODUCT_MODULE_NAME):default=NO)' CODE_SIGNING_ALLOWED=NO \
            SWIFT_PACKAGE_NAME="${module}_xcframework" \
            OTHER_SWIFT_FLAGS='$(inherited) -Xfrontend -alias-module-names-in-module-interface'

        framework="$(find "$slice/archive.xcarchive/Products" -name "$module.framework" -print -quit)"
        products="$slice/derived/Build/Intermediates.noindex/ArchiveIntermediates/$module/BuildProductsPath"
        swiftmodule="$(find "$products" -name "$module.swiftmodule" -type d -print -quit)"
        bundle="$(find "$products" -name "${package_name}_$module.bundle" -print -quit)"
        [[ -n "$framework" && -n "$swiftmodule" ]] || {
            echo "Missing framework or Swift module for $module on $platform" >&2
            exit 1
        }
        [[ -n "$(find "$swiftmodule" -name '*.swiftinterface' -print -quit)" ]] || {
            echo "No Swift interface for $module on $platform" >&2
            exit 1
        }

        # macOS frameworks are versioned; everything goes under Versions/Current.
        root="$framework"
        resources="$framework"
        if [[ -d "$framework/Versions/Current" ]]; then
            root="$framework/Versions/Current"
            resources="$root/Resources"
            ln -s Versions/Current/Modules "$framework/Modules"
        fi
        mkdir -p "$root/Modules"
        ditto "$swiftmodule" "$root/Modules/$module.swiftmodule"
        # Bundle.module looks for <package>_<target>.bundle beside the code that asks.
        if [[ -n "$bundle" ]]; then
            mkdir -p "$resources"
            ditto "$bundle" "$resources/${package_name}_$module.bundle"
        fi
        dsym="$slice/archive.xcarchive/dSYMs/$module.framework.dSYM"
        [[ -d "$dsym" ]] || {
            echo "Missing archived dSYM for $module on $platform" >&2
            exit 1
        }
        framework_args+=(-framework "$framework" -debug-symbols "$dsym")
        rm -rf "$slice/derived"
    done

    xcodebuild -create-xcframework "${framework_args[@]}" -output "$scratch/$module.xcframework"
    ditto -c -k --norsrc --noextattr --keepParent "$scratch/$module.xcframework" "$output/$module.xcframework.zip"
    xcrun swift package compute-checksum "$output/$module.xcframework.zip" > "$output/$module.xcframework.zip.sha256"
    echo "$module: $(cat "$output/$module.xcframework.zip.sha256")"

    mkdir -p "$prebuilt_dir"
    ditto "$scratch/$module.xcframework" "$prebuilt_dir/$module.xcframework"
    PV_XCFRAMEWORK_PREBUILT="${PV_XCFRAMEWORK_PREBUILT:+$PV_XCFRAMEWORK_PREBUILT }$module"
done
