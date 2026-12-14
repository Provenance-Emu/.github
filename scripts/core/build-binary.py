#!/usr/bin/env python3
"""Build a static XCFramework from a checked-out engine and its pinned build config."""
import concurrent.futures
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

MATRIX = [
    ("iphoneos", "ios17.0", "", ("arm64",)),
    ("iphonesimulator", "ios17.0", "-simulator", ("arm64", "x86_64")),
    ("appletvos", "tvos17.0", "", ("arm64",)),
    ("appletvsimulator", "tvos17.0", "-simulator", ("arm64", "x86_64")),
    ("macosx", "macos14.0", "", ("arm64", "x86_64")),
    ("macosx", "ios17.0", "-macabi", ("arm64", "x86_64")),
    ("xros", "xros1.0", "", ("arm64",)),
    ("xrsimulator", "xros1.0", "-simulator", ("arm64",)),
    ("watchos", "watchos9.0", "", ("arm64_32",)),
    ("watchsimulator", "watchos9.0", "-simulator", ("arm64", "x86_64")),
]


def target_matrix(config):
    """The slices to build: every MATRIX entry, less any SDK in engine.json's
    `exclude_sdks` (for engines that can't build there, e.g. OpenGL ES on xros)."""
    versions = config.get("target_versions", {})
    excluded = set(config.get("exclude_sdks", []))
    if unknown := excluded - {sdk for sdk, *_ in MATRIX}:
        raise SystemExit(f"exclude_sdks: unknown SDKs {sorted(unknown)}")
    return [(sdk, versions.get(sdk, platform), variant, archs)
            for sdk, platform, variant, archs in MATRIX if sdk not in excluded]


C_SUFFIXES = {".c", ".m"}


def is_c(source, config):
    """Whether a source compiles as C or Objective-C: clang++ treats every input as C++."""
    return Path(source).suffix in C_SUFFIXES and config["compiler"] != "clang++"


def under(source, prefix):
    """Whether a source lies under a `source_flags` key: the path itself or a directory of it."""
    prefix = prefix.rstrip("/")
    return source == prefix or source.startswith(prefix + "/")


def source_flags(root, config, source):
    """Flags for one source: its language's, then those of every `source_flags` key it lies under.

    A `-I` path there is relative to the repository, like `includes`.
    """
    flags = list(config.get("c_flags" if is_c(source, config) else "cxx_flags", []))
    for prefix, extra in config.get("source_flags", {}).items():
        if under(source, prefix):
            flags.extend(f"-I{root / flag[2:]}" if flag.startswith("-I") else flag for flag in extra)
    return flags


def prefix_mode(source, config):
    """How a source gets the prefix header: "pch", "text" or None.

    The PCH is plain C++ built with the shared flags, and Clang only loads it into a source with the
    same language and options. C and Objective-C sources get no prefix; Objective-C++ sources and
    sources with their own `source_flags` include the header as text.
    """
    if is_c(source, config):
        return None
    if Path(source).suffix == ".mm" or any(under(source, prefix) for prefix in config.get("source_flags", {})):
        return "text"
    return "pch"


def run(*command):
    subprocess.run(command, check=True)


def output(*command):
    return subprocess.check_output(command, text=True).strip()


def main():
    root, destination = (Path(arg).resolve() for arg in sys.argv[1:])
    config = json.loads((root / "engine.json").read_text())
    engine = root / config["engine"]
    # A submodule engine pins its commit in `revision`. Without `revision` the
    # engine is vendored in this repository, so this repository's commit pins it.
    if "revision" in config:
        if output("git", "-C", engine, "rev-parse", "HEAD") != config["revision"]:
            raise SystemExit("Engine checkout does not match engine.json")
        if output("git", "-C", engine, "status", "--porcelain"):
            raise SystemExit("Engine checkout has local changes")
    else:
        # The engine must be a real directory tree in this commit: not a
        # submodule (gitlink) or a symlink, which this commit doesn't pin.
        path = os.path.normpath(config["engine"])
        entry = output("git", "-C", root, "ls-tree", "-d", "HEAD", "--", path)
        if engine.is_symlink() or not engine.is_dir() or not entry.startswith("040000 tree ") or not entry.endswith("\t" + path):
            raise SystemExit("engine names no submodule or tracked directory")
        # Everything the build reads comes from this repository, so the
        # worktree must match the commit: no edits or untracked files anywhere
        # (whatever the local status settings), no ignored files in the engine,
        # and no index flags anywhere that hide edits from status.
        status = ("git", "-C", root, "-c", "status.showUntrackedFiles=all", "status", "--porcelain",
                  "--untracked-files=all", "--ignore-submodules=none")
        hidden = [line for line in output("git", "-C", root, "ls-files", "-v").splitlines()
                  if line[:1].islower() or line.startswith("S ")]
        if output(*status) or output(*status, "--ignored", "--", path) or hidden:
            raise SystemExit("Core checkout has local changes")

    licenses = config["license"] if isinstance(config["license"], list) else [config["license"]]
    if not licenses or not all(isinstance(path, str) and (root / path).is_file() for path in licenses):
        raise SystemExit("license must name one or more files")
    licenses = config["license"] if isinstance(config["license"], list) else [config["license"]]
    if not licenses or not all(isinstance(path, str) and (root / path).is_file() for path in licenses):
        raise SystemExit("license must name one or more files")
    for prefix, extra in config.get("source_flags", {}).items():
        if not any(under(source, prefix) for source in config["sources"]):
            raise SystemExit(f"source_flags prefix {prefix!r} matches no source")
        if "-I" in extra:
            raise SystemExit(f"source_flags {prefix!r}: write include paths as -Ipath, not -I path")
    destination.mkdir(parents=True)
    name = config["module"]
    headers = destination / "Headers"
    rewrites = config.get("header_rewrites", {})
    # Check every rule before copying anything, so a bad config fails fast.
    if unknown := set(rewrites) - set(config["headers"].values()):
        raise SystemExit(f"header_rewrites names headers that are not installed: {sorted(unknown)}")
    for installed, rules in rewrites.items():
        for rule in rules:
            if not (isinstance(rule, list) and len(rule) == 2 and all(isinstance(part, str) for part in rule)):
                raise SystemExit(f"{installed}: header rewrite {rule!r} must be [old, new] strings")
            if not rule[0]:
                raise SystemExit(f"{installed}: header rewrite has an empty target")
    for source, installed in config["headers"].items():
        target = headers / installed
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / source, target)
        # Flattened headers can't keep include paths that point into the engine's own tree.
        if installed in rewrites:
            # Rewrite bytes, not text, so headers in any encoding keep every other byte unchanged.
            data = target.read_bytes()
            for old, new in rewrites[installed]:
                if old.encode() not in data:
                    raise SystemExit(f"{installed}: header rewrite target {old!r} not found")
                data = data.replace(old.encode(), new.encode())
            target.write_bytes(data)
    # Xcode installs static XCFramework headers from every dependency into the same include directory.
    module_directory = headers / name
    module_directory.mkdir(exist_ok=True)
    modulemap = [f"module {name} {{"]
    # A C++ engine's headers only import into C++ and Objective-C++ consumers.
    modulemap.extend(f"    requires {feature}" for feature in config.get("module_requires", []))
    module_headers = config.get("module_headers", list(config["headers"].values()))
    if unknown := set(module_headers) - set(config["headers"].values()):
        raise SystemExit(f"module_headers names headers that are not installed: {sorted(unknown)}")
    for installed in module_headers:
        relative_header = os.path.relpath(headers / installed, module_directory)
        modulemap.append(f'    header "{relative_header}"')
    # Autolinking only reaches consumers that import the module. A C++ engine's
    # consumers usually #include its headers instead, so they also link the
    # `link` libraries themselves (test-swiftpm.py does the same); the lines stay
    # for those that import it, such as Swift with C++ interop.
    modulemap.extend(f'    link "{library}"' for library in config["link"])
    modulemap.extend(f'    link framework "{framework}"' for framework in config.get("link_frameworks", []))
    modulemap.extend(["    export *", "}"])
    (module_directory / "module.modulemap").write_text("\n".join(modulemap) + "\n")

    libraries = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 1)) as executor:
        for sdk, platform, variant, architectures in target_matrix(config):
            sysroot = output("xcrun", "--sdk", sdk, "--show-sdk-path")
            compiler = output("xcrun", "--sdk", sdk, "--find", config["compiler"])
            slice_dir = destination / (sdk + variant)
            slice_dir.mkdir()
            archives = []
            for arch in architectures:
                objects = slice_dir / arch
                objects.mkdir()
                print(f"Building {arch}-apple-{platform}{variant}", flush=True)
                flags = [
                    "-target", f"{arch}-apple-{platform}{variant}", "-isysroot", sysroot,
                    "-O2", "-gline-tables-only", f"-fdebug-prefix-map={root}=.", "-DNDEBUG", "-I", str(root / "include"), *config["flags"],
                    *(f"-I{root / path}" for path in config["includes"]),
                ]
                prefix = config.get("platform_prefix_headers", {}).get(sdk, config.get("prefix_header"))
                modes = [prefix_mode(source, config) if prefix else None for source in config["sources"]]
                precompiled = objects / "prefix.pch"
                if "pch" in modes:
                    run(compiler, *flags, *config.get("cxx_flags", []), "-x", "c++-header", root / prefix, "-o", precompiled)
                prefix_args = {None: []}
                if prefix:
                    prefix_args.update(text=["-include", root / prefix], pch=["-include-pch", precompiled])
                paths = [objects / f"{index}.o" for index in range(len(config["sources"]))]
                jobs = [
                    executor.submit(
                        run, compiler, *flags, *prefix_args[mode], *source_flags(root, config, source),
                        "-c", root / source, "-o", obj,
                    )
                    for source, mode, obj in zip(config["sources"], modes, paths, strict=True)
                ]
                try:
                    for job in concurrent.futures.as_completed(jobs):
                        job.result()
                except BaseException:
                    for job in jobs:
                        job.cancel()
                    raise
                archive = objects / f"{name}.a"
                run("xcrun", "libtool", "-static", "-o", archive, *paths)
                archives.append(archive)
            library = slice_dir / f"{name}.a"
            run("xcrun", "lipo", "-create", *archives, "-output", library)
            actual = output("xcrun", "lipo", "-archs", library).split()
            if set(actual) != set(architectures):
                raise SystemExit(f"{sdk}{variant}: unexpected architectures {actual}")
            libraries.extend(["-library", library, "-headers", headers])

    framework = destination / f"{name}.xcframework"
    run("xcodebuild", "-create-xcframework", *libraries, "-output", framework)
    with (framework / "Info.plist").open("rb") as info:
        slices = plistlib.load(info)["AvailableLibraries"]
    if len(slices) != len(target_matrix(config)):
        raise SystemExit("Unexpected XCFramework slice count")
    licenses = config["license"]
    if isinstance(licenses, str):
        shutil.copyfile(root / licenses, framework / "LICENSE.txt")
    else:
        # Bytes, so a notice in any encoding is copied as it is.
        (framework / "LICENSE.txt").write_bytes(
            b"\n\n".join(f"== {path} ==\n\n".encode() + (root / path).read_bytes() for path in licenses)
        )
    archive = destination / f"{name}.xcframework.zip"
    run("ditto", "-c", "-k", "--keepParent", framework, archive)
    (destination / "checksum.txt").write_text(
        output("swift", "package", "compute-checksum", archive) + "\n"
    )


if __name__ == "__main__":
    main()
