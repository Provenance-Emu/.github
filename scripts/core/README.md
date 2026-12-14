# Core-* XCFramework tooling

Shared by every `Core-<Name>` engine repo through the reusable workflows
`.github/workflows/build-core.yml` and `release-core.yml`. A core calls both
at one commit of this repo and passes the same SHA as `tooling-ref`, so the
scripts always match the workflow that runs them.

- `build-binary.py` builds the static engine XCFramework from `engine.json`. An optional `exclude_sdks` list (for example `["xros", "xrsimulator", "watchos", "watchsimulator"]`) leaves out SDKs the engine cannot build for. `link_frameworks` names Apple frameworks the engine needs (module-map `link framework`, and both smoke links).
- `test-binary.py` and `test-swiftpm.py` check the archive and a SwiftPM consumer.
- `auto-release.sh` decides whether a merge ships a new patch release.
- `publish-binary.sh` stamps `Package.swift` and attaches the archive to the release.

Moved here from Core-Stella on 2026-12-14.
