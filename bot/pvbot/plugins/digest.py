"""A daily list of what needs a person."""
from ..model import Notify
from . import Plugin, register


@register
class Digest(Plugin):
    """Lists pull requests that wait on a person: failing, conflicting or unapproved."""
    name = "digest"
    manual = True
    DEFAULTS = {"max_lines": 25}

    def organization(self, repos, ctx):
        lines = []
        for repo in repos:
            for pr in repo.pull_requests:
                if pr.draft:
                    continue
                if pr.checks in ("FAILURE", "ERROR"):
                    state = "checks fail"
                elif pr.mergeable == "CONFLICTING":
                    state = "conflicts"
                elif pr.checks == "SUCCESS" and pr.review_decision == "REVIEW_REQUIRED":
                    state = "green, needs approval"
                elif pr.checks == "SUCCESS" and pr.open_threads():
                    state = f"green, {len(pr.open_threads())} open review threads"
                else:
                    continue
                lines.append(f"- [{repo.name}#{pr.number}]({pr.url}) {state}: {pr.title}")
        if not lines:
            return
        limit = ctx.options["max_lines"]
        more = [f"- and {len(lines) - limit} more"] if len(lines) > limit else []
        yield Notify("", "\n".join([f"**{len(lines)} pull requests need a person**", *lines[:limit], *more]), "attention")
