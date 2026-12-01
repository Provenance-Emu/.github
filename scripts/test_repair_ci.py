import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("repair_ci", Path(__file__).with_name("repair-ci.py"))
repair = importlib.util.module_from_spec(spec)
spec.loader.exec_module(repair)
anthropic_spec = importlib.util.spec_from_file_location("repair_anthropic",
                                                        Path(__file__).with_name("repair-anthropic.py"))
anthropic = importlib.util.module_from_spec(anthropic_spec)
anthropic_spec.loader.exec_module(anthropic)

SHA = "a" * 40
COMMIT = {"OID": SHA, "statusCheckRollup": {"contexts": {"nodes": [
    {"name": "Unit tests", "conclusion": "FAILURE",
     "detailsUrl": "https://github.com/Provenance-Emu/SkinKit/actions/runs/10/job/20"},
]}}}


class RepairTests(unittest.TestCase):
    def test_scheduled_order_rotates_repositories_and_reserves_a_review_slot(self):
        def candidate(repo, number, signal):
            return {"repository": repo, "number": number, "signals": [signal]}

        checks = [candidate("A", 10, "Failed check: Build"), candidate("A", 11, "Failed check: Lint"),
                  candidate("B", 12, "Failed check: Tests")]
        review = candidate("C", 14, "Open review thread")
        self.assertEqual(repair.scheduled_order(checks + [review], hour=0), [checks[0], review, checks[2], checks[1]])
        self.assertEqual(repair.scheduled_order(checks + [review], hour=1), [checks[2], review, checks[0], checks[1]])

    def test_scheduled_inference_skips_recent_heads_and_active_checks(self):
        recent = {"committedDate": repair.datetime.now(repair.timezone.utc).isoformat()}
        self.assertFalse(repair.settled_for_inference(recent))
        old = {**COMMIT, "committedDate": "2000-01-01T00:00:00Z"}
        self.assertTrue(repair.settled_for_inference(old))
        waiting = {**old, "statusCheckRollup": {"contexts": {"nodes": [{"status": "IN_PROGRESS"}]}}}
        self.assertFalse(repair.settled_for_inference(waiting))

    def test_anthropic_source_tool_can_read_only_indexed_bounded_blobs(self):
        files = {"source.swift": SHA}
        with patch.object(anthropic, "git", side_effect=[b"20", b"line one\nline two\n"]) as git:
            self.assertEqual(anthropic.source_excerpt(Path("."), files, "source.swift", 2), "2: line two")
            with self.assertRaises(ValueError):
                anthropic.source_excerpt(Path("."), files, "../outside", 1)
            self.assertEqual(git.call_count, 2)

    def test_anthropic_reports_nontext_files_to_the_model(self):
        with patch.object(anthropic, "git", side_effect=[b"1", b"\xff"]):
            with self.assertRaisesRegex(ValueError, "not UTF-8"):
                anthropic.source_excerpt(Path("."), {"data.bin": SHA}, "data.bin", 1)

    def test_anthropic_retries_temporary_api_errors(self):
        with patch.object(anthropic, "request_message", side_effect=[
            anthropic.RetryableAPIError("temporary"), [{"type": "text", "text": "ok"}],
        ]) as request, patch.object(anthropic.time, "sleep") as sleep:
            self.assertEqual(anthropic.messages("key", []), [{"type": "text", "text": "ok"}])
            self.assertEqual(request.call_count, 2)
            sleep.assert_called_once_with(2)

    def test_anthropic_accepts_only_exact_tracked_replacements(self):
        with TemporaryDirectory() as directory:
            checkout = Path(directory)
            source = checkout / "source.swift"
            source.write_bytes(b"let count = 10\n")
            edits = [{"path": "source.swift", "before": "count = 10", "after": "count = 20"}]
            with self.assertRaises(ValueError):
                anthropic.apply_candidate(checkout, {}, edits)
            with patch.object(anthropic, "git", side_effect=[b"15", b"let count = 10\n"]):
                anthropic.apply_candidate(checkout, {"source.swift": SHA}, edits)
            self.assertEqual(source.read_bytes(), b"let count = 20\n")

    def test_anthropic_preserves_crlf_for_multiline_replacements(self):
        with TemporaryDirectory() as directory:
            checkout = Path(directory)
            source = checkout / "source.swift"
            original = b"first\r\nsecond\r\n"
            source.write_bytes(original)
            edits = [{"path": "source.swift", "before": "first\nsecond", "after": "other\nsecond"}]
            with patch.object(anthropic, "git", side_effect=[b"15", original]):
                anthropic.apply_candidate(checkout, {"source.swift": SHA}, edits)
            self.assertEqual(source.read_bytes(), b"other\r\nsecond\r\n")

    def test_context_and_agent_artifacts_have_independent_deduplication(self):
        first, second, expired = "a" * 64, "b" * 64, "c" * 64
        artifacts = [
            {"name": f"repair-context-{first}-{second}", "expired": False},
            {"name": f"repair-context-{expired}", "expired": True},
            {"name": f"repair-{second}", "expired": False},
            {"name": "repair-context", "expired": False},
        ]
        with patch.object(repair, "gh_json", return_value=[{"artifacts": artifacts}]):
            self.assertEqual(repair.prior_artifacts("Provenance-Emu/SkinKit", scan_only=True), {first, second})
            self.assertEqual(repair.prior_artifacts("Provenance-Emu/SkinKit", scan_only=False), {second})

    def test_action_required_check_is_a_signal(self):
        commit = {"OID": SHA, "statusCheckRollup": {"contexts": {"nodes": [
            {"name": "Approval waiting", "conclusion": "ACTION_REQUIRED"},
        ]}}}
        self.assertIsNotNone(repair.make_candidate("Provenance-Emu/SkinKit", "main", commit))

    def test_rerun_with_same_failed_check_retains_fingerprint(self):
        first = repair.make_candidate("Provenance-Emu/SkinKit", "main", COMMIT)
        other = json.loads(json.dumps(COMMIT))
        other["statusCheckRollup"]["contexts"]["nodes"][0]["detailsUrl"] += "?different-run=1"
        rerun = repair.make_candidate("Provenance-Emu/SkinKit", "main", other)
        self.assertEqual(first["fingerprint"], rerun["fingerprint"])
        other["OID"] = "b" * 40
        self.assertNotEqual(first["fingerprint"],
                            repair.make_candidate("Provenance-Emu/SkinKit", "main", other)["fingerprint"])

    def test_dry_run_never_rechecks_or_prepares_agent(self):
        candidate = repair.make_candidate("Provenance-Emu/SkinKit", "main", COMMIT)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            args = argparse.Namespace(repository="SkinKit", caller="Provenance-Emu/SkinKit",
                                      pr=None, dry_run=True, scan_only=False, retry=False, scheduled_agent=False, output=root / "outputs", context=root / "context")
            with patch.object(repair, "candidates", return_value=[candidate]), \
                 patch.object(repair, "prior_artifacts", return_value=set()), \
                 patch.object(repair, "current") as current, patch.object(repair, "prompt_for") as prompt:
                repair.scan(args)
            current.assert_not_called()
            prompt.assert_not_called()
            self.assertEqual(args.output.read_text(), 'matrix={"include":[]}\ncount=0\ncontext_suffix=\n')
            self.assertEqual(list(args.context.iterdir()), [])

    def test_foreign_or_changed_pull_request_head_is_stale(self):
        candidate = {"repository": "Provenance-Emu/SkinKit", "kind": "pr", "number": 3,
                     "ref": "feature", "sha": SHA}
        response = {"state": "open", "head": {"repo": {"full_name": candidate["repository"]},
                                               "sha": SHA, "ref": "feature"}}
        with patch.object(repair, "gh_json", return_value=response):
            self.assertTrue(repair.current(candidate))
            response["head"]["sha"] = "b" * 40
            self.assertFalse(repair.current(candidate))
            response["head"]["sha"] = SHA
            response["head"]["repo"]["full_name"] = "Someone/SkinKit"
            self.assertFalse(repair.current(candidate))

    def test_review_connections_follow_subsequent_pages_at_same_head(self):
        fields = {name: {"pageInfo": {"endCursor": name, "hasNextPage": True}, "nodes": []}
                  for name in repair.REVIEW_FIELDS}
        pr = {"number": 3, "headRefOid": SHA, **fields}

        def next_page(*args):
            connection = args[-1].split("=")[1]
            return {"data": {"repository": {"pullRequest": {"headRefOid": SHA, connection: {
                "pageInfo": {"hasNextPage": False}, "nodes": [{"id": connection}],
            }}}}}

        with patch.object(repair, "gh_json", side_effect=next_page):
            self.assertTrue(repair.complete_review_context("SkinKit", pr))
        for name in repair.REVIEW_FIELDS:
            self.assertEqual(pr[name]["nodes"], [{"id": name}])

    def test_failed_verification_does_not_block_another_candidate(self):
        first = repair.make_candidate("Provenance-Emu/SkinKit", "main", COMMIT)
        second = repair.make_candidate("Provenance-Emu/SkinKit", "main", {**COMMIT, "OID": "b" * 40})
        with TemporaryDirectory() as directory:
            root = Path(directory)
            args = argparse.Namespace(repository="SkinKit", caller="Provenance-Emu/SkinKit",
                                      pr=None, dry_run=False, scan_only=False, retry=False, scheduled_agent=False, output=root / "outputs", context=root / "context")
            with patch.object(repair, "candidates", return_value=[first, second]), \
                 patch.object(repair, "prior_artifacts", return_value=set()), \
                 patch.object(repair, "current", side_effect=[subprocess.CalledProcessError(1, "gh"), True]), \
                 patch.object(repair, "prompt_for", return_value="evidence"):
                repair.scan(args)
            self.assertEqual([path.name for path in args.context.iterdir()], [second["fingerprint"]])

    def test_capture_writes_authenticated_patch_and_rejects_stale_heads(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            checkout = root / "checkout"
            checkout.mkdir()

            def git(*args):
                return subprocess.check_output(["git", "-C", str(checkout), *args], stderr=subprocess.DEVNULL)

            git("init", "-q")
            source = checkout / "example.txt"
            source.write_text("before\n")
            git("add", "example.txt")
            git("-c", "user.name=Test", "-c", "user.email=test@example.org", "-c",
                "commit.gpgsign=false", "commit", "-qm", "initial")
            candidate = repair.make_candidate("Provenance-Emu/SkinKit", "main",
                                              {**COMMIT, "OID": git("rev-parse", "HEAD").decode().strip()})
            metadata = root / "candidate.json"
            metadata.write_text(json.dumps(candidate))
            args = argparse.Namespace(metadata=metadata, checkout=checkout, result=root / "result",
                                      metadata_sha256=hashlib.sha256(metadata.read_bytes()).hexdigest(),
                                      agent_outcome="success")
            source.write_text("after\n")
            with patch.dict(repair.os.environ, GITHUB_RUN_ID="1", GITHUB_RUN_ATTEMPT="1"), \
                 patch.object(repair, "current", return_value=True) as current:
                repair.capture(args)
                result = json.loads((args.result / "metadata.json").read_text())
                patch_bytes = (args.result / "repair.patch").read_bytes()
                self.assertEqual(result["outcome"], "patch")
                self.assertEqual(result["sha"], candidate["sha"])
                self.assertEqual(result["patch_sha256"], hashlib.sha256(patch_bytes).hexdigest())
                self.assertIn(b"+after", patch_bytes)
                current.return_value = False
                repair.capture(args)
                self.assertEqual(json.loads((args.result / "metadata.json").read_text())["outcome"], "stale")
                self.assertEqual((args.result / "repair.patch").read_bytes(), b"")


if __name__ == "__main__":
    unittest.main()
