from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
import unittest

from aems.project_zero import assess_project_zero


READY_MANIFEST = """\
manifest_version: 1.0.0
repository:
  id: READY
  name: ready
  full_name: example/ready
  owner: example
  role: test-repository
  ownership: project-owned
  lifecycle: active
  primary_branch: main
  issue_tracker: https://github.com/example/ready/issues
documentation:
  authority: local
  roots:
    - docs
standards:
  applicable:
    - AES-002
    - AES-003
project_zero:
  state: ENGINEERING_READY
  certification:
    status: approved
    evidence: docs/project-zero-certification.md
automation:
  enabled_modules:
    - inventory
    - manifest-validation
    - issue-graph
evidence:
  output_root: build/aems/project-zero
"""


class ProjectZeroTests(unittest.TestCase):
    def _git_repository(self, root: Path) -> None:
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(
            ["git", "-C", str(root), "config", "user.name", "AEMS Test"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(root), "config", "user.email", "aems@example.invalid"],
            check=True,
        )

    def test_uninitialized_repository_reports_manifest_action(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "README.md").write_text("# Uninitialized\n", encoding="utf-8")
            assessment = assess_project_zero(root)

            self.assertEqual(assessment.current_state, "UNINITIALIZED")
            self.assertFalse(assessment.engineering_ready)
            self.assertEqual(
                assessment.issue_graph.topological_order(),
                ["AEMS-P0-UNINITIALIZED-REPOSITORY-MANIFEST"],
            )

    def test_ready_repository_is_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._git_repository(root)
            (root / "docs").mkdir()
            (root / "docs" / "project-zero-certification.md").write_text(
                "# Approved\n", encoding="utf-8"
            )
            (root / "aes-manifest.yaml").write_text(
                READY_MANIFEST, encoding="utf-8"
            )
            (root / "README.md").write_text("# Ready\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(root), "commit", "-qm", "fixture"],
                check=True,
            )

            first = assess_project_zero(root)
            second = assess_project_zero(root)

            self.assertEqual(first.current_state, "ENGINEERING_READY")
            self.assertTrue(first.engineering_ready)
            self.assertEqual(first.findings, [])
            self.assertEqual(first.to_json(), second.to_json())
            self.assertEqual(first.inventory.digest, second.inventory.digest)
            self.assertEqual(first.issue_graph.topological_order(), [])

    def test_unknown_module_blocks_automation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "docs").mkdir()
            (root / "docs" / "project-zero-certification.md").write_text(
                "# Approved\n", encoding="utf-8"
            )
            (root / "aes-manifest.yaml").write_text(
                READY_MANIFEST.replace(
                    "    - issue-graph\n", "    - issue-graph\n    - atarix-only\n"
                ),
                encoding="utf-8",
            )
            assessment = assess_project_zero(root)

            self.assertEqual(assessment.current_state, "AUTOMATION")
            self.assertTrue(
                any("atarix-only" in finding.title for finding in assessment.findings)
            )

    def test_enabled_modules_are_reported_and_deferrals_are_validated(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "docs").mkdir()
            (root / "docs" / "project-zero-certification.md").write_text(
                "# Approved\n", encoding="utf-8"
            )
            manifest = READY_MANIFEST.replace(
                "    - manifest-validation\n    - issue-graph\n",
                "",
            ).replace(
                "  certification:\n",
                "  accepted_deferrals:\n"
                "    - id: DEF-001\n"
                "      requirement: AES-002:traceability\n"
                "      rationale: temporary\n"
                "      owner: example\n"
                "  certification:\n",
            )
            (root / "aes-manifest.yaml").write_text(
                manifest,
                encoding="utf-8",
            )
            assessment = assess_project_zero(root)

            self.assertEqual(assessment.modules_run, ["inventory"])
            self.assertEqual(assessment.current_state, "CERTIFICATION")
            self.assertTrue(
                any(
                    finding.requirement == "AES-002:accepted-deferrals"
                    for finding in assessment.findings
                )
            )

    def _assess(self, manifest: str):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "docs").mkdir()
            (root / "docs" / "project-zero-certification.md").write_text(
                "# Approved\n", encoding="utf-8"
            )
            (root / "aes-manifest.yaml").write_text(manifest, encoding="utf-8")
            return assess_project_zero(root)

    def _requirements(self, assessment) -> set[str]:
        return {finding.requirement for finding in assessment.findings}

    def test_unsupported_manifest_version_is_refused(self) -> None:
        for version in ("2.0.0", "10", "0.9.0", "latest", "1.x"):
            with self.subTest(version=version):
                assessment = self._assess(
                    READY_MANIFEST.replace(
                        "manifest_version: 1.0.0", f"manifest_version: {version}"
                    )
                )
                self.assertEqual(assessment.current_state, "UNINITIALIZED")
                self.assertIsNone(assessment.declared_state)
                self.assertEqual(
                    self._requirements(assessment), {"AES-003:manifest-version"}
                )

    def test_later_minor_versions_and_the_older_key_are_read(self) -> None:
        for line in ("manifest_version: 1.7.3", "manifest_version: 1", "schema_version: 1"):
            with self.subTest(line=line):
                assessment = self._assess(
                    READY_MANIFEST.replace("manifest_version: 1.0.0", line)
                )
                self.assertTrue(assessment.engineering_ready)

    def test_declared_state_may_not_be_later_than_the_evidence(self) -> None:
        assessment = self._assess(
            READY_MANIFEST.replace("  role: test-repository\n", "")
        )
        self.assertEqual(assessment.current_state, "METADATA")
        self.assertIn("AES-002:declared-state", self._requirements(assessment))
        self.assertFalse(assessment.state_results[-1].satisfied)

        unapproved = READY_MANIFEST.replace("status: approved", "status: candidate")
        assessment = self._assess(unapproved)
        self.assertEqual(assessment.current_state, "CERTIFICATION")
        self.assertIn("AES-002:declared-state", self._requirements(assessment))

        assessment = self._assess(
            unapproved.replace("state: ENGINEERING_READY", "state: CERTIFICATION")
        )
        self.assertEqual(
            self._requirements(assessment), {"AES-002:certification"}
        )

    def test_a_complete_deferral_clears_only_its_requirement(self) -> None:
        deferral = (
            "  accepted_deferrals:\n"
            "    - id: DEF-001\n"
            "      requirement: AES-003:repository-role\n"
            "      rationale: the purpose is undecided\n"
            "      owner: example\n"
            "      intended_resolution: decide it by March\n"
            "  certification:\n"
        )
        manifest = READY_MANIFEST.replace("  role: test-repository\n", "").replace(
            "  certification:\n", deferral
        )
        assessment = self._assess(manifest)
        self.assertTrue(assessment.engineering_ready)
        self.assertEqual(
            assessment.deferred,
            [
                {
                    "deferral": "DEF-001",
                    "finding": "AEMS-P0-METADATA-REPOSITORY-ROLE",
                    "requirement": "AES-003:repository-role",
                    "state": "METADATA",
                }
            ],
        )
        self.assertIn("DEF-001", assessment.to_markdown())
        self.assertEqual(assessment.to_dict()["deferred"], assessment.deferred)
        self.assertEqual(
            json.loads(assessment.to_json())["deferred"][0]["deferral"], "DEF-001"
        )

        # A second gap still blocks.
        assessment = self._assess(
            manifest.replace("  lifecycle: active\n", "")
        )
        self.assertEqual(assessment.current_state, "METADATA")
        # An incomplete deferral clears nothing.
        assessment = self._assess(
            manifest.replace("      intended_resolution: decide it by March\n", "")
        )
        self.assertEqual(assessment.current_state, "METADATA")
        self.assertEqual(assessment.deferred, [])
        self.assertEqual(assessment.to_dict()["deferred"], [])
        self.assertNotIn("Accepted deferrals", assessment.to_markdown())

    def test_certification_and_manifest_mistakes_cannot_be_deferred(self) -> None:
        for requirement, broken in (
            ("AES-002:certification", ("status: approved", "status: candidate")),
            ("AES-002:evidence", ("output_root: build", "output_root: ../build")),
        ):
            with self.subTest(requirement=requirement):
                assessment = self._assess(
                    READY_MANIFEST.replace(*broken).replace(
                        "  certification:\n",
                        "  accepted_deferrals:\n"
                        "    - id: DEF-001\n"
                        f"      requirement: {requirement}\n"
                        "      rationale: later\n"
                        "      owner: example\n"
                        "      intended_resolution: later\n"
                        "  certification:\n",
                    )
                )
                self.assertIn(requirement, self._requirements(assessment))
                self.assertEqual(assessment.deferred, [])


if __name__ == "__main__":
    unittest.main()
