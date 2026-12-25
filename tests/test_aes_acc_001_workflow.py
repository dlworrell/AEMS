"""AES-ACC-001 reusable workflow: run its check step and prove what each mode exits with."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/aes-acc-001-distributed.yml"
STEP = "      - name: Check the files, then the pages in Chrome\n"


def step_script() -> str:
    """The step's own shell text, so this test follows any change to it."""
    step = WORKFLOW.read_text(encoding="utf-8").split(STEP)[1].split("\n      - name: ")[0]
    return textwrap.dedent(step.split("        run: |\n")[1])


@unittest.skipUnless(shutil.which("bash"), "bash is not installed")
class WorkflowStepTests(unittest.TestCase):
    def run_step(self, site: str, mode: str) -> tuple[int, dict]:
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            for name in ("governed", "aems"):
                (work / name).symlink_to(ROOT, target_is_directory=True)
            (work / "bin").mkdir()
            (work / "bin/python3").symlink_to(sys.executable)
            env = {**os.environ, "PATH": f"{work / 'bin'}{os.pathsep}{os.environ['PATH']}", "RUNNER_TEMP": folder,
                   "GITHUB_STEP_SUMMARY": str(work / "summary.md"), "REPO": "demo", "BROWSER": "false", "MODE": mode,
                   "SITE": f"tests/fixtures/aes_acc_001/{site}"}
            done = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", step_script()], cwd=work, env=env, capture_output=True, text=True)
            self.assertIn("AES-ACC-001", (work / "summary.md").read_text(encoding="utf-8"), done.stderr)
            return done.returncode, json.loads((work / "aes-acc-001/files.json").read_text(encoding="utf-8"))

    def test_only_enforce_fails_on_a_violation(self) -> None:
        cases = {("violation", "report-only"): (0, "violation"), ("violation", "enforce"): (1, "violation"),
                 ("sound", "enforce"): (0, "pass"), ("missing", "enforce"): (2, "indeterminate"),
                 ("missing", "report-only"): (0, "indeterminate")}
        for (site, mode), expected in cases.items():
            with self.subTest(site=site, mode=mode):
                code, report = self.run_step(site, mode)
                self.assertEqual((code, report["outcome"]), expected)


if __name__ == "__main__":
    unittest.main()
