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
import html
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
# A core can also take its prebuilt straight from the engine repo, with no engineRelease:
# an exact .package pin on a Core-* repo (Atari800), or a .binaryTarget that downloads a
# release's XCFramework zip (ep128emu).
DIRECT = re.compile(r'\.package\(\s*url:\s*"https://github\.com/Provenance-Emu/(?P<repo>[A-Za-z0-9._-]+?)(?:\.git)?"'
                    r'\s*,\s*exact:\s*"(?P<version>\d+\.\d+\.\d+)"')
BINARY = re.compile(r'url:\s*"https://github\.com/Provenance-Emu/(?P<repo>[A-Za-z0-9._-]+)/releases/download/'
                    r'(?P<tag>[^/"]+)/[^"]+\.xcframework\.zip"')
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
    vendored: bool = False  # engine source lives in Provenance itself, not in a submodule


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


RENAMED = {old.lower(): new for old, new in CONFIG.get("renamed", {}).items()}


def repo_name(url: str) -> str:
    name = url.rstrip("/").removesuffix(".git").rsplit("/", 1)[-1]
    return RENAMED.get(name.lower(), name)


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
            manifest = re.sub(r"(?<!:)//[^\n]*", "", re.sub(r"/\*.*?\*/", "", manifest, flags=re.S))
        except subprocess.CalledProcessError:
            manifest = ""
        # A core's engine repo: a Core-*/*-Core submodule inside the core, else an alias.
        alias = next((repo_name(u) for p, u in urls.items()
                      if p.startswith(f"{path}/") and is_core_repo(repo_name(u))
                      and f"github.com/{ORG}/".lower() in u.lower()), None) \
            or CONFIG["aliases"].get(name)
        if release := RELEASE.search(manifest):
            sub = f"{path}/{release['submodule']}"
            sha = gitlink(provenance, ref, sub)
            # Vendored engines (ProSystem, Gambatte) keep the source in a plain directory;
            # their revision is the Core-* repo commit, so there's no submodule to compare.
            vendored = not sha and bool(git(provenance, "ls-tree", "-d", ref, "--", sub).strip())
            cores.append(Core(name, "prebuilt", release["package"],
                              pinned=".".join(release[k] for k in ("major", "minor", "patch")),
                              revision=release["revision"], submodule_sha=sha, vendored=vendored))
        elif (direct := DIRECT.search(manifest)) and is_core_repo(direct["repo"]):
            # No submodule revision to compare: the pin is the engine release itself.
            cores.append(Core(name, "prebuilt", direct["repo"], pinned=direct["version"], vendored=True))
        elif (binary := BINARY.search(manifest)) and is_core_repo(binary["repo"]):
            cores.append(Core(name, "prebuilt", binary["repo"], pinned=binary["tag"], vendored=True))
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
    # No <...> destination: Jekyll's kramdown (GitHub Pages) shows those as raw text.
    safe = url.replace(" ", "%20").replace("(", "%28").replace(")", "%29").replace("<", "%3C").replace(">", "%3E")
    return f"[{esc(label)}]({safe})"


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


@dataclass
class Todo:
    kind: str           # a key of KINDS
    subject: str        # core dir or repo name
    text: str
    url: str | None = None


# Needs-attention groups, most urgent first: (heading, tone).
KINDS = {
    "broken": ("Pinned prebuilt can't be used", "bad"),
    "ci": ("Latest CI run failed or needs action", "bad"),
    "unverified": ("Pinned repo couldn't be read", "warn"),
    "stale": ("Pin behind the latest release", "warn"),
    "wire": ("Release published but app compiles from source", "info"),
    "unreleased": ("Commits not in a release", "warn"),
    "norelease": ("No release yet", "muted"),
    "rename": ("Not named Core-<Name> yet", "muted"),
}
FAILED = ("failure", "timed_out", "startup_failure", "action_required")


def core_status(core: Core, repo: Repo | None) -> tuple[str, str, list[Todo]]:
    """(tone, label) for how the app gets this core, and anything that needs a person."""
    def todo(kind, text, url=None):
        return [Todo(kind, core.dir, text, url)]
    latest = repo.latest["tag_name"] if repo and repo.latest else None
    rel_url = f"{repo.url}/releases" if repo else None
    if core.mode == "prebuilt":
        if not repo:
            return "warn", f"prebuilt {core.pinned} · unverified", todo(
                "unverified", f"pins {core.repo} {core.pinned}, but that repo couldn't be read")
        release = repo.release(core.pinned)
        if not release:
            return "bad", f"prebuilt {core.pinned} missing → source", todo(
                "broken", f"pins {core.repo} {core.pinned}, which has no release; builds fall back to source", rel_url)
        if not has_binary(release):
            return "bad", f"prebuilt {core.pinned} · no binary", todo(
                "broken", f"{core.repo} {core.pinned} has no XCFramework zip attached", release["html_url"])
        if core.vendored:
            pass  # nothing to compare: the pin is the vendored engine's release
        elif not core.submodule_sha:
            return "bad", f"prebuilt {core.pinned} · submodule not found", todo(
                "broken", f"the engine submodule the manifest names isn't a submodule on develop")
        elif core.submodule_sha != core.revision:
            return "bad", f"prebuilt {core.pinned} · submodule moved → source", todo(
                "broken", f"engine submodule is at {core.submodule_sha[:7]}, {core.pinned} was built from "
                          f"{core.revision[:7]}; builds fall back to source. Release and repin.")
        if latest and semver(latest) and semver(core.pinned) and semver(latest) > semver(core.pinned):
            return "warn", f"prebuilt {core.pinned} (latest {latest})", todo(
                "stale", f"pins {core.pinned}; {repo.name} has {latest}", repo.latest["html_url"])
        return "good", f"prebuilt {core.pinned}", []
    if core.mode == "submodule":
        return "muted", f"submodule @ {core.submodule_sha[:7]}", []
    if core.mode == "archive":
        return "muted", core.note, []
    if latest and has_binary(repo.latest):
        return "info", f"source · {latest} available", todo(
            "wire", f"{repo.name} {latest} is out; wire the prebuilt", repo.latest["html_url"])
    return "muted", "source", []


def repo_todos(repo: Repo) -> list[Todo]:
    out = []
    if repo.unreleased and repo.latest:
        out.append(Todo("unreleased", repo.name,
                        f"{repo.unreleased} commit(s) on {repo.branch} since {repo.latest['tag_name']}",
                        compare_url(repo)))
    elif repo.latest is None and not repo.archived:
        out.append(Todo("norelease", repo.name, "no release yet", f"{repo.url}/releases"))
    if repo.ci and repo.ci["conclusion"] in FAILED:
        state = "failed" if repo.ci["conclusion"] == "failure" else repo.ci["conclusion"].replace("_", " ")
        out.append(Todo("ci", repo.name, f"{repo.ci['name']} {state} on {repo.branch}", repo.ci["html_url"]))
    if not repo.renamed and not repo.archived:
        out.append(Todo("rename", repo.name, "rename the repo in its settings", f"{repo.url}/settings"))
    return out


def compare_url(repo: Repo) -> str:
    return (f"{repo.url}/compare/{urllib.parse.quote(repo.latest['tag_name'], safe='')}..."
            f"{urllib.parse.quote(repo.branch, safe='')}")


@dataclass
class Model:
    ref_sha: str
    cores: list[tuple[Core, Repo | None, str, str]]   # core, repo, tone, label
    repos: list[Repo]
    used: set[str]
    todos: list[Todo]


def build(cores: list[Core], repos: dict[str, Repo], ref_sha: str) -> Model:
    rows, todos = [], []
    for core in sorted(cores, key=lambda c: c.dir.lower()):
        repo = repos.get(core.repo or "")
        tone, label, items = core_status(core, repo)
        rows.append((core, repo, tone, label))
        todos += items
    ordered = sorted(repos.values(), key=lambda r: (not r.renamed, r.name.lower()))
    for repo in ordered:
        todos += repo_todos(repo)
    rank = list(KINDS)
    todos.sort(key=lambda t: (rank.index(t.kind), t.subject.lower()))
    return Model(ref_sha, rows, ordered, {c.repo for c in cores if c.repo}, todos)


PAGES_URL = "https://provenance-emu.com/.github/docs/cores.html"
ICON = {"good": "🟢", "warn": "🟠", "bad": "🔴", "info": "🔵", "muted": "⚪"}


def ci_state(run: dict | None) -> tuple[str, str]:
    if not run:
        return "muted", "—"
    state = run["conclusion"] or run["status"]
    tone = "good" if state == "success" else "bad" if state in FAILED else "muted" \
        if state in ("cancelled", "skipped") else "warn"
    return tone, state.replace("_", " ")


def render_md(m: Model) -> str:
    out = [
        "# Core status",
        "",
        "<!-- Generated by scripts/core/core-dashboard.py (workflow core-dashboard.yml). Do not edit. -->",
        "",
        f"How [Provenance `develop`](https://github.com/{ORG}/Provenance/tree/{m.ref_sha}) "
        f"(`{m.ref_sha[:7]}`) gets each core, and the state of every engine repo. "
        f"Styled version: [provenance-emu.com/.github/docs/cores.html]({PAGES_URL}).",
        "",
        *(["> ⚠️ The org's repo list couldn't be read; only `known_repos` from `cores.json` are shown.", ""]
          if PARTIAL else []),
        "## Needs attention",
        "",
    ]
    if not m.todos:
        out += ["Nothing.", ""]
    for kind, (heading, tone) in KINDS.items():
        items = [t for t in m.todos if t.kind == kind]
        if not items:
            continue
        out += [f"### {ICON[tone]} {esc(heading)} ({len(items)})", "", "| | |", "|---|---|"]
        out += [f"| **{esc(t.subject)}** | {md_link(t.text, t.url) if t.url else esc(t.text)} |" for t in items]
        out.append("")
    out += ["## Provenance cores", "", "| Core | App uses | Engine repo | Latest release |", "|---|---|---|---|"]
    for core, repo, tone, label in m.cores:
        out.append(f"| {esc(core.dir)} | {ICON[tone]} {esc(label)} | {link(repo, core.repo)} | {release_cell(repo)} |")
    out += ["", "## Engine repos", "",
            "| Repo | In app | Latest release | Releases | Unreleased | Last commit | Latest CI run |",
            "|---|---|---|---|---|---|---|"]
    for repo in m.repos:
        unreleased = "—" if repo.unreleased is None else str(repo.unreleased)
        if repo.unreleased and repo.latest:
            unreleased = md_link(unreleased, compare_url(repo))
        tone, state = ci_state(repo.ci)
        ci = f"{ICON[tone]} {md_link(repo.ci['name'] + ': ' + state, repo.ci['html_url'])}" if repo.ci else "—"
        name = md_link(repo.name, repo.url) + (" (archived)" if repo.archived else "")
        out.append(f"| {name} | {'✓' if repo.name in m.used else ''} | {release_cell(repo)} | "
                   f"{len(repo.releases)} | {unreleased} | {repo.last_commit or '—'} | {ci} |")
    out.append("")
    return "\n".join(out)


def h(text) -> str:
    return html.escape(str(text), quote=True)


def a(label, url, cls="") -> str:
    if not url:
        return h(label)
    return f'<a href="{h(url)}"{f" class={chr(34)}{cls}{chr(34)}" if cls else ""}>{h(label)}</a>'


def pill(tone: str, label: str, url: str | None = None) -> str:
    inner = a(label, url) if url else h(label)
    return f'<span class="pill {tone}">{inner}</span>'


CSS = """
:root{--bg:#fff;--fg:#1f2328;--muted:#656d76;--line:#d0d7de;--head:#f6f8fa;--row:#fafbfc;
--good:#1a7f37;--good-bg:#dafbe1;--warn:#9a6700;--warn-bg:#fff8c5;--bad:#cf222e;--bad-bg:#ffebe9;
--info:#0969da;--info-bg:#ddf4ff;--mute-bg:#eaeef2;--link:#0969da}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--muted:#8d96a0;--line:#30363d;
--head:#161b22;--row:#11161d;--good:#3fb950;--good-bg:#12261e;--warn:#d29922;--warn-bg:#272115;
--bad:#f85149;--bad-bg:#2d1517;--info:#58a6ff;--info-bg:#121d2f;--mute-bg:#21262d;--link:#58a6ff}}
*{box-sizing:border-box}.scroll{overflow-x:auto}body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
main{max-width:1200px;overflow-wrap:anywhere;margin:0 auto;padding:24px 20px 60px}a{color:var(--link);text-decoration:none}
a:hover{text-decoration:underline}h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:32px 0 10px}
.sub{color:var(--muted);margin:0 0 18px}code{font:12px ui-monospace,SFMono-Regular,Menlo,monospace;
background:var(--mute-bg);padding:1px 5px;border-radius:5px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:16px 0}
.card{border:1px solid var(--line);border-radius:10px;padding:10px 14px;background:var(--head)}
.card b{display:block;font-size:24px}.card span{color:var(--muted);font-size:12px}
.card.bad b{color:var(--bad)}.card.warn b{color:var(--warn)}.card.info b{color:var(--info)}.card.good b{color:var(--good)}
.groups{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(380px,100%),1fr));gap:12px}
.group{border:1px solid var(--line);border-radius:10px;overflow:hidden}
.group h3{margin:0;padding:8px 12px;font-size:13px;border-bottom:1px solid var(--line);display:flex;
justify-content:space-between}.group.bad h3{background:var(--bad-bg);color:var(--bad)}
.group.warn h3{background:var(--warn-bg);color:var(--warn)}.group.info h3{background:var(--info-bg);color:var(--info)}
.group.muted h3{background:var(--mute-bg);color:var(--muted)}
.group ul{list-style:none;margin:0;padding:4px 0;max-height:280px;overflow:auto}
.group li{padding:4px 12px;display:grid;grid-template-columns:minmax(0,165px) minmax(0,1fr);gap:10px;font-size:13px}.group li b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
table{width:100%;border-collapse:collapse;border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line);vertical-align:middle}
th{background:var(--head);font-size:12px;color:var(--muted);font-weight:600;position:sticky;top:0;cursor:pointer}
.sort{all:unset;cursor:pointer}.sort:focus-visible{outline:2px solid var(--link);border-radius:4px}
tbody tr:nth-child(even){background:var(--row)}td.num{text-align:right;font-variant-numeric:tabular-nums}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;font-weight:500;white-space:nowrap}
.pill a{color:inherit}.pill.good{background:var(--good-bg);color:var(--good)}.pill.warn{background:var(--warn-bg);color:var(--warn)}
.pill.bad{background:var(--bad-bg);color:var(--bad)}.pill.info{background:var(--info-bg);color:var(--info)}
.pill.muted{background:var(--mute-bg);color:var(--muted)}.date{color:var(--muted);font-size:12px}
.tag{font-size:11px;color:var(--muted);margin-left:6px}input{width:100%;max-width:320px;padding:6px 10px;
border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);margin:0 0 10px}
"""

JS = """
document.querySelectorAll('input[data-filter]').forEach(i=>i.addEventListener('input',()=>{
const q=i.value.toLowerCase();document.querySelectorAll('#'+i.dataset.filter+' tbody tr').forEach(r=>{
r.style.display=r.textContent.toLowerCase().includes(q)?'':'none'})}));
const NUM=/^-?\\d+(\\.\\d+)?$/;
document.querySelectorAll('th').forEach(th=>{th.scope='col';const btn=document.createElement('button');
btn.className='sort';btn.textContent=th.textContent;th.textContent='';th.appendChild(btn);
btn.addEventListener('click',()=>{
const t=th.closest('table'),b=t.tBodies[0],i=[...th.parentNode.children].indexOf(th),d=th.dataset.d=th.dataset.d==='1'?'-1':'1';
t.querySelectorAll('th').forEach(o=>o.removeAttribute('aria-sort'));th.setAttribute('aria-sort',d==='1'?'ascending':'descending');
[...b.rows].sort((x,y)=>{const a=x.cells[i].dataset.v??x.cells[i].textContent.trim(),c=y.cells[i].dataset.v??y.cells[i].textContent.trim();
return (NUM.test(a)&&NUM.test(c)?Number(a)-Number(c):a.localeCompare(c,undefined,{numeric:true}))*d}).forEach(r=>b.appendChild(r))})});
"""


def render_html(m: Model) -> str:
    count = {k: sum(t.kind == k for t in m.todos) for k in KINDS}
    prebuilt = sum(tone in ("good", "warn") and label.startswith("prebuilt") and "unverified" not in label
                   for _, _, tone, label in m.cores)
    cards = [("good", prebuilt, f"of {len(m.cores)} cores use a prebuilt"),
             ("info", count["wire"], "releases not wired"),
             ("bad", count["broken"] + count["ci"], "broken pins / CI failing or blocked"),
             ("warn", count["unreleased"] + count["stale"], "unreleased work / stale pins"),
             ("muted", count["rename"], "repos to rename")]
    groups = []
    for kind, (heading, tone) in KINDS.items():
        items = [t for t in m.todos if t.kind == kind]
        if items:
            lis = "".join(f"<li><b>{h(t.subject)}</b><span>{a(t.text, t.url)}</span></li>" for t in items)
            groups.append(f'<div class="group {tone}"><h3><span>{h(heading)}</span><span>{len(items)}</span></h3>'
                          f"<ul>{lis}</ul></div>")
    core_rows = []
    for core, repo, tone, label in m.cores:
        rel = repo.latest if repo else None
        core_rows.append(
            "<tr>"
            f"<td><b>{h(core.dir)}</b></td>"
            f"<td>{pill(tone, label)}</td>"
            f"<td>{a(repo.name, repo.url) if repo else h(core.repo or '—')}</td>"
            f"<td>{a(rel['tag_name'], rel['html_url']) if rel else '—'} "
            f"<span class=date>{h((rel['published_at'] or '')[:10]) if rel else ''}</span></td>"
            "</tr>")
    repo_rows = []
    for repo in m.repos:
        rel = repo.latest
        un = repo.unreleased
        un_cell = "—" if un is None else (pill("warn", str(un), compare_url(repo)) if un and rel else "0")
        tone, state = ci_state(repo.ci)
        ci = pill(tone, f"{repo.ci['name']}: {state}", repo.ci["html_url"]) if repo.ci else "—"
        tags = ("" if repo.renamed or repo.archived else '<span class="tag">rename</span>') + \
               ('<span class="tag">archived</span>' if repo.archived else "")
        repo_rows.append(
            "<tr>"
            f"<td>{a(repo.name, repo.url)}{tags}</td>"
            f"<td>{'✓' if repo.name in m.used else ''}</td>"
            f"<td>{pill('good', rel['tag_name'], rel['html_url']) if rel else pill('muted', 'none')} "
            f"<span class=date>{h((rel['published_at'] or '')[:10]) if rel else ''}</span></td>"
            f'<td class="num">{len(repo.releases)}</td>'
            f'<td class="num" data-v="{un if un is not None else -1}">{un_cell}</td>'
            f'<td class="date">{h(repo.last_commit or "—")}</td>'
            f"<td>{ci}</td></tr>")
    partial = ('<p class="pill warn" style="white-space:normal">The org\'s repo list couldn\'t be read; only known_repos are shown.</p>'
               if PARTIAL else "")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Provenance core status</title><style>{CSS}</style></head><body><main>
<h1>Provenance core status</h1>
<p class="sub">How <a href="https://github.com/{ORG}/Provenance/tree/{h(m.ref_sha)}">Provenance <code>develop</code>
@ <code>{h(m.ref_sha[:7])}</code></a> gets each core, and the state of every engine repo.
Generated by <code>scripts/core/core-dashboard.py</code> every 3 hours.
<a href="https://github.com/{ORG}/.github/blob/main/docs/cores.md">Markdown version</a>.</p>
{partial}
<div class="cards">{"".join(f'<div class="card {t}"><b>{n}</b><span>{h(lbl)}</span></div>' for t, n, lbl in cards)}</div>
<h2>Needs attention</h2>
<div class="groups">{"".join(groups) or "<p>Nothing.</p>"}</div>
<h2>Provenance cores</h2>
<input data-filter="cores" placeholder="Filter cores…">
<div class="scroll"><table id="cores"><thead><tr><th>Core</th><th>App uses</th><th>Engine repo</th><th>Latest release</th></tr></thead>
<tbody>{"".join(core_rows)}</tbody></table></div>
<h2>Engine repos</h2>
<input data-filter="repos" placeholder="Filter repos…">
<div class="scroll"><table id="repos"><thead><tr><th>Repo</th><th>In app</th><th>Latest release</th><th>Releases</th>
<th>Unreleased</th><th>Last commit</th><th>Latest CI run</th></tr></thead>
<tbody>{"".join(repo_rows)}</tbody></table></div>
</main><script>{JS}</script></body></html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--provenance", type=Path, required=True, help="Provenance checkout")
    parser.add_argument("--ref", default="HEAD", help="commit to read (default HEAD)")
    parser.add_argument("--output", type=Path, default=ROOT / "docs" / "cores.md",
                        help="Markdown page; the HTML page is written next to it as .html")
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
    model = build(cores, repos, ref_sha)
    text = render_md(model)
    args.output.write_text(text)
    args.output.with_suffix(".html").write_text(render_html(model))
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as handle:
            handle.write(text)
    print(f"wrote {args.output}: {len(cores)} cores, {len(repos)} repos")
    return 0


if __name__ == "__main__":
    sys.exit(main())
