"""GitHub access through the `gh` CLI, which reads the token from GH_TOKEN."""
from datetime import datetime
import json
import subprocess

from .model import Comment, Issue, PullRequest, Repository, ReviewThread

STATE_QUERY = """
query($owner:String!,$repo:String!) {
 repository(owner:$owner,name:$repo) {
  name isArchived defaultBranchRef { name }
  pullRequests(first:50,states:OPEN,orderBy:{field:UPDATED_AT,direction:DESC}) { nodes {
   number title body url isDraft isCrossRepository createdAt updatedAt additions deletions
   author { login __typename } headRefName headRefOid baseRefName
   mergeable mergeStateStatus reviewDecision
   labels(first:40) { nodes { name } }
   reviewThreads(first:60) { nodes { isResolved isOutdated
    comments(first:1) { nodes { authorAssociation author { login __typename } } } } }
   comments(last:40) { nodes { body author { login __typename } } }
   commits(last:1) { nodes { commit { committedDate statusCheckRollup { state } } } }
  } }
  issues(first:50,states:OPEN,orderBy:{field:UPDATED_AT,direction:DESC}) { nodes {
   number title body url createdAt updatedAt author { login __typename }
   labels(first:40) { nodes { name } }
   comments(last:20) { nodes { body author { login __typename } } }
  } }
 }
}
"""


class GitHubError(RuntimeError):
    pass


def _login(author):
    """REST-style login: GraphQL drops the `[bot]` suffix of an app's user."""
    if not author:
        return "ghost"
    return author["login"] + ("[bot]" if author.get("__typename") == "Bot" else "")


def _time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _comments(node):
    return tuple(Comment(_login(c["author"]), c["body"]) for c in node["comments"]["nodes"])


def _labels(node):
    return frozenset(label["name"] for label in node["labels"]["nodes"])


def parse_repository(data):
    """Turn the STATE_QUERY result for one repository into a Repository."""
    name = data["name"]

    def common(node):
        return dict(repo=name, number=node["number"], title=node["title"], body=node["body"] or "",
                    url=node["url"], author=_login(node["author"]), labels=_labels(node),
                    created_at=_time(node["createdAt"]), updated_at=_time(node["updatedAt"]),
                    comments=_comments(node))

    pulls = []
    for node in data["pullRequests"]["nodes"]:
        commit = node["commits"]["nodes"][0]["commit"] if node["commits"]["nodes"] else {}
        threads = []
        for thread in node["reviewThreads"]["nodes"]:
            first = (thread["comments"]["nodes"] or [{}])[0]
            threads.append(ReviewThread(_login(first.get("author")), first.get("authorAssociation", "NONE"),
                                        thread["isResolved"], thread["isOutdated"]))
        pulls.append(PullRequest(
            **common(node), head_ref=node["headRefName"], head_sha=node["headRefOid"],
            base_ref=node["baseRefName"], draft=node["isDraft"], from_fork=node["isCrossRepository"],
            mergeable=node["mergeable"], merge_state=node["mergeStateStatus"],
            review_decision=node["reviewDecision"] or "",
            checks=(commit.get("statusCheckRollup") or {}).get("state", ""),
            head_committed_at=_time(commit.get("committedDate")),
            additions=node["additions"], deletions=node["deletions"], threads=tuple(threads)))
    issues = [Issue(**common(node)) for node in data["issues"]["nodes"]]
    return Repository(name, (data["defaultBranchRef"] or {}).get("name", "main"), tuple(pulls), tuple(issues))


class GitHub:
    def __init__(self, owner):
        self.owner = owner

    def _gh(self, *args, stdin=None):
        result = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True, timeout=120)
        if result.returncode:
            raise GitHubError(result.stderr.strip() or f"gh {args[0]} failed")
        return result.stdout

    def rest(self, method, path, body=None):
        """Call `repos/<owner>/<path>`; returns parsed JSON, or None for an empty reply."""
        args = ["api", "-X", method, f"repos/{self.owner}/{path}"]
        stdin = None
        if body is not None:
            args += ["--input", "-"]
            stdin = json.dumps(body)
        output = self._gh(*args, stdin=stdin)
        return json.loads(output) if output.strip() else None

    def repository(self, name):
        """Open pull requests and issues of one repository, or None if it is archived."""
        output = self._gh("api", "graphql", "-f", "query=" + STATE_QUERY,
                          "-f", "owner=" + self.owner, "-f", "repo=" + name)
        data = json.loads(output)["data"]["repository"]
        if data is None:
            raise GitHubError(f"{self.owner}/{name} not found or not visible to this token")
        return None if data["isArchived"] else parse_repository(data)

    def failed_runs(self, repo, head_sha):
        """Completed, unsuccessful workflow runs of a commit, each with its jobs."""
        runs = self.rest("GET", f"{repo}/actions/runs?head_sha={head_sha}&status=completed&per_page=50")
        failed = [run for run in runs["workflow_runs"]
                  if run["conclusion"] in ("failure", "cancelled", "timed_out", "startup_failure")]
        for run in failed:
            run["jobs"] = self.rest("GET", f"{repo}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
        return failed
