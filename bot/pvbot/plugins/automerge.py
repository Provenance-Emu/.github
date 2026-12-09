"""Merges managed pull requests once everything is green."""
from ..model import Merge, Notify
from . import Plugin, register


@register
class AutoMerge(Plugin):
    """Merges a managed pull request when checks pass and no review is open.

    Managed means opened by an automation account on an automation branch, or given
    the opt-in label (see `[bot.managed]`). Branch protection still applies: a pull
    request that needs an approval waits for one. One an agent pushed fixes to is
    left for a person unless `merge_agent_fixed` is set.
    """
    name = "automerge"
    DEFAULTS = {"method": "squash", "settle_minutes": 10, "require_checks": True,
                "merge_agent_fixed": False, "agent_fixed_label": "agent-fixed"}

    def pull_request(self, pr, ctx):
        options = ctx.options
        if not ctx.managed(pr) or ctx.held(pr):
            return
        if options["agent_fixed_label"] in pr.labels and not options["merge_agent_fixed"]:
            return
        if pr.checks != "SUCCESS" and (options["require_checks"] or pr.checks):
            return
        if pr.mergeable != "MERGEABLE" or pr.merge_state not in ("CLEAN", "HAS_HOOKS"):
            return
        if pr.review_decision == "CHANGES_REQUESTED" or pr.open_threads():
            return
        if ctx.minutes_since(pr.head_committed_at) < options["settle_minutes"]:
            return   # give review bots time to comment on the newest commit
        yield Merge(pr.repo, pr.number, pr.head_sha, options["method"])
        yield Notify(pr.repo, f"Merged {pr.repo}#{pr.number}: {pr.title}", "info", pr.url)
