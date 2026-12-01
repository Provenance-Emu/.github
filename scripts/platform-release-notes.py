#!/usr/bin/env python3
"""Write release Markdown using the manifest and the binaries SwiftPM downloads."""
import json
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

PLATFORMS = {"ios": "iOS", "tvos": "tvOS", "macos": "macOS", "maccatalyst": "Mac Catalyst",
             "watchos": "watchOS", "visionos": "visionOS"}


def version(value):
    parts = [int(part) for part in value.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def inspect(archive, minimums):
    slices = {}
    seen = set()
    with zipfile.ZipFile(archive) as bundle, tempfile.TemporaryDirectory() as tmp:
        root = archive.name.removesuffix(".zip") + "/"
        info = plistlib.loads(bundle.read(root + "Info.plist"))
        for lib in info["AvailableLibraries"]:
            platform = lib["SupportedPlatform"]
            variant = lib.get("SupportedPlatformVariant", "")
            platform = {"xros": "visionos"}.get(platform, platform)
            if variant == "maccatalyst":
                platform = "maccatalyst"
            binary = lib.get("BinaryPath") or (lib["LibraryPath"] + "/" + Path(lib["LibraryPath"]).stem)
            member = root + lib["LibraryIdentifier"] + "/" + binary
            local = Path(tmp) / "binary"
            with bundle.open(member) as src, local.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            output = subprocess.check_output(["xcrun", "vtool", "-show-build", str(local)], text=True)
            kind = "Simulator" if variant == "simulator" else "Native" if platform in ("macos", "maccatalyst") else "Device"
            seen.add((platform, kind))
            architectures = lib["SupportedArchitectures"]
            # A universal framework can mix legacy and modern load commands.
            versions = re.findall(
                r"(?:^\s*minos\s+|cmd LC_VERSION_MIN_[A-Z]+\s+cmdsize \d+\s+version )([0-9.]+)\s*$",
                output, re.M,
            )
            if len(versions) != len(architectures):
                raise ValueError(f"Missing Mach-O minimum OS in {member}")
            floors = [max(minimums.get(platform, ()), version(v)) for v in versions]
            if len(set(floors)) == 1:
                slices[(platform, kind)] = floors[0]
            else:
                names = re.findall(r"\(architecture ([^)]+)\):", output)
                if set(names) != set(architectures) or len(names) != len(floors):
                    raise ValueError(f"Architecture mismatch in {member}")
                for arch, floor in zip(names, floors):
                    slices[(platform, f"{kind} ({arch})")] = floor
    expected = {(p, k) for p in minimums for k in (["Native"] if p in ("macos", "maccatalyst") else ["Device", "Simulator"])}
    if expected and seen != expected:
        raise ValueError(f"{archive.name}: mismatched manifest and archive slices: {seen ^ expected}")
    return slices


def main():
    package, dist = map(Path, sys.argv[1:])
    manifest = json.loads(subprocess.check_output(["xcrun", "swift", "package", "--package-path", str(package), "dump-package"]))
    minimums = {p["platformName"]: version(p["version"]) for p in manifest["platforms"]}
    if "ios" in minimums:
        minimums.setdefault("maccatalyst", minimums["ios"])
    archives = sorted(dist.glob("*.xcframework.zip"))
    if not archives:
        raise ValueError("No XCFramework archives")
    groups = {}
    for archive in archives:
        key = tuple(sorted(inspect(archive, minimums).items()))
        groups.setdefault(key, []).append(archive.name.removesuffix(".xcframework.zip"))
    print("## Supported platforms")
    for rows, modules in groups.items():
        if len(groups) > 1:
            print("\n### " + ", ".join(modules))
        print("\n| Platform | Minimum OS | Build |\n| --- | --- | --- |")
        for platform, label in PLATFORMS.items():
            by_version = {}
            for (p, kind), floor in rows:
                if p == platform:
                    by_version.setdefault(floor, []).append(kind)
            for floor, kinds in by_version.items():
                print(f"| {label} | {'.'.join(map(str, floor))}+ | {', '.join(kinds)} |")


if __name__ == "__main__":
    main()
