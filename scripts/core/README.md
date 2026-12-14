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

## Dashboard

`core-dashboard.py` writes [`docs/cores.md`](../../docs/cores.md) and a styled `docs/cores.html` (served by Pages at provenance-emu.com/.github/; `.nojekyll` keeps Jekyll from replacing it with the rendered Markdown): for each
`Cores/<dir>` on Provenance `develop`, whether the app links a Core-* release
(and which) or compiles the engine, plus every engine repo's latest release,
commits since it, and latest CI run, with a "Needs attention" list on top. The
`Core dashboard` workflow reruns it every 3 hours and on dispatch. Map a core
to its repo in `cores.json` when neither its manifest nor a submodule names it.
