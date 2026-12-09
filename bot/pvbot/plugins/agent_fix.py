"""Starts an agent on a managed pull request with failing CI or open review findings."""
from ..model import AddLabels, DispatchWorkflow, Notify, PostComment, RerunFailedJobs, marker
from . import Plugin, register


@register
class AgentFix(Plugin):
    """Hands a managed pull request to the fix workflow when CI fails or a review is open.

    Runs at most once per commit and `max_attempts` times per pull request, then asks
    for a person. Review threads count only when a trusted reviewer started them, so
    a stranger's comment cannot steer the agent.
    """
    name = "agent_fix"
    DEFAULTS = {"workflow": "bot-agent-fix.yml", "ref": "main", "max_attempts": 2, "settle_minutes": 20,
                "label": "agent-fixed", "opt_in_label": "bot-fix",
                "trusted_reviewers": ["qodo-free-for-open-source-projects[bot]", "copilot-pull-request-reviewer[bot]",
                                      "chatgpt-codex-connector[bot]", "claude[bot]"],
                "trusted_associations": ["OWNER", "MEMBER", "COLLABORATOR"]}

    def pull_request(self, pr, ctx):
        options = ctx.options
        opted_in = options["opt_in_label"] in pr.labels and not pr.from_fork and not pr.draft
        if not (ctx.managed(pr) or opted_in) or ctx.held(pr):
            return
        if pr.checks in ("PENDING", "EXPECTED") or any(isinstance(a, RerunFailedJobs) for a in ctx.earlier):
            return   # wait for CI to finish, so one run sees every problem
        reasons = ["ci"] if pr.checks in ("FAILURE", "ERROR") else []
        if any(thread.author in options["trusted_reviewers"] or thread.association in options["trusted_associations"]
               for thread in pr.open_threads()):
            reasons.append("review")
        if not reasons or ctx.minutes_since(pr.head_committed_at) < options["settle_minutes"]:
            return
        attempts = pr.markers("agent-fix", ctx.bot_login)
        if any(f"sha={pr.head_sha} " in line for line in attempts):
            return
        if len(attempts) >= options["max_attempts"]:
            if not pr.markers("agent-gave-up", ctx.bot_login):
                yield PostComment(pr.repo, pr.number, marker("agent-gave-up") +
                                  f"\nStill failing after {len(attempts)} automatic fix attempts. This one needs a person.")
                yield Notify(pr.repo, f"{pr.repo}#{pr.number} still fails after {len(attempts)} agent fixes: {pr.title}",
                             "attention", pr.url)
            return
        about = " and ".join({"ci": "failing checks", "review": "open review findings"}[r] for r in reasons)
        yield DispatchWorkflow(ctx.toolkit, options["workflow"], options["ref"],
                               (("repository", pr.repo), ("pr", str(pr.number)), ("expected_sha", pr.head_sha),
                                ("reasons", ",".join(reasons))), f"{pr.repo}#{pr.number}")
        yield PostComment(pr.repo, pr.number, marker("agent-fix", sha=pr.head_sha) +
                          f"\nStarted an automatic fix for {about} (attempt {len(attempts) + 1} of {options['max_attempts']}).")
        if options["label"] not in pr.labels:
            yield AddLabels(pr.repo, pr.number, (options["label"],))
