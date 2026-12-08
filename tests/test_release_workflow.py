"""The release workflow's tag guard (.github/workflows/release.yml, "Refuse an existing tag").

The step branches on ``git ls-remote --exit-code``: 0 means the tag exists and refuses, 2 means
it does not and proceeds, anything else (network, auth, a bad remote) means the answer is unknown
and refuses. These tests run the step's own script, as GitHub runs ``shell: bash``
(``-eo pipefail``), with a stub ``git`` on PATH that exits with a chosen status, so a regression
back to reading a failed lookup as "tag absent" fails here (AEMS #235).
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import aes_sec_003_workflow_lint as lint  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STEP = "Refuse an existing tag"
STUB_GIT = """#!/bin/sh
# Records its arguments, then exits with the status the test chose.
printf '%s\\n' "$*" >> "$STUB_LOG"
exit "$STUB_STATUS"
"""


def tag_guard_script() -> str:
    document = lint.load_workflow((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
    for step in document["jobs"]["verify"]["steps"]:
        if step.get("name") == STEP:
            return step["run"]
    raise AssertionError(f"release.yml has no verify step named {STEP!r}")


class TagGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = tag_guard_script()

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.work = Path(self._dir.name)
        bin_dir = self.work / "bin"
        bin_dir.mkdir()
        git = bin_dir / "git"
        git.write_text(STUB_GIT, encoding="utf-8")
        git.chmod(0o755)
        self.bin = bin_dir
        (self.work / "step.sh").write_text(self.script, encoding="utf-8")

    def run_step(self, status: int, version: str = "1.2.3") -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(self.work), "VERSION": version,
            "STUB_STATUS": str(status), "STUB_LOG": str(self.work / "git-calls"),
        }
        return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", str(self.work / "step.sh")],
                              cwd=self.work, env=env, capture_output=True, text=True, timeout=60)

    def test_the_step_asks_ls_remote_for_exactly_this_tag(self):
        self.run_step(2)
        calls = (self.work / "git-calls").read_text(encoding="utf-8").splitlines()
        self.assertEqual(calls, ["ls-remote --exit-code --tags origin refs/tags/v1.2.3"])

    def test_absent_tag_proceeds(self):
        result = self.run_step(2)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Tag v1.2.3 does not exist yet.", result.stdout)
        self.assertNotIn("::error::", result.stdout)

    def test_existing_tag_refuses(self):
        result = self.run_step(0)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error::Tag v1.2.3 already exists; release tags are immutable.", result.stdout)

    def test_a_failed_lookup_refuses_instead_of_reading_as_absent(self):
        for status in (1, 128, 255):
            with self.subTest(status=status):
                result = self.run_step(status)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(f"::error::git ls-remote failed (exit {status}); cannot tell whether v1.2.3 exists",
                              result.stdout)
                self.assertNotIn("does not exist yet", result.stdout)


if __name__ == "__main__":
    unittest.main()
