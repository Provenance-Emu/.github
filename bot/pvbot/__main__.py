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
    args = parser.parse_args(argv)

    if args.command == "plugins":
        for name, plugin in plugins.load().items():
            print(f"{name:14} {'manual ' if plugin.manual else ''}{(plugin.__doc__ or '').strip().splitlines()[0]}")
        return 0

    config = load_config(args.config)
    names = args.repo or config["bot"]["repositories"]
    for name in names:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            parser.error(f"not a repository name: {name!r}")
    if args.number is not None and len(names) != 1:
        parser.error("--number needs exactly one --repo")
    only = [name.strip() for name in args.only.split(",") if name.strip()] if args.only else None
    engine = Engine(config, GitHub(config["bot"]["owner"]), dry_run=not args.live, only=only)
    report = engine.run(names, args.number)
    for title, entries in (("done", report.done), ("planned", report.planned), ("error", report.errors)):
        for entry in entries:
            print(f"{title}: {entry}")
    for note in report.notifications:
        print(f"notify[{note.level}]: {note.text}")
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
