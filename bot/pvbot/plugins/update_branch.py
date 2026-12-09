"""Brings a managed pull request up to date with its base branch."""
from ..model import UpdateBranch
from . import Plugin, register


@register
class UpdateBranchPlugin(Plugin):
    """Merges the base branch into a managed pull request that is only behind.

    It waits until checks pass and reviews are settled, so being behind is the last
    thing in the way and CI is not re-run on every push to the base branch.
    """
    name = "update_branch"
    DEFAULTS = {"skip_labels": ["agent-fixed"]}

    def pull_request(self, pr, ctx):
        if not ctx.managed(pr) or ctx.held(pr) or pr.labels & set(ctx.options["skip_labels"]):
            return   # a pull request that waits for a person gains nothing from another CI run
        if pr.review_decision == "CHANGES_REQUESTED":
            return
        if pr.merge_state == "BEHIND" and pr.checks == "SUCCESS" and not pr.open_threads():
            yield UpdateBranch(pr.repo, pr.number, pr.head_sha)
