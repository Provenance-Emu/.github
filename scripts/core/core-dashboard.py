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
import time
import urllib.error
import urllib.parse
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
REPO_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def is_core_repo(name: str) -> bool:
    """Core-<Name>, or an older *-Core repo listed in cores.json (mupen64plus-core and
    other upstream forks also end in -core but aren't engine repos)."""
    return name.startswith("Core-") or name in CONFIG["known_repos"]


# --- GitHub ---------------------------------------------------------------

class Forbidden(Exception):
    pass


def api(path: str):
    """The decoded response, or None when GitHub says it doesn't exist (404, or 409 for an
    empty repository). Rate limits are waited out; any other error, including a 403 that
    isn't a rate limit, raises so the page never reports missing data as absent."""
    request = urllib.request.Request(f"https://api.github.com/{path}")
    request.add_header("Accept", "application/vnd.github+json")
    if TOKEN:
        request.add_header("Authorization", f"Bearer {TOKEN}")
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code in (404, 409):
                return None
            limited = error.code == 429 or (error.code == 403 and (
                error.headers.get("Retry-After") or error.headers.get("X-RateLimit-Remaining") == "0"))
            if limited and attempt == 3:
                raise RuntimeError(f"rate limited: {path}") from error
            if limited:
                reset = int(error.headers.get("X-RateLimit-Reset") or 0) - time.time()
                time.sleep(min(max(int(error.headers.get("Retry-After") or 0), reset, 5), 120))
                continue
            if error.code == 403:
                raise Forbidden(path) from error
            raise
    raise RuntimeError(f"rate limited: {path}")


def api_pages(path: str) -> list:
    items, page = [], 1
    sep = "&" if "?" in path else "?"
    while True:
        batch = api(f"{path}{sep}per_page=100&page={page}") or []
        items += batch
        if len(batch) < 100:
            return items
        page += 1


PARTIAL = False  # set when the org couldn't be listed and only known_repos were read


def org_core_repos() -> list[dict]:
    global PARTIAL
    try:
        repos = api_pages(f"orgs/{ORG}/repos?type=all")
    except Forbidden:  # a scoped token can't list the org: fall back to the known names
        print("org listing unavailable, using known_repos", file=sys.stderr)
        PARTIAL = True
        repos = []
        for name in CONFIG["known_repos"]:
            try:
                if meta := api(f"repos/{ORG}/{name}"):
                    repos.append(meta)
            except Forbidden:
                pass
    return [r for r in repos if is_core_repo(r["name"]) and not r.get("private")]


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

    def release(self, version: str) -> dict | None:
        return next((r for r in self.releases if r["tag_name"] in (version, f"v{version}")), None)


def has_binary(release: dict) -> bool:
    return any(a["name"].endswith(".xcframework.zip") for a in release.get("assets", []))


def load_repo(meta: dict) -> Repo:
    repo = Repo(meta["name"], meta["html_url"], meta["default_branch"], meta["archived"],
                meta["fork"], (meta.get("pushed_at") or "")[:10])
    path = f"repos/{ORG}/{repo.name}"
    branch = urllib.parse.quote(repo.branch, safe="")
    repo.releases = [r for r in api_pages(f"{path}/releases") if not r["draft"]]
    final = [r for r in repo.releases if not r["prerelease"]]
    stable = [r for r in final if semver(r["tag_name"])]
    if stable:
        repo.latest = max(stable, key=lambda r: semver(r["tag_name"]))
    elif final:  # older repos tag engine-1.0.0 and the like
        repo.latest = max(final, key=lambda r: r["published_at"] or "")
    head = api(f"{path}/commits/{branch}")
    if head:
        repo.last_commit = head["commit"]["committer"]["date"][:10]
    if repo.latest:
        compare = api(f"{path}/compare/{urllib.parse.quote(repo.latest['tag_name'], safe='')}...{branch}")
        repo.unreleased = compare["ahead_by"] if compare else None
    runs = api(f"{path}/actions/runs?branch={branch}&per_page=1")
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
    entries = subprocess.run(["git", "config", "-f", "-", "--get-regexp", r"^submodule\..*\.(path|url)$"],
                             input=text, capture_output=True, text=True).stdout
    fields: dict[str, dict[str, str]] = {}
    for line in entries.splitlines():
        key, _, value = line.partition(" ")
        name, _, attr = key[len("submodule."):].rpartition(".")
        fields.setdefault(name, {})[attr] = value
    return {f["path"]: f["url"] for f in fields.values() if "path" in f and "url" in f}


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
            manifest = re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", manifest, flags=re.S))
        except subprocess.CalledProcessError:
            manifest = ""
        # A core's engine repo: a Core-*/*-Core submodule inside the core, else an alias.
        alias = next((repo_name(u) for p, u in urls.items()
                      if p.startswith(f"{path}/") and is_core_repo(repo_name(u))
                      and f"github.com/{ORG}/".lower() in u.lower()), None) \
            or CONFIG["aliases"].get(name)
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

def esc(text: str) -> str:
    """Text from GitHub, safe inside a table cell or a link label."""
    text = " ".join(str(text).split())
    return re.sub(r"([\\`*_\[\]<>|])", r"\\\1", text)


def md_link(label: str, url: str) -> str:
    return f"[{esc(label)}](<{url.replace('>', '%3E').replace(' ', '%20')}>)"


def link(repo: Repo | None, name: str | None) -> str:
    if repo:
        return md_link(repo.name, repo.url)
    return esc(name) if name else "—"


def release_cell(repo: Repo | None) -> str:
    if not repo or not repo.latest:
        return "none"
    tag = repo.latest["tag_name"]
    return (f"{md_link(tag, f'{repo.url}/releases/tag/{urllib.parse.quote(tag)}')} "
            f"<sub>{(repo.latest['published_at'] or '')[:10]}</sub>")


def ci_cell(repo: Repo) -> str:
    run = repo.ci
    if not run:
        return "—"
    state = run["conclusion"] or run["status"]
    icon = {"success": "✅", "failure": "❌", "timed_out": "❌", "startup_failure": "❌",
            "cancelled": "⚪", "skipped": "⚪"}.get(state, "🟡")
    label = run["name"] if state in ("success", "failure") else f"{run['name']} ({state})"
    return f"{icon} {md_link(label, run['html_url'])}"


def core_status(core: Core, repo: Repo | None) -> tuple[str, list[str]]:
    """What the app does with this core, and anything that needs a person."""
    todo = []
    latest = repo.latest["tag_name"] if repo and repo.latest else None
    if core.mode == "prebuilt":
        if not repo:
            todo.append(f"{core.dir}: pins {core.repo} {core.pinned}, but that repo couldn't be read")
            return f"⚠️ prebuilt {core.pinned} unverified", todo
        release = repo.release(core.pinned)
        if not release:
            todo.append(f"{core.dir}: pins {core.repo} {core.pinned}, which has no release (builds fall back to source)")
            return f"⚠️ prebuilt {core.pinned} missing → source", todo
        if not has_binary(release):
            todo.append(f"{core.dir}: {core.repo} {core.pinned} has no XCFramework zip attached")
            return f"⚠️ prebuilt {core.pinned} has no binary", todo
        if not core.submodule_sha:
            todo.append(f"{core.dir}: engine submodule named by the manifest isn't a submodule on develop; "
                        f"can't check {core.pinned} against it")
            return f"⚠️ prebuilt {core.pinned}, submodule not found", todo
        if core.submodule_sha != core.revision:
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
    if latest and has_binary(repo.latest):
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
        todo += [esc(item) for item in items]
        rows.append(f"| {esc(core.dir)} | {esc(status)} | {link(repo, core.repo)} | {release_cell(repo)} |")

    repo_rows = []
    for repo in sorted(repos.values(), key=lambda r: (not r.renamed, r.name.lower())):
        unreleased = "—" if repo.unreleased is None else str(repo.unreleased)
        if repo.unreleased and repo.latest:
            compare = (f"{repo.url}/compare/{urllib.parse.quote(repo.latest['tag_name'], safe='')}..."
                       f"{urllib.parse.quote(repo.branch, safe='')}")
            unreleased = md_link(str(repo.unreleased), compare)
            todo.append(f"{repo.name}: {repo.unreleased} commit(s) on {esc(repo.branch)} since {esc(repo.latest['tag_name'])}")
        elif repo.latest is None and not repo.archived:
            todo.append(f"{repo.name}: no release yet")
        if repo.ci and repo.ci["conclusion"] in ("failure", "timed_out", "startup_failure", "action_required"):
            todo.append(f"{repo.name}: latest {esc(repo.branch)} run {'failed' if repo.ci['conclusion'] == 'failure' else repo.ci['conclusion'].replace('_', ' ')} ({md_link(repo.ci['name'], repo.ci['html_url'])})")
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
        *(["> ⚠️ The org's repo list couldn't be read, so only the repos in `cores.json` "
            "`known_repos` that this token can reach are shown.", ""] if PARTIAL else []),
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
        if core.repo and core.repo not in metas:
            if not REPO_NAME.match(core.repo):
                print(f"skipping odd repo name {core.repo!r} for {core.dir}", file=sys.stderr)
                core.repo = None
                continue
            try:
                if (meta := api(f"repos/{ORG}/{core.repo}")) and not meta.get("private"):
                    core.repo = meta["name"]  # GitHub follows renames: use the current name
                    metas.setdefault(meta["name"], meta)
            except Forbidden:
                if not PARTIAL:
                    raise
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
