#!/usr/bin/env python3
"""Write docs/cores.md: every emulator core, how Provenance uses it, and each engine repo's state.

Provenance's develop branch is the source of truth for what the app links. For each
Cores/<dir> its Package.swift says whether the engine comes from a Core-* release
(`let engineRelease = (package:, version:, revision:, submodule:)`, the pattern
Scripts/cores/prebuilt_cores.py reads) or compiles from source. Each engine repo's
releases, unreleased commits and latest CI run come from the GitHub API.

    git clone --depth 1 -b develop https://github.com/Provenance-Emu/Provenance /tmp/pv
    GH_TOKEN=$(gh auth token) python3 scripts/core/core-dashboard.py --provenance /tmp/pv

stdlib only. Needs a token that can read the org's public repos (the workflow's own).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
ORG = "Provenance-Emu"
TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
CONFIG = json.loads((HERE / "cores.json").read_text())

RELEASE = re.compile(
    r"let engineRelease = \(\s*"
    r'package:\s*"(?P<package>[^"]+)",\s*'
    r"version:\s*Version\((?P<major>\d+),\s*(?P<minor>\d+),\s*(?P<patch>\d+)\),\s*"
    r'revision:\s*"(?P<revision>[0-9a-f]{40})",\s*'
    r'submodule:\s*"(?P<submodule>[^"]+)"\s*\)')
ARCHIVE = re.compile(r'let engineRelease = "(?P<tag>[^"]+)"')
SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
CORE_REPO = re.compile(r"^(Core-.+|.+-[Cc]ore)$")


# --- GitHub ---------------------------------------------------------------

def api(path: str):
    request = urllib.request.Request(f"https://api.github.com/{path}")
    request.add_header("Accept", "application/vnd.github+json")
    if TOKEN:
        request.add_header("Authorization", f"Bearer {TOKEN}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code in (403, 404, 409):  # 409: empty repository
            return None
        raise


def org_core_repos() -> list[dict]:
    repos, page = [], 1
    while True:
        batch = api(f"orgs/{ORG}/repos?type=all&per_page=100&page={page}")
        if batch is None:  # token can't list the org: fall back to the known names
            print("org listing unavailable, using known_repos", file=sys.stderr)
            return [r for name in CONFIG["known_repos"] if (r := api(f"repos/{ORG}/{name}"))]
        repos += batch
        if len(batch) < 100:
            break
        page += 1
    return [r for r in repos if CORE_REPO.match(r["name"])]


def semver(tag: str):
    match = SEMVER.match(tag)
    return tuple(int(p) for p in match.groups()) if match else None


@dataclass
class Repo:
    name: str
    url: str
    branch: str
    archived: bool
    fork: bool
    pushed: str
    releases: list[dict] = field(default_factory=list)
    latest: dict | None = None
    unreleased: int | None = None
    last_commit: str | None = None
    ci: dict | None = None

    @property
    def renamed(self) -> bool:
        return self.name.startswith("Core-")

    def has_tag(self, version: str) -> bool:
        return any(r["tag_name"] in (version, f"v{version}") for r in self.releases)


def load_repo(meta: dict) -> Repo:
    repo = Repo(meta["name"], meta["html_url"], meta["default_branch"], meta["archived"],
                meta["fork"], meta["pushed_at"][:10])
    path = f"repos/{ORG}/{repo.name}"
    repo.releases = [r for r in api(f"{path}/releases?per_page=100") or [] if not r["draft"]]
    stable = [r for r in repo.releases if semver(r["tag_name"])]
    if stable:
        repo.latest = max(stable, key=lambda r: semver(r["tag_name"]))
    elif repo.releases:  # older repos tag engine-1.0.0 and the like
        repo.latest = max(repo.releases, key=lambda r: r["published_at"] or "")
    head = api(f"{path}/commits/{repo.branch}")
    if head:
        repo.last_commit = head["commit"]["committer"]["date"][:10]
    if repo.latest:
        compare = api(f"{path}/compare/{repo.latest['tag_name']}...{repo.branch}")
        repo.unreleased = compare["ahead_by"] if compare else None
    runs = api(f"{path}/actions/runs?branch={repo.branch}&per_page=1")
    if runs and runs.get("workflow_runs"):
        repo.ci = runs["workflow_runs"][0]
    return repo


# --- Provenance -----------------------------------------------------------

@dataclass
class Core:
    dir: str
    mode: str            # prebuilt | source | submodule | archive
    repo: str | None
    pinned: str | None = None
    revision: str | None = None
    submodule_sha: str | None = None
    note: str = ""


def git(provenance: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(provenance), *args], check=True,
                          capture_output=True, text=True).stdout


def submodule_urls(provenance: Path, ref: str) -> dict[str, str]:
    try:
        text = git(provenance, "show", f"{ref}:.gitmodules")
    except subprocess.CalledProcessError:
        return {}
    urls, path = {}, None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("path"):
            path = line.split("=", 1)[1].strip()
        elif line.startswith("url") and path:
            urls[path] = line.split("=", 1)[1].strip()
    return urls


def gitlink(provenance: Path, ref: str, path: str) -> str | None:
    out = git(provenance, "ls-tree", ref, "--", path).split()
    return out[2] if len(out) >= 3 and out[0] == "160000" else None


def repo_name(url: str) -> str:
    return url.rstrip("/").removesuffix(".git").rsplit("/", 1)[-1]


def provenance_cores(provenance: Path, ref: str) -> list[Core]:
    urls = submodule_urls(provenance, ref)
    cores = []
    for line in git(provenance, "ls-tree", ref, "Cores/").splitlines():
        mode, kind, sha, path = line.split(maxsplit=3)
        name = path.split("/", 1)[1]
        if name in CONFIG["ignore"] or kind == "blob":
            continue
        if kind == "commit":  # the whole core is a submodule (older *-Core layout)
            url = urls.get(path, "")
            owned = f"github.com/{ORG}/".lower() in url.lower()
            cores.append(Core(name, "submodule", repo_name(url) if owned else None,
                              submodule_sha=sha, note=url if not owned else ""))
            continue
        try:
            manifest = git(provenance, "show", f"{ref}:{path}/Package.swift")
        except subprocess.CalledProcessError:
            manifest = ""
        # A core's engine repo: an alias, else a Core-*/*-Core submodule inside the core.
        alias = CONFIG["aliases"].get(name) or next(
            (repo_name(u) for p, u in urls.items()
             if p.startswith(f"{path}/") and CORE_REPO.match(repo_name(u))
             and f"github.com/{ORG}/".lower() in u.lower()), None)
        if release := RELEASE.search(manifest):
            sub = f"{path}/{release['submodule']}"
            cores.append(Core(name, "prebuilt", release["package"],
                              pinned=".".join(release[k] for k in ("major", "minor", "patch")),
                              revision=release["revision"], submodule_sha=gitlink(provenance, ref, sub)))
        elif archive := ARCHIVE.search(manifest):
            cores.append(Core(name, "archive", alias, pinned=archive["tag"],
                              note=f"in-repo archive release {archive['tag']}"))
        else:
            cores.append(Core(name, "source", alias))
    return cores


# --- Report ---------------------------------------------------------------

def link(repo: Repo | None, name: str | None) -> str:
    if repo:
        return f"[{repo.name}]({repo.url})"
    return name or "—"


def release_cell(repo: Repo | None) -> str:
    if not repo or not repo.latest:
        return "none"
    tag = repo.latest["tag_name"]
    return f"[{tag}]({repo.url}/releases/tag/{tag}) <sub>{(repo.latest['published_at'] or '')[:10]}</sub>"


def ci_cell(repo: Repo) -> str:
    run = repo.ci
    if not run:
        return "—"
    state = run["conclusion"] or run["status"]
    icon = {"success": "✅", "failure": "❌", "cancelled": "⚪", "skipped": "⚪"}.get(state, "🟡")
    return f"{icon} [{run['name']}]({run['html_url']})"


def core_status(core: Core, repo: Repo | None) -> tuple[str, list[str]]:
    """What the app does with this core, and anything that needs a person."""
    todo = []
    latest = repo.latest["tag_name"] if repo and repo.latest else None
    if core.mode == "prebuilt":
        if repo and not repo.has_tag(core.pinned):
            todo.append(f"{core.dir}: pins {core.repo} {core.pinned}, which has no release (builds fall back to source)")
            return f"⚠️ prebuilt {core.pinned} missing → source", todo
        if core.submodule_sha and core.submodule_sha != core.revision:
            todo.append(f"{core.dir}: engine submodule at {core.submodule_sha[:7]} but {core.pinned} was built "
                        f"from {core.revision[:7]} (builds fall back to source); release and repin")
            return f"⚠️ prebuilt {core.pinned}, submodule moved → source", todo
        text = f"📦 prebuilt {core.pinned}"
        if latest and semver(latest) and semver(latest) > semver(core.pinned):
            text += f" (latest {latest})"
            todo.append(f"{core.dir}: pins {core.pinned}, {repo.name} has {latest}")
        return text, todo
    if core.mode == "submodule":
        return f"🔗 submodule @ {core.submodule_sha[:7]}", todo
    if core.mode == "archive":
        return f"🗄️ {core.note}", todo
    if latest:
        todo.append(f"{core.dir}: compiles from source though {repo.name} has {latest}; wire the prebuilt")
        return f"🛠️ source (release {latest} not wired)", todo
    return "🛠️ source", todo


def render(cores: list[Core], repos: dict[str, Repo], ref_sha: str) -> str:
    todo: list[str] = []
    used = {c.repo for c in cores if c.repo}
    rows = []
    for core in sorted(cores, key=lambda c: c.dir.lower()):
        repo = repos.get(core.repo or "")
        status, items = core_status(core, repo)
        todo += items
        rows.append(f"| {core.dir} | {status} | {link(repo, core.repo)} | {release_cell(repo)} |")

    repo_rows = []
    for repo in sorted(repos.values(), key=lambda r: (not r.renamed, r.name.lower())):
        unreleased = "—" if repo.unreleased is None else str(repo.unreleased)
        if repo.unreleased and repo.latest:
            unreleased = f"[{repo.unreleased}]({repo.url}/compare/{repo.latest['tag_name']}...{repo.branch})"
            todo.append(f"{repo.name}: {repo.unreleased} commit(s) on {repo.branch} since {repo.latest['tag_name']}")
        elif repo.latest is None and repo.renamed and not repo.archived:
            todo.append(f"{repo.name}: no release yet")
        if repo.ci and repo.ci["conclusion"] == "failure":
            todo.append(f"{repo.name}: latest {repo.branch} run failed ([{repo.ci['name']}]({repo.ci['html_url']}))")
        if not repo.renamed and not repo.archived:
            todo.append(f"{repo.name}: not named Core-<Name> yet")
        in_app = "yes" if repo.name in used else "no"
        flags = " (archived)" if repo.archived else ""
        repo_rows.append(f"| [{repo.name}]({repo.url}){flags} | {in_app} | {release_cell(repo)} | "
                         f"{len(repo.releases)} | {unreleased} | {repo.last_commit or '—'} | {ci_cell(repo)} |")

    out = [
        "# Core status",
        "",
        "<!-- Generated by scripts/core/core-dashboard.py (workflow core-dashboard.yml). Do not edit. -->",
        "",
        f"How [Provenance `develop`](https://github.com/{ORG}/Provenance/tree/{ref_sha}) "
        f"(`{ref_sha[:7]}`) gets each core, and the state of every engine repo. "
        "📦 links a Core-* release through SwiftPM, 🛠️ compiles the engine in-repo, "
        "🔗 is a whole-core submodule, ⚠️ pins a prebuilt that builds can't use.",
        "",
        "## Needs attention",
        "",
        *([f"- {t}" for t in todo] or ["Nothing."]),
        "",
        "## Provenance cores",
        "",
        "| Core | App uses | Engine repo | Latest release |",
        "|---|---|---|---|",
        *rows,
        "",
        "## Engine repos",
        "",
        "| Repo | In app | Latest release | Releases | Unreleased commits | Last commit | Latest CI run |",
        "|---|---|---|---|---|---|---|",
        *repo_rows,
        "",
    ]
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--provenance", type=Path, required=True, help="Provenance checkout")
    parser.add_argument("--ref", default="HEAD", help="commit to read (default HEAD)")
    parser.add_argument("--output", type=Path, default=ROOT / "docs" / "cores.md")
    args = parser.parse_args()

    ref_sha = git(args.provenance, "rev-parse", args.ref).strip()
    cores = provenance_cores(args.provenance, args.ref)
    metas = {r["name"]: r for r in org_core_repos()}
    for core in cores:  # a core whose repo isn't Core-*/-Core named still gets a row
        if core.repo and core.repo not in metas and (meta := api(f"repos/{ORG}/{core.repo}")):
            metas[core.repo] = meta
    repos = {name: load_repo(meta) for name, meta in metas.items()}
    text = render(cores, repos, ref_sha)
    args.output.write_text(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as handle:
            handle.write(text)
    print(f"wrote {args.output}: {len(cores)} cores, {len(repos)} repos")
    return 0


if __name__ == "__main__":
    sys.exit(main())
