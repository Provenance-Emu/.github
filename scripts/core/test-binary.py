#!/usr/bin/env python3
"""Compile and link a separate consumer against each packaged architecture."""
import importlib.util
import json
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile

spec = importlib.util.spec_from_file_location("build_binary", Path(__file__).with_name("build-binary.py"))
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def main():
    root, framework = (Path(arg).resolve() for arg in sys.argv[1:])
    config = json.loads((root / "engine.json").read_text())
    with (framework / "Info.plist").open("rb") as info:
        slices = plistlib.load(info)["AvailableLibraries"]
    platforms = {
        "iphoneos": ("ios", None), "iphonesimulator": ("ios", "simulator"),
        "appletvos": ("tvos", None), "appletvsimulator": ("tvos", "simulator"),
        "macosx": ("macos", None), "xros": ("xros", None),
        "xrsimulator": ("xros", "simulator"), "watchos": ("watchos", None),
        "watchsimulator": ("watchos", "simulator"),
    }
    matrix = builder.target_matrix(config)
    tested = set()
    with tempfile.TemporaryDirectory() as scratch:
        for sdk, platform, variant, architectures in matrix:
            key = ("ios", "maccatalyst") if variant == "-macabi" else platforms[sdk]
            entry, = [item for item in slices if
                      (item["SupportedPlatform"], item.get("SupportedPlatformVariant")) == key]
            assert set(entry["SupportedArchitectures"]) == set(architectures), entry
            directory = framework / entry["LibraryIdentifier"]
            library = directory / entry["LibraryPath"]
            headers = directory / entry["HeadersPath"]
            assert (headers / config["module"] / "module.modulemap").is_file(), "missing namespaced module map"
            assert not (headers / "module.modulemap").exists(), "root module map conflicts with other XCFrameworks"
            sysroot = builder.output("xcrun", "--sdk", sdk, "--show-sdk-path")
            for arch in architectures:
                target = f"{arch}-apple-{platform}{variant}"
                binary = Path(scratch) / target
                builder.run(
                    "xcrun", "--sdk", sdk, "clang", "-target", target, "-isysroot", sysroot,
                    "-fmodules", f"-fmodules-cache-path={scratch}/modules", "-I", headers,
                    *config.get("smoke_flags", []), "-g0", root / config.get("smoke", "smoke/main.m"), library, *(f"-l{lib}" for lib in config["link"]),
                    *(arg for fw in config.get("link_frameworks", []) for arg in ("-framework", fw)),
                    "-o", binary,
                )
                # The smoke consumer is built without -g, so these line records must come from the archive.
                symbols = Path(scratch) / (target + ".dSYM")
                builder.run("xcrun", "dsymutil", binary, "-o", symbols)
                with tempfile.TemporaryFile(mode="w+") as lines:
                    subprocess.run(["xcrun", "dwarfdump", "--debug-line", symbols], stdout=lines, check=True)
                    lines.seek(0)
                    assert any(line.startswith("0x") for line in lines), f"No linked core line table for {target}"
                if sdk == "macosx" and not variant and arch == builder.output("uname", "-m"):
                    subprocess.run([binary], check=True)
                tested.add(target)
                print(f"Verified {target}", flush=True)
    assert len(tested) == sum(len(archs) for _, _, _, archs in matrix)


if __name__ == "__main__":
    main()
