"""Re-runs jobs that failed before they could start."""
from ..model import RerunFailedJobs
from . import Plugin, register

FAILED = ("failure", "timed_out")


def never_started(job):
    """A failed job that got no runner, or ran no step to success."""
    return not job.get("runner_id") and not any(step.get("conclusion") == "success" for step in job.get("steps") or [])


@register
class CIRetry(Plugin):
    """Re-runs failed jobs once when the failure was the runner, not the code.

    That is a workflow that failed to start, or one whose failed jobs never got a
    runner. Runs that were cancelled are left alone unless `retry_cancelled` is set:
    a person or a newer push usually cancelled them on purpose.
    """
    name = "ci_retry"
    DEFAULTS = {"max_attempts": 2, "retry_cancelled": False}

    def pull_request(self, pr, ctx):
        if pr.from_fork or pr.checks not in ("FAILURE", "ERROR") or ctx.held(pr):
            return
        conclusions = FAILED + (("cancelled",) if ctx.options["retry_cancelled"] else ())
        for run in ctx.gh.failed_runs(pr.repo, pr.head_sha, pr.head_ref):
            if run["run_attempt"] >= ctx.options["max_attempts"]:
                continue
            if run["conclusion"] == "cancelled" and not ctx.options["retry_cancelled"]:
                continue
            bad = [job for job in run["jobs"] if job["conclusion"] in conclusions]
            if run["conclusion"] == "startup_failure" or (bad and all(never_started(job) for job in bad)):
                yield RerunFailedJobs(pr.repo, run["id"], pr.number)
