"""Tests for scripts/catylist_conformance.py.

Each case changes one thing from a conforming baseline, so no case can pass
because of a difference somewhere else.
"""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import catylist_conformance as conformance  # noqa: E402

REPO = "dlworrell/demo"
GHA, RING_0 = 15368, 5474337
MANIFEST = """\
schema_version: 1
repository:
  full_name: dlworrell/demo
  class: experimental
  ownership: project-owned
governance:
  authority_repository: dlworrell/Catylist
  inventory_revision: 3
standards:
  applicable:
    - AES-002
  security:
    id: AES-SEC-001
    profile: docs/SECURE.md
scopes:
  - id: alpha
    path: alpha/
"""
INVENTORY = {
    "schema": "catylist.repository-inventory.v1", "revision": 3,
    "baseline": {"standards": ["AES-002", "AES-SEC-001"],
                 "integration_checks": {"dev-daily": [], "fitment": ["fitment/source"],
                                        "main": ["fitment/source", "fitment"]}},
    "repositories": [
        {"full_name": REPO, "class": "experimental", "ownership": "project-owned",
         "default_branch_policy": "protected",
         "desired_state": {"integration_branches": True,
                           "required_checks": {"dev-daily": ["build"], "fitment": ["build"], "main": ["build"]},
                           "standards": [{"id": "AES-SEC-002", "applicability": "not-applicable", "reason": "none"}],
                           "scopes": [{"id": "alpha", "path": "alpha/"}]}},
        {"full_name": "dlworrell/ext", "default_branch_policy": "excluded"}]}


class FakeGitHub:
    def __init__(self):
        self.meta = {"default_branch": "main", "private": False, "allow_merge_commit": True,
                     "allow_squash_merge": False, "allow_rebase_merge": False}
        self.checks = {"dev-daily": {("build", GHA)}, "fitment": {("build", GHA), ("fitment/source", RING_0)},
                       "main": {("build", GHA), ("fitment/source", RING_0), ("fitment", RING_0)}}

    def get(self, path):
        assert path == f"/repos/{REPO}", path
        return self.meta

    def get_all(self, path, limit=1000):
        if "/rulesets?" in path:
            return [{"name": n, "enforcement": "active"} for n in
                    ("protect-default-branch", "protect-release-tags", "protect-integration-branches")]
        branch = path.split("/rules/branches/")[1].split("?")[0]
        return [{"type": t} for t in ("deletion", "non_fast_forward", "required_signatures")] + [
            {"type": "pull_request", "parameters": {"allowed_merge_methods": ["merge"]}},
            {"type": "required_status_checks", "parameters": {"required_status_checks": [
                {"context": c, "integration_id": app} for c, app in sorted(self.checks[branch])]}}]


class ConformanceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.root = self.temp / "repo"
        (self.root / "alpha").mkdir(parents=True)
        self.inventory = copy.deepcopy(INVENTORY)
        self.desired = self.inventory["repositories"][0]["desired_state"]
        self.fitment = self.temp / "fitment.json"
        self.fitment.write_text(json.dumps({"schema": "aems.fitment-config.v1", "repositories": [REPO]}))
        self.required = self.temp / "required.json"
        self.write_required("build")

    def write_required(self, context):
        own = [{"context": context, "app": "github-actions"}]
        source = {"context": "fitment/source", "app": "catylist-ring-0"}
        self.required.write_text(json.dumps({
            "schema": "aems.required-checks.v1", "apps": {"github-actions": GHA, "catylist-ring-0": RING_0},
            "repositories": {REPO: {"dev-daily": own, "fitment": own + [source],
                                    "main": own + [source, {"context": "fitment", "app": "catylist-ring-0"}]}}}))

    def assess(self, manifest=MANIFEST, **options):
        path = self.root / "aes-manifest.yaml"
        path.unlink(missing_ok=True)
        if manifest is not None:
            path.write_text(manifest)
        return conformance.assess(self.root, REPO, self.inventory, ["README.md", "alpha/a.c"],
                                  fitment=self.fitment, required=self.required, **options)

    def assert_only_finding(self, result, check, text):
        self.assertEqual(result.outcome, "nonconforming")
        self.assertEqual([c for c, _ in result.findings], [check], result.findings)
        self.assertIn(text, result.findings[0][1])

    def assert_only_unverified(self, result, check, text):
        self.assertEqual(result.findings, [])
        self.assertEqual(result.outcome, "unverified")
        self.assertEqual([c for c, _ in result.unverified], [check], result.unverified)
        self.assertIn(text, result.unverified[0][1])

    def test_matching_repository_conforms(self):
        result = self.assess(gh=FakeGitHub())
        self.assertEqual((result.outcome, result.findings, result.unverified, result.notes),
                         ("conforming", [], [], []))

    def test_each_manifest_difference_is_a_finding(self):
        for old, new, check, text in (
                ("dlworrell/demo", "dlworrell/other", "manifest", "full_name"),
                ("class: experimental", "class: authority", "manifest", "repository.class is 'authority'"),
                ("  class: experimental\n", "", "manifest", "repository.class is missing"),
                ("ownership: project-owned", "ownership: external", "manifest", "repository.ownership"),
                ("authority_repository: dlworrell/Catylist", "authority_repository: x/y", "manifest", "authority"),
                ("  inventory_revision: 3\n", "", "manifest", "inventory_revision is missing"),
                ("inventory_revision: 3", "inventory_revision: 4", "manifest", "is at 3"),
                ("inventory_revision: 3", "inventory_revision: true", "manifest", "whole number"),
                ("- AES-002", "- AES-009", "standards", "AES-002 applies"),
                ("profile: docs/SECURE.md", "applicability: not-applicable", "standards", "says not-applicable"),
                ("- AES-002", "- AES-002\n    - AES-SEC-002", "standards", "AES-SEC-002 does not apply")):
            with self.subTest(new=new, text=text):
                self.assertIn(old, MANIFEST)
                self.assert_only_finding(self.assess(MANIFEST.replace(old, new, 1)), check, text)

    def test_a_contradiction_is_found_wherever_the_block_is_named(self):
        listed = MANIFEST.replace("- AES-002", "- AES-002\n    - AES-SEC-002", 1)
        for key in ("a11y", "zone"):  # sort before and after ``applicable``
            block = f"  {key}:\n    id: AES-SEC-002\n    applicability: not-applicable\n"
            for old, new in (("standards:\n", "standards:\n" + block), ("scopes:\n", block + "scopes:\n")):
                with self.subTest(key=key, before=old):
                    self.assertIn(old, listed)
                    self.assert_only_finding(self.assess(listed.replace(old, new, 1)),
                                             "standards", "says contradictory")

    def test_missing_symlinked_and_unreadable_manifests_are_findings(self):
        self.assert_only_finding(self.assess(None), "manifest", "is missing")
        self.assert_only_finding(self.assess("a: 1\na: 2\n"), "manifest", "cannot be read")
        (self.temp / "outside.yaml").write_text(MANIFEST)
        (self.root / "aes-manifest.yaml").unlink()
        (self.root / "aes-manifest.yaml").symlink_to(self.temp / "outside.yaml")
        result = conformance.assess(self.root, REPO, self.inventory, [])
        self.assert_only_finding(result, "manifest", "is missing")

    def test_older_revision_is_a_note_only(self):
        result = self.assess(MANIFEST.replace("inventory_revision: 3", "inventory_revision: 1"))
        self.assertEqual(result.outcome, "conforming")
        self.assertIn("revision 1", result.notes[0][1])

    def test_scopes_are_compared_in_both_directions(self):
        self.desired["scopes"] = []
        self.assert_only_finding(self.assess(), "scopes", "the inventory does not")
        self.desired["scopes"] = [{"id": "alpha", "path": "alpha/"}, {"id": "beta", "path": "beta/"}]
        self.assert_only_finding(self.assess(), "scopes", "the manifest does not")

    def test_scope_without_a_directory_breaks_coverage(self):
        (self.root / "alpha").rmdir()
        self.assert_only_finding(self.assess(), "scopes", "coverage does not hold")

    def test_undecided_values_are_unverified_never_guessed(self):
        self.desired["standards"][0].update(applicability="undecided", reason="new bridge")
        self.assert_only_unverified(self.assess(), "standards", "new bridge")
        self.desired["standards"] = []
        self.desired["scopes"], self.desired["unresolved"] = None, {"scopes": "not audited"}
        self.assert_only_unverified(self.assess(), "scopes", "not audited")

    def test_inventory_without_revision_or_desired_state_is_unverified(self):
        del self.inventory["revision"], self.inventory["baseline"]
        del self.inventory["repositories"][0]["desired_state"]
        result = self.assess(gh=FakeGitHub())
        self.assertEqual((result.outcome, result.findings), ("unverified", []))
        self.assertEqual({c for c, _ in result.unverified}, {"inventory", "manifest", "scopes", "rulesets"})

    def test_ruleset_difference_is_measured_against_the_inventory(self):
        gh = FakeGitHub()
        gh.checks["main"].remove(("build", GHA))
        result = self.assess(gh=gh)
        self.assert_only_finding(result, "rulesets", "missing build")
        self.assertIn("differ from the inventory", result.findings[0][1])

    def test_inventory_wins_over_aems_lists(self):
        self.write_required("old-name")
        self.fitment.write_text(json.dumps({"schema": "aems.fitment-config.v1", "repositories": []}))
        result = self.assess(gh=FakeGitHub())
        self.assertEqual(result.outcome, "conforming")
        self.assertEqual(sorted(text.split(" ")[1] for _, text in result.notes),
                         ["config/fitment.json", "config/required-checks.json"])

    def test_private_repository_and_hidden_settings_are_unverified(self):
        gh = FakeGitHub()
        gh.meta["private"] = True
        self.assert_only_unverified(self.assess(gh=gh), "rulesets", "not public")
        gh = FakeGitHub()
        del gh.meta["allow_squash_merge"]
        self.assert_only_unverified(self.assess(gh=gh), "rulesets", "allow_squash_merge")

    def test_signature_reports(self):
        path = self.temp / "signatures.json"
        self.assert_only_unverified(self.assess(signatures=path), "signatures", "missing or unreadable")
        path.write_text('{"outcome": "pass", "diagnostics": []}')
        self.assertEqual(self.assess(signatures=path).outcome, "conforming")
        path.write_text('{"outcome": "violation", "diagnostics": ["Commit abc is not verified"]}')
        self.assert_only_finding(self.assess(signatures=path), "signatures", "abc")
        path.write_text('{"outcome": "indeterminate", "diagnostics": []}')
        self.assert_only_unverified(self.assess(signatures=path), "signatures", "indeterminate")

    def run_main(self, *extra, repository=REPO):
        (self.root / "aes-manifest.yaml").write_text(MANIFEST)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        source = self.temp / "inventory.json"
        source.write_text(json.dumps(self.inventory))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = conformance.main([str(self.root), "--repository", repository, "--inventory", str(source), *extra])
        return code, out.getvalue(), err.getvalue()

    def test_command_writes_deterministic_reports_and_exit_status(self):
        first, second = self.temp / "one/report.json", self.temp / "two/report.json"
        code, out, _ = self.run_main("--json-output", str(first), "--markdown-output", str(self.temp / "r.md"),
                                     "--inventory-commit", "f" * 40)
        self.assertEqual(code, 0)
        self.assertEqual(out, (self.temp / "r.md").read_text())
        self.run_main("--json-output", str(second), "--inventory-commit", "f" * 40)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(json.loads(first.read_text())["schema"], conformance.SCHEMA)
        self.desired["scopes"] = []
        self.assertEqual(self.run_main()[0], 1)
        self.desired["scopes"] = None
        self.assertEqual(self.run_main()[0], 3)

    def test_command_refuses_unknown_and_unprotected_repositories_and_bad_inventory(self):
        for name in ("dlworrell/nope", "dlworrell/ext"):
            code, _, err = self.run_main(repository=name)
            self.assertEqual(code, 2)
            self.assertIn(name, err)
        self.inventory["schema"] = "other"
        self.assertEqual(self.run_main()[0], 2)


class WorkflowTests(unittest.TestCase):
    """Run the workflow step's own shell text with a stand-in for the Python scripts."""

    def run_step(self, status, mode):
        text = (ROOT / ".github/workflows/catylist-conformance-distributed.yml").read_text()
        step = text.split("- name: Compare with the inventory\n", 1)[1].split("\n      - name:", 1)[0]
        script = textwrap.dedent(step.split("        run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as temporary:
            temp = Path(temporary)
            for name, body in (("python3", f"#!/bin/sh\ncase \"$1\" in *pr_signatures.py) exit 1;; esac\nexit {status}\n"),
                               ("git", "#!/bin/sh\necho abc\n")):
                (temp / name).write_text(body)
                (temp / name).chmod(0o755)
            env = {**os.environ, "PATH": f"{temp}:{os.environ['PATH']}", "MODE": mode, "PULL_REQUEST": "7",
                   "HEAD_SHA": "a" * 40, "OUTPUT": str(temp / "out"), "GITHUB_REPOSITORY": REPO,
                   "GITHUB_OUTPUT": str(temp / "outputs"), "GITHUB_STEP_SUMMARY": str(temp / "summary")}
            run = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                                 cwd=temp, env=env, capture_output=True, text=True)
            return run.returncode, (temp / "outputs").read_text().strip()

    def test_only_enforce_blocks_a_difference_and_an_error_always_fails(self):
        for status, outcome, report_only, enforce in (
                (0, "conforming", 0, 0), (1, "nonconforming", 0, 1), (3, "unverified", 0, 0), (2, "error", 2, 2)):
            with self.subTest(outcome=outcome):
                self.assertEqual(self.run_step(status, "report-only"), (report_only, f"outcome={outcome}"))
                self.assertEqual(self.run_step(status, "enforce"), (enforce, f"outcome={outcome}"))


if __name__ == "__main__":
    unittest.main()
