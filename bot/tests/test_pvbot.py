from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pvbot import model  # noqa: E402
from pvbot.engine import Engine, load_config  # noqa: E402
from pvbot.github import GitHubError, parse_repository  # noqa: E402

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
BOT = "provenance-emu-bot[bot]"


def pull(**changes):
    values = dict(repo="SkinKit", number=7, title="build(deps): PVSystems 1.0.4", body="", url="https://example.test/7",
                  author=BOT, labels=frozenset(), created_at=NOW - timedelta(hours=2),
                  updated_at=NOW - timedelta(hours=1), head_ref="deps/shared-packages", head_sha="a" * 40, base_ref="main", mergeable="MERGEABLE",
                  merge_state="CLEAN", checks="SUCCESS", head_committed_at=NOW - timedelta(hours=1))
    values.update(changes)
    return model.PullRequest(**values)


def issue(**changes):
    values = dict(repo="Provenance", number=3, title="Crash on tvOS when opening Dolphin", body="", url="",
                  author="someone", labels=frozenset(), created_at=NOW - timedelta(hours=1), updated_at=NOW)
    values.update(changes)
    return model.Issue(**values)


class FakeGitHub:
    def __init__(self, *repositories, runs=(), fail_on=None):
        self.repositories = {repo.name: repo for repo in repositories}
        self.runs, self.fail_on, self.calls = list(runs), fail_on, []

    def active(self, names, since):
        return names

    def repository(self, name, since=None):
        return self.repositories[name]

    def failed_runs(self, repo, head_sha, branch):
        return self.runs

    def rest(self, method, path, body=None):
        if self.fail_on and self.fail_on in path:
            raise GitHubError("refused")
        self.calls.append((method, path, body))


def run(*items, only=None, dry_run=False, runs=(), fail_on=None, repo="SkinKit"):
    repository = model.Repository(repo, "main", tuple(i for i in items if i.kind == "pull_request"),
                                  tuple(i for i in items if i.kind == "issue"))
    gh = FakeGitHub(repository, runs=runs, fail_on=fail_on)
    engine = Engine(load_config(), gh, dry_run=dry_run, only=only, now=NOW)
    return engine.run([repo]), gh


class AutoMergeTests(unittest.TestCase):
    def merges(self, pr):
        report, gh = run(pr, only=["automerge"])
        self.assertEqual(report.errors, [])
        return [call for call in gh.calls if call[1].endswith("/merge")]

    def test_merges_a_green_bot_pull_request_at_the_reviewed_commit(self):
        self.assertEqual(self.merges(pull()), [("PUT", "SkinKit/pulls/7/merge", {"sha": "a" * 40, "merge_method": "squash"})])

    def test_leaves_everything_that_is_not_plainly_ready(self):
        thread = model.ReviewThread("qodo-free-for-open-source-projects[bot]", "NONE", False, False)
        for name, pr in {
            "a person's pull request": pull(author="contributor"),
            "bot author on a feature branch": pull(head_ref="feature/x"),
            "fork": pull(from_fork=True),
            "draft": pull(draft=True),
            "failing checks": pull(checks="FAILURE"),
            "no checks at all": pull(checks=""),
            "needs approval": pull(merge_state="BLOCKED"),
            "behind": pull(merge_state="BEHIND"),
            "changes requested": pull(review_decision="CHANGES_REQUESTED"),
            "open review thread": pull(threads=(thread,)),
            "hold label": pull(labels=frozenset({"Do NOT MERGE"})),
            "agent pushed fixes": pull(labels=frozenset({"agent-fixed"})),
            "commit too new for reviewers": pull(head_committed_at=NOW - timedelta(minutes=3)),
            "old commit that only just became the head": pull(updated_at=NOW - timedelta(minutes=3)),
            "more labels than one page holds": pull(complete=False),
        }.items():
            with self.subTest(name):
                self.assertEqual(self.merges(pr), [])

    def test_the_opt_in_label_makes_a_persons_pull_request_managed(self):
        self.assertEqual(len(self.merges(pull(author="JoeMatt", head_ref="feature/x", labels=frozenset({"automerge"})))), 1)

    def test_a_hold_added_while_the_sweep_was_planning_stops_the_merge(self):
        class Moving(FakeGitHub):
            reads = 0

            def repository(self, name, since=None):
                self.reads += 1
                pr = pull() if self.reads == 1 else pull(labels=frozenset({"hold"}))
                return model.Repository(name, "main", (pr,))
        gh = Moving()
        report = Engine(load_config(), gh, dry_run=False, only=["automerge"], now=NOW).run(["SkinKit"])
        self.assertEqual((gh.calls, report.errors, len(report.skipped)), ([], [], 1))

    def test_the_bots_own_login_is_managed_whatever_the_app_is_called(self):
        config = load_config()
        config["bot"]["login"] = "renamed-bot[bot]"
        gh = FakeGitHub(model.Repository("SkinKit", "main", (pull(author="renamed-bot[bot]", head_ref="bot/sync"),)))
        Engine(config, gh, dry_run=False, only=["automerge"], now=NOW).run(["SkinKit"])
        self.assertEqual(len(gh.calls), 1)

    def test_dry_run_changes_nothing_and_does_not_claim_a_merge(self):
        report, gh = run(pull(), only=["automerge"], dry_run=True)
        self.assertEqual(gh.calls, [])
        self.assertEqual(len(report.planned), 1)
        self.assertEqual(report.notifications, [])


class AgentFixTests(unittest.TestCase):
    def test_dispatches_once_per_commit_then_marks_the_pull_request(self):
        report, gh = run(pull(checks="FAILURE"), only=["agent_fix"])
        self.assertEqual(report.errors, [])
        method, path, body = gh.calls[0]
        self.assertEqual(path, ".github/actions/workflows/bot-agent-fix.yml/dispatches")
        self.assertEqual(body["inputs"], {"repository": "SkinKit", "pr": "7", "expected_sha": "a" * 40, "reasons": "ci"})
        marked = gh.calls[1][2]["body"]
        again = pull(checks="FAILURE", comments=(model.Comment(BOT, marked),))
        self.assertEqual(run(again, only=["agent_fix"])[1].calls, [])

    def test_a_failed_dispatch_leaves_no_marker_so_the_next_run_retries(self):
        report, gh = run(pull(checks="FAILURE"), only=["agent_fix"], fail_on="dispatches")
        self.assertEqual(gh.calls, [])
        self.assertEqual(len(report.errors), 1)

    def test_gives_up_after_the_attempt_limit_and_says_so_once(self):
        marks = tuple(model.Comment(BOT, model.marker("agent-fix", sha=sha * 40)) for sha in "bc")
        report, gh = run(pull(checks="FAILURE", comments=marks), only=["agent_fix"])
        self.assertEqual([call[1] for call in gh.calls], ["SkinKit/issues/7/comments"])
        self.assertEqual([note.level for note in report.notifications], ["attention"])
        told = marks + (model.Comment(BOT, gh.calls[0][2]["body"]),)
        self.assertEqual(run(pull(checks="FAILURE", comments=told), only=["agent_fix"])[1].calls, [])

    def test_only_trusted_reviewers_start_a_fix(self):
        stranger = model.ReviewThread("stranger", "NONE", False, False)
        self.assertEqual(run(pull(threads=(stranger,)), only=["agent_fix"])[1].calls, [])
        outside = model.ReviewThread("contractor", "COLLABORATOR", False, False)
        self.assertEqual(run(pull(threads=(outside,)), only=["agent_fix"])[1].calls, [])
        member = model.ReviewThread("JoeMatt", "MEMBER", False, False)
        self.assertEqual(len(run(pull(threads=(member,)), only=["agent_fix"])[1].calls), 2)

    def test_markers_from_other_accounts_do_not_count(self):
        forged = model.Comment("stranger", model.marker("agent-fix", sha="a" * 40))
        self.assertEqual(len(run(pull(checks="FAILURE", comments=(forged,)), only=["agent_fix"])[1].calls), 2)

    def test_waits_while_checks_run_or_a_rerun_was_just_asked_for(self):
        self.assertEqual(run(pull(checks="PENDING"), only=["agent_fix"])[1].calls, [])
        runner_lost = [{"id": 5, "run_attempt": 1, "conclusion": "failure",
                        "jobs": [{"conclusion": "failure", "runner_id": 0, "steps": []}]}]
        calls = run(pull(checks="FAILURE"), only=["ci_retry", "agent_fix"], runs=runner_lost)[1].calls
        self.assertEqual(calls, [("POST", "SkinKit/actions/runs/5/rerun-failed-jobs", None)])


class CIRetryTests(unittest.TestCase):
    def reruns(self, **run_changes):
        failed = {"id": 5, "run_attempt": 1, "conclusion": "failure",
                  "jobs": [{"conclusion": "failure", "runner_id": 0, "steps": []}]}
        failed.update(run_changes)
        return run(pull(checks="FAILURE"), only=["ci_retry"], runs=[failed])[1].calls

    def test_reruns_a_job_that_never_got_a_runner_once(self):
        self.assertEqual(len(self.reruns()), 1)
        self.assertEqual(self.reruns(run_attempt=2), [])

    def test_leaves_real_failures_and_cancelled_runs(self):
        ran = [{"conclusion": "failure", "runner_id": 9, "steps": [{"conclusion": "success"}, {"conclusion": "failure"}]}]
        self.assertEqual(self.reruns(jobs=ran), [])
        self.assertEqual(self.reruns(conclusion="cancelled", jobs=[{"conclusion": "cancelled", "runner_id": 0, "steps": []}]), [])
        self.assertEqual(self.reruns(conclusion="cancelled"), [])   # a job failed without a runner, then the run was cancelled


class OtherPluginTests(unittest.TestCase):
    def test_update_branch_only_when_being_behind_is_the_last_blocker(self):
        self.assertEqual(run(pull(merge_state="BEHIND"), only=["update_branch"])[1].calls,
                         [("PUT", "SkinKit/pulls/7/update-branch", {"expected_head_sha": "a" * 40})])
        self.assertEqual(run(pull(merge_state="BEHIND", checks="FAILURE"), only=["update_branch"])[1].calls, [])
        waiting = pull(merge_state="BEHIND", labels=frozenset({"agent-fixed"}))
        self.assertEqual(run(waiting, only=["update_branch"])[1].calls, [])

    def test_discord_splits_a_long_digest_between_lines_and_drops_nothing(self):
        from pvbot.sinks.discord import MAX_MESSAGE, chunks
        lines = [f"- [SkinKit#{n}](https://example.test/{n}) checks fail: {'x' * 80}" for n in range(60)]
        parts = list(chunks(model.Notify("", "\n".join(lines), "attention")))
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part) <= MAX_MESSAGE for part in parts))
        self.assertEqual("\n".join(parts).splitlines(), lines)

    def test_labels_a_new_issue_by_rule_and_leaves_labelled_or_old_ones(self):
        calls = run(issue(), only=["labels"], repo="Provenance")[1].calls
        self.assertEqual(calls, [("POST", "Provenance/issues/3/labels", {"labels": ["crash", "tvOS", "core: Dolphin"]})])
        self.assertEqual(run(issue(labels=frozenset({"bug"})), only=["labels"], repo="Provenance")[1].calls, [])
        self.assertEqual(run(issue(created_at=NOW - timedelta(days=9)), only=["labels"], repo="Provenance")[1].calls, [])

    def test_digest_is_manual_and_lists_what_waits_on_a_person(self):
        waiting = pull(author="contributor", checks="FAILURE")
        self.assertEqual(run(waiting)[0].notifications, [])
        notes = run(waiting, only=["digest"])[0].notifications
        self.assertIn("SkinKit#7", notes[0].text)

    def test_a_plugin_that_raises_is_reported_and_the_others_still_run(self):
        class BrokenGitHub(FakeGitHub):
            def failed_runs(self, repo, head_sha, branch):
                raise RuntimeError("boom")
        pr = pull(checks="FAILURE")
        gh = BrokenGitHub(model.Repository("SkinKit", "main", (pr,)))
        report = Engine(load_config(), gh, dry_run=False, only=["ci_retry", "agent_fix"], now=NOW).run(["SkinKit"])
        self.assertEqual(len(report.errors), 1)
        self.assertEqual(len(gh.calls), 2)

    def test_unknown_plugin_names_are_refused(self):
        with self.assertRaises(ValueError):
            Engine(load_config(), FakeGitHub(), only=["nope"])


class ParseTests(unittest.TestCase):
    def test_bot_logins_get_the_suffix_rest_uses(self):
        data = {"name": "SkinKit", "defaultBranchRef": {"name": "main"}, "issues": {"nodes": []}, "pullRequests": {"nodes": [{
            "number": 1, "title": "t", "body": None, "url": "u", "isDraft": False, "isCrossRepository": False,
            "createdAt": "2026-12-08T10:00:00Z", "updatedAt": "2026-12-08T10:00:00Z", "additions": 1, "deletions": 0,
            "author": {"login": "provenance-emu-bot", "__typename": "Bot"}, "headRefName": "deps/x", "headRefOid": "f" * 40,
            "baseRefName": "main", "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "reviewDecision": None,
            "labels": {"totalCount": 1, "nodes": []}, "reviewThreads": {"totalCount": 0, "nodes": []}, "comments": {"nodes": []},
            "commits": {"nodes": [{"commit": {"committedDate": "2026-12-08T10:00:00Z", "statusCheckRollup": None}}]}}]}}
        pr = parse_repository(data).pull_requests[0]
        self.assertEqual((pr.author, pr.checks, pr.review_decision, pr.complete), (BOT, "", "", False))


if __name__ == "__main__":
    unittest.main()
