"""What plugins see (repository state) and what they may ask for (actions)."""
from dataclasses import dataclass, field
from datetime import datetime

MARKER_PREFIX = "<!-- pvbot:"


def marker(name, **values):
    """A hidden comment line the bot uses to recognize its own earlier work."""
    pairs = "".join(f" {key}={value}" for key, value in sorted(values.items()))
    return f"{MARKER_PREFIX}{name}{pairs} -->"


@dataclass(frozen=True)
class Comment:
    author: str
    body: str


@dataclass(frozen=True)
class ReviewThread:
    author: str
    association: str
    resolved: bool
    outdated: bool


@dataclass(frozen=True)
class Issue:
    repo: str
    number: int
    title: str
    body: str
    url: str
    author: str
    labels: frozenset
    created_at: datetime
    updated_at: datetime
    comments: tuple = ()
    complete: bool = True   # False when labels or review threads did not fit in one page

    kind = "issue"

    def markers(self, name, bot_login):
        """Marker lines named `name` in the bot's own comments, oldest first."""
        start = f"{MARKER_PREFIX}{name}"
        return [line for comment in self.comments if comment.author == bot_login
                for line in comment.body.splitlines() if line.startswith(start)]


@dataclass(frozen=True)
class PullRequest(Issue):
    head_ref: str = ""
    head_sha: str = ""
    base_ref: str = ""
    draft: bool = False
    from_fork: bool = False
    mergeable: str = "UNKNOWN"          # MERGEABLE, CONFLICTING, UNKNOWN
    merge_state: str = "UNKNOWN"        # CLEAN, BEHIND, BLOCKED, DIRTY, UNSTABLE, ...
    review_decision: str = ""           # APPROVED, CHANGES_REQUESTED, REVIEW_REQUIRED, ""
    checks: str = ""                    # SUCCESS, FAILURE, ERROR, PENDING, EXPECTED, ""
    head_committed_at: datetime = None
    additions: int = 0
    deletions: int = 0
    threads: tuple = ()

    kind = "pull_request"

    def open_threads(self):
        return [thread for thread in self.threads if not thread.resolved and not thread.outdated]


@dataclass(frozen=True)
class Repository:
    name: str
    default_branch: str
    pull_requests: tuple = ()
    issues: tuple = ()


# Actions. A plugin returns these; only the engine's executor changes anything.

@dataclass(frozen=True)
class Action:
    repo: str

    def describe(self):
        raise NotImplementedError


@dataclass(frozen=True)
class AddLabels(Action):
    number: int
    labels: tuple

    def describe(self):
        return f"{self.repo}#{self.number}: add labels {', '.join(self.labels)}"


@dataclass(frozen=True)
class RemoveLabels(Action):
    number: int
    labels: tuple

    def describe(self):
        return f"{self.repo}#{self.number}: remove labels {', '.join(self.labels)}"


@dataclass(frozen=True)
class PostComment(Action):
    number: int
    body: str

    def describe(self):
        return f"{self.repo}#{self.number}: comment ({self.body.splitlines()[0][:60]})"


@dataclass(frozen=True)
class UpdateBranch(Action):
    number: int
    head_sha: str

    def describe(self):
        return f"{self.repo}#{self.number}: update branch from base"


@dataclass(frozen=True)
class Merge(Action):
    number: int
    head_sha: str
    method: str = "squash"

    def describe(self):
        return f"{self.repo}#{self.number}: merge ({self.method}) at {self.head_sha[:9]}"


@dataclass(frozen=True)
class RerunFailedJobs(Action):
    run_id: int
    number: int

    def describe(self):
        return f"{self.repo}#{self.number}: re-run failed jobs of run {self.run_id}"


@dataclass(frozen=True)
class DispatchWorkflow(Action):
    """Start a workflow_dispatch workflow; `repo` is the repository that holds it."""
    workflow: str
    ref: str
    inputs: tuple = ()      # ((name, value), ...)
    about: str = ""

    def describe(self):
        return f"{self.repo}: start {self.workflow} ({self.about})"


@dataclass(frozen=True)
class Notify(Action):
    """A message for people, delivered by every enabled sink. `repo` may be empty."""
    text: str
    level: str = "info"     # info or attention
    url: str = ""

    def describe(self):
        return f"notify[{self.level}]: {self.text.splitlines()[0][:80]}"


@dataclass
class Report:
    done: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    planned: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    notifications: list = field(default_factory=list)
