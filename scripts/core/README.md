# Core-* XCFramework tooling

Shared by every `Core-<Name>` engine repo through the reusable workflows
`.github/workflows/build-core.yml` and `release-core.yml`. A core calls both
at one commit of this repo and passes the same SHA as `tooling-ref`, so the
scripts always match the workflow that runs them.

- `build-binary.py` builds the static engine XCFramework from `engine.json`. An optional `exclude_sdks` list (for example `["xros", "xrsimulator", "watchos", "watchsimulator"]`) leaves out SDKs the engine cannot build for. `link_frameworks` names Apple frameworks the engine needs (module-map `link framework`, and both smoke links).
- `test-binary.py` and `test-swiftpm.py` check the archive and a SwiftPM consumer.
- `auto-release.sh` decides whether a merge ships a new patch release.
- `publish-binary.sh` stamps `Package.swift` and attaches the archive to the release.
- `bump-engine.sh` (workflow `bump-engine.yml`) moves the engine submodule to the tip of its fork, updates `engine.json` `revision`, pushes to the default branch and dispatches the packaging workflow with the next patch version. Vendored engines (no `revision`) are skipped.

## Keeping engines current

Three scheduled steps, each in its own repo, so no cross-repo token is needed:

1. The engine fork (for example `Provenance-Emu/snes9x`, default branch `Provenance/master`) calls `sync-fork.yml` daily. It merges upstream's newest release tag (`mode: tags`) or branch tip (`mode: branch`) into the Provenance branch, keeps the Provenance patches and the fork's own workflows, and tags the result `pv-<version>`. A conflict fails the run and pushes nothing. See `scripts/forks/sync-upstream.sh`.
2. The `Core-<Name>` repo calls `bump-engine.yml` daily, an hour later. A moved engine is committed to master and released as the next patch; a failed build releases nothing.
3. Provenance's `core-pins.yml` opens one pull request that moves every core's `engineRelease` and submodule to the newest Core-* release.

Forks need Actions enabled (GitHub turns scheduled workflows off on forks until someone enables them in the Actions tab).

Moved here from Core-Stella on 2026-12-14.

## Dashboard

`core-dashboard.py` writes [`docs/cores.md`](../../docs/cores.md) and a styled `docs/cores.html` (served by Pages at provenance-emu.com/.github/; `.nojekyll` keeps Jekyll from replacing it with the rendered Markdown): for each
`Cores/<dir>` on Provenance `develop`, whether the app links a Core-* release
(and which) or compiles the engine, plus every engine repo's latest release,
commits since it, and latest CI run, with a "Needs attention" list on top. The
`Core dashboard` workflow reruns it every 3 hours and on dispatch. Map a core
to its repo in `cores.json` when neither its manifest nor a submodule names it.
