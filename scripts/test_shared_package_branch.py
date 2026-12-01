"""Run with python3 scripts/test_shared_package_branch.py."""
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest

same_update = runpy.run_path(str(Path(__file__).with_name("bump-shared-packages.py")))["same_update"]


class UpdateBranchTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(temp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.original = self.commit({"Package.swift": "A1\n" + "\n" * 8 + "B1\n"}, "initial")
        self.new = "A2\n" + "\n" * 8 + "B1\n"

    def git(self, *args):
        return subprocess.check_output(["git", *args], text=True).strip()

    def commit(self, files, subject="build(deps): A 2"):
        for path, content in files.items():
            Path(path).write_text(content)
        self.git("add", ".")
        self.git("commit", "-qm", subject)
        return self.git("rev-parse", "HEAD")

    def compare(self, previous_files, base_files, desired_files, subject="build(deps): A 2"):
        old = self.commit(previous_files)
        self.git("checkout", "-q", "--detach", self.original)
        base = self.commit(base_files, "base advances")
        new = self.commit(desired_files, subject)
        return same_update(base, old, self.original, new)

    def test_unrelated_base_change_preserves_ci(self):
        self.assertTrue(self.compare({"Package.swift": self.new}, {"other": "v2"}, {"Package.swift": self.new}))

    def test_independent_edit_in_same_manifest_preserves_ci(self):
        original = Path("Package.swift").read_text()
        self.assertTrue(self.compare({"Package.swift": self.new}, {"Package.swift": original.replace("B1", "B2")},
                                     {"Package.swift": self.new.replace("B1", "B2")}))

    def test_changed_target_set_in_same_manifest(self):
        self.assertFalse(self.compare({"Package.swift": self.new}, {"other": "v2"},
                                      {"Package.swift": self.new.replace("B1", "B2")}, "build(deps): A 2, B 2"))

    def test_stale_branch_only_pin(self):
        self.assertFalse(self.compare({"Package.swift": self.new, "Package.resolved": "stale"},
                                      {"other": "v2"}, {"Package.swift": self.new}))

    def test_changed_revision_for_same_target(self):
        self.assertFalse(self.compare({"Package.swift": self.new}, {"other": "v2"}, {"Package.swift": "different"}))

    def test_conflict_with_new_base(self):
        self.assertFalse(self.compare({"Package.swift": self.new}, {"Package.swift": "A3\n"},
                                      {"Package.swift": "A4\n"}))


if __name__ == "__main__":
    unittest.main()
