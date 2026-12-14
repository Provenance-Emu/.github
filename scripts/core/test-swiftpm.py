#!/usr/bin/env python3
"""Link and run the smoke consumer with SwiftPM's XCFramework integration."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


HEADER_SUFFIXES = {".h", ".hh", ".hpp", ".hxx", ".inc"}


def swift_string(text):
    """A Swift string literal for any text."""
    return '"' + "".join(c if c.isascii() and c.isprintable() and c not in '"\\' else f"\\u{{{ord(c):x}}}" for c in text) + '"'


def main():
    repository = Path(sys.argv[1]).resolve()
    artifact = Path(sys.argv[2]).resolve()
    config = json.loads((repository / "engine.json").read_text())
    module = config["module"]
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        smoke = Path(config.get("smoke", "smoke/main.m"))
        # The source and the headers beside it, which it may include.
        target = root / "Sources/Smoke"
        target.mkdir(parents=True)
        for path in (repository / smoke).parent.iterdir():
            if path.name == smoke.name or (path.is_file() and path.suffix in HEADER_SUFFIXES):
                shutil.copyfile(path, target / path.name)
        shutil.copyfile(artifact, root / artifact.name)
        flags = ", ".join(swift_string(flag) for flag in config.get("smoke_flags", []))
        settings = "cSettings" if smoke.suffix in {".c", ".m"} else "cxxSettings"
        # A C++ consumer includes the headers rather than importing the module, so the module
        # map's `link` lines never apply and it names the libraries itself, as Provenance does.
        # A C consumer that #includes the headers (rather than importing the module)
        # misses the autolink too, so name the libraries and frameworks every time.
        linked = ", ".join([f".linkedLibrary({swift_string(lib)})" for lib in config["link"]] +
                           [f".linkedFramework({swift_string(fw)})" for fw in config.get("link_frameworks", [])])
        (root / "Package.swift").write_text(f"""// swift-tools-version:6.0
import PackageDescription
let package = Package(
    name: "Consumer",
    platforms: [.macOS(.v14)],
    targets: [
        .binaryTarget(name: "{module}", path: "{artifact.name}"),
        .executableTarget(
            name: "Smoke", dependencies: ["{module}"], sources: [{swift_string(smoke.name)}],
            {settings}: [.unsafeFlags([{flags}])],
            linkerSettings: [{linked}]
        )
    ]
)
""")
        subprocess.run(["swift", "run", "Smoke"], cwd=root, check=True)


if __name__ == "__main__":
    main()
