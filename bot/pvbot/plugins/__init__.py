"""Plugin registry.

A plugin is a class with a `name`, decorated with `@register`. It looks at state and
returns actions; it never changes anything itself. Implement any of:

    pull_request(pr, ctx)      once per open pull request
    issue(issue, ctx)          once per open issue
    repository(repo, ctx)      once per repository
    organization(repos, ctx)   once per run, after every repository

Each returns an iterable of `pvbot.model` actions. Plugins must be idempotent: the
same state is shown again on the next run, so check labels, markers and commit SHAs
before asking for something twice.

`ctx.options` holds the plugin's `[plugins.<name>]` table, with any
`[overrides.<repo>.<name>]` values on top. `DEFAULTS` on the class fills the rest.
"""
import importlib
import importlib.util
from pathlib import Path
import pkgutil

REGISTRY = {}


class Plugin:
    name = ""
    DEFAULTS = {}
    manual = False   # True: runs only when named with --only (a daily digest, say)

    def pull_request(self, pr, ctx):
        return ()

    def issue(self, issue, ctx):
        return ()

    def repository(self, repo, ctx):
        return ()

    def organization(self, repos, ctx):
        return ()


def register(cls):
    if not cls.name:
        raise ValueError(f"{cls.__name__} has no name")
    if cls.name in REGISTRY:
        raise ValueError(f"two plugins are named {cls.name}")
    REGISTRY[cls.name] = cls
    return cls


def load(extra_paths=()):
    """Import the built-in plugins, then every .py file in `extra_paths`."""
    for module in pkgutil.iter_modules(__path__):
        importlib.import_module(f"{__name__}.{module.name}")
    for directory in extra_paths:
        for path in sorted(Path(directory).glob("*.py")):
            spec = importlib.util.spec_from_file_location(f"pvbot_external_{path.stem}", path)
            spec.loader.exec_module(importlib.util.module_from_spec(spec))
    return REGISTRY
