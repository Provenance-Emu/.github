"""Runs plugins over repository state and carries out the actions they return."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatch
import os
from pathlib import Path
import tomllib
from urllib.parse import quote

from . import model, plugins, sinks
from .github import GitHubError

@dataclass
class Batch:
    """One plugin's actions for one subject, carried out in order."""
    plugin: object
    hook: str
    repo: str
    number: int
    actions: list


DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config.toml"
MAX_ACTIONS = 80   # one run never changes more than this; a larger plan is a bug or a flood


def load_config(path=None):
    with open(path or DEFAULT_CONFIG, "rb") as source:
        config = tomllib.load(source)
    bot = config.setdefault("bot", {})
    bot["login"] = os.environ.get("PVBOT_LOGIN") or bot.get("login", "")
    for key in ("owner", "login", "repositories"):
        if not bot.get(key):
            raise ValueError(f"config: [bot] {key} is missing")
    return config


@dataclass
class Context:
    gh: object
    config: dict
    options: dict
    now: datetime
    repo: object = None
    earlier: list = field(default_factory=list)   # actions earlier plugins returned for this item

    @property
    def bot_login(self):
        return self.config["bot"]["login"]

    @property
    def toolkit(self):
        return self.config["bot"].get("toolkit_repository", ".github")

    def held(self, item):
        """True when the item must be left alone: a hold label, or labels that could not be read in full."""
        return not item.complete or bool(item.labels & set(self.config["bot"].get("hold_labels", [])))

    def managed(self, pr):
        """True for a pull request the bot may update, fix and merge by itself.

        That is one from this repository, not a draft, and either opened by an
        automation account on an automation branch or given the opt-in label.
        """
        rules = self.config["bot"].get("managed", {})
        if pr.from_fork or pr.draft or not pr.complete:
            return False
        if rules.get("label") and rules["label"] in pr.labels:
            return True
        return (pr.author in [self.bot_login, *rules.get("authors", [])]
                and any(fnmatch(pr.head_ref, pattern) for pattern in rules.get("branches", [])))

    def settled(self, pr, minutes):
        """True once the pull request has been quiet long enough for reviewers to see its head.

        Counts from the later of the head commit's date and the last change to the pull
        request, because an old commit can become the head only now.
        """
        moments = [moment for moment in (pr.head_committed_at, pr.updated_at) if moment]
        return not moments or self.minutes_since(max(moments)) >= minutes

    def minutes_since(self, moment):
        return (self.now - moment).total_seconds() / 60 if moment else float("inf")


class Engine:
    def __init__(self, config, gh, dry_run=True, only=None, now=None):
        self.config, self.gh, self.dry_run = config, gh, dry_run
        self.now = now or datetime.now(timezone.utc)
        self.report = model.Report()
        registry = plugins.load(config["bot"].get("plugin_paths", []))
        unknown = [name for name in config.get("plugins", {}) if name not in registry]
        unknown += [name for name in only or [] if name not in registry]
        if unknown:
            raise ValueError(f"unknown plugins: {', '.join(unknown)}")
        # Plugins run in the order config.toml lists them.
        ordered = list(config.get("plugins", {})) + [n for n in registry if n not in config.get("plugins", {})]
        self.plugins = [registry[name]() for name in ordered
                        if (name in only if only else not registry[name].manual)]

    def options(self, plugin, repo=None):
        merged = dict(plugin.DEFAULTS)
        merged.update(self.config.get("plugins", {}).get(plugin.name, {}))
        merged.update(self.config.get("overrides", {}).get(repo or "", {}).get(plugin.name, {}))
        return merged

    def context(self, plugin, repo=None, earlier=None):
        return Context(self.gh, self.config, self.options(plugin, repo and repo.name), self.now, repo,
                       earlier if earlier is not None else [])

    def _collect(self, plugin, hook, subject, where, repo, earlier):
        """One plugin's actions for one subject. A failing plugin is reported, not fatal."""
        context = self.context(plugin, repo, earlier)
        if not context.options.get("enabled", True):
            return Batch(plugin, hook, "", None, [])
        try:
            actions = list(getattr(plugin, hook)(subject, context) or ())
        except Exception as error:   # a plugin bug must not stop the other plugins
            self.report.errors.append(f"{plugin.name} on {where}: {type(error).__name__}: {error}")
            return Batch(plugin, hook, "", None, [])
        earlier.extend(actions)
        return Batch(plugin, hook, repo.name if repo else "", getattr(subject, "number", None), actions)

    def plan(self, names, number=None):
        """Batches of actions: one list per plugin and subject, in execution order."""
        batches, repositories = [], []
        # Issues only matter while they are new; pull requests are always read.
        since = self.now - timedelta(hours=self.config["bot"].get("issue_window_hours", 96))
        if len(names) > 1:
            try:
                names = self.gh.active(names, since)
            except GitHubError as error:
                self.report.errors.append(f"activity check: {error}")
                return []
        for name in names:
            try:
                repo = self.gh.repository(name, since)
            except GitHubError as error:
                self.report.errors.append(f"{name}: {error}")
                if "rate limit" in str(error).lower():
                    self.report.errors.append("stopped reading repositories: GitHub is rate limiting the bot")
                    break   # asking again for every other repository only makes the wait longer
                continue
            if repo is None:
                continue
            repositories.append(repo)
            subjects = [(hook, item) for hook, items in (("pull_request", repo.pull_requests), ("issue", repo.issues))
                        for item in items if number is None or item.number == number]
            for hook, item in subjects:
                earlier = []
                for plugin in self.plugins:
                    batches.append(self._collect(plugin, hook, item, f"{name}#{item.number}", repo, earlier))
            if number is None:
                earlier = []
                for plugin in self.plugins:
                    batches.append(self._collect(plugin, "repository", repo, name, repo, earlier))
        if number is None:
            earlier = []
            for plugin in self.plugins:
                batches.append(self._collect(plugin, "organization", repositories, "organization", None, earlier))
        return [batch for batch in batches if batch.actions]

    def apply(self, action):
        gh, repo = self.gh, action.repo
        match action:
            case model.AddLabels():
                gh.rest("POST", f"{repo}/issues/{action.number}/labels", {"labels": list(action.labels)})
            case model.RemoveLabels():
                for label in action.labels:
                    gh.rest("DELETE", f"{repo}/issues/{action.number}/labels/{quote(label, safe='')}")
            case model.PostComment():
                gh.rest("POST", f"{repo}/issues/{action.number}/comments", {"body": action.body})
            case model.UpdateBranch():
                gh.rest("PUT", f"{repo}/pulls/{action.number}/update-branch", {"expected_head_sha": action.head_sha})
            case model.Merge():
                gh.rest("PUT", f"{repo}/pulls/{action.number}/merge",
                        {"sha": action.head_sha, "merge_method": action.method})
            case model.RerunFailedJobs():
                gh.rest("POST", f"{repo}/actions/runs/{action.run_id}/rerun-failed-jobs")
            case model.DispatchWorkflow():
                gh.rest("POST", f"{repo}/actions/workflows/{action.workflow}/dispatches",
                        {"ref": action.ref, "inputs": dict(action.inputs)})
            case _:
                raise TypeError(f"no executor for {type(action).__name__}")

    def still_wanted(self, batch):
        """Before a merge, read the pull request again and ask the plugin again.

        Planning a sweep takes a while; a hold label or a review may have arrived since.
        """
        merges = [action for action in batch.actions if isinstance(action, model.Merge)]
        if not merges:
            return True
        try:
            repo = self.gh.repository(batch.repo)
            fresh = next((pr for pr in repo.pull_requests if pr.number == batch.number), None) if repo else None
            again = list(getattr(batch.plugin, batch.hook)(fresh, self.context(batch.plugin, repo))) if fresh else []
        except Exception as error:   # unreadable state is a reason not to merge
            self.report.errors.append(f"recheck of {batch.repo}#{batch.number}: {type(error).__name__}: {error}")
            return False
        if all(merge in again for merge in merges):
            return True
        self.report.skipped.append(f"{batch.repo}#{batch.number}: changed since it was planned; not merged")
        return False

    def execute(self, batches):
        budget = MAX_ACTIONS
        for batch in batches:
            reports_on_actions = any(not isinstance(action, model.Notify) for action in batch.actions)
            if not self.dry_run and not self.still_wanted(batch):
                continue
            for action in batch.actions:
                if isinstance(action, model.Notify):
                    # In a dry run, "Merged ..." after a merge that did not happen would be false.
                    if not (self.dry_run and reports_on_actions):
                        self.report.notifications.append(action)
                    continue
                if self.dry_run:
                    self.report.planned.append(action.describe())
                    continue
                if budget == 0:
                    self.report.errors.append(f"stopped at {MAX_ACTIONS} actions; not done: {action.describe()}")
                    break
                budget -= 1
                try:
                    self.apply(action)
                except GitHubError as error:
                    # The rest of the batch depends on this step (a marker after a dispatch).
                    self.report.errors.append(f"{action.describe()}: {error}")
                    break
                self.report.done.append(action.describe())

    def run(self, names, number=None):
        self.execute(self.plan(names, number))
        notes = [] if self.dry_run else self.report.notifications
        for name, sink in sinks.load().items():
            try:
                sink().send(notes if name != "summary" else self.report.notifications, self.report,
                            self.config.get("sinks", {}).get(name, {}))
            except Exception as error:   # one broken sink must not hide the others
                self.report.errors.append(f"sink {name}: {type(error).__name__}: {error}")
        return self.report
