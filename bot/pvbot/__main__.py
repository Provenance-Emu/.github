"""Provenance Bot.

    GH_TOKEN=$(gh auth token) python3 -m pvbot run --dry-run --repo SkinKit
    python3 -m pvbot run --repo Provenance --number 3987 --only automerge
    python3 -m pvbot plugins

`run` without --repo covers every repository in config.toml. It changes nothing
unless --live is given.
"""
import argparse
import re
import sys

from . import plugins
from .engine import Engine, load_config
from .github import GitHub


def check_fix(config, args):
    """The fix workflow's own gate: the scheduler's rules, asked again on current state."""
    if args.repo not in config["bot"]["repositories"]:
        print(f"{args.repo} is not one of the bot's repositories")
        return 3
    engine = Engine(config, GitHub(config["bot"]["owner"], config["bot"].get("allow_private", False)), only=["agent_fix"])
    repo = engine.gh.repository(args.repo)
    plugin = engine.plugins[0]
    pr = next((pr for pr in repo.pull_requests if pr.number == args.number), None) if repo else None
    if pr is None or pr.head_sha != args.sha:
        print("the pull request closed or moved since the fix was requested")
        return 3
    if not plugin.reasons(pr, engine.context(plugin, repo)):
        print("the pull request is no longer eligible for an automatic fix")
        return 3
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pvbot", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="look at repositories and act")
    run.add_argument("--repo", action="append", help="repository name; repeat for several")
    run.add_argument("--number", type=int, help="only this issue or pull request (needs one --repo)")
    run.add_argument("--only", help="comma-separated plugin names; the only way to run manual plugins")
    run.add_argument("--config")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="carry out the actions")
    mode.add_argument("--dry-run", action="store_true", help="list the actions (default)")
    commands.add_parser("plugins", help="list plugins")
    check = commands.add_parser("check-fix", help="exit 0 if the agent may still fix this pull request")
    check.add_argument("--repo", required=True)
    check.add_argument("--number", type=int, required=True)
    check.add_argument("--sha", required=True)
    check.add_argument("--config")
    args = parser.parse_args(argv)

    if args.command == "plugins":
        for name, plugin in plugins.load().items():
            print(f"{name:14} {'manual ' if plugin.manual else ''}{(plugin.__doc__ or '').strip().splitlines()[0]}")
        return 0

    config = load_config(args.config)
    if args.command == "check-fix":
        return check_fix(config, args)
    names = args.repo or config["bot"]["repositories"]
    for name in names:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            parser.error(f"not a repository name: {name!r}")
    if args.number is not None and len(names) != 1:
        parser.error("--number needs exactly one --repo")
    only = [name.strip() for name in args.only.split(",") if name.strip()] if args.only else None
    engine = Engine(config, GitHub(config["bot"]["owner"], config["bot"].get("allow_private", False)), dry_run=not args.live, only=only)
    report = engine.run(names, args.number)
    for title, entries in (("done", report.done), ("planned", report.planned), ("skipped", report.skipped),
                           ("error", report.errors)):
        for entry in entries:
            print(f"{title}: {entry}")
    for note in report.notifications:
        print(f"notify[{note.level}]: {note.text}")
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
