from contextlib import redirect_stderr, redirect_stdout
import io
from itertools import permutations
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import security_alerts as sa  # noqa: E402

REPO = "dlworrell/demo"
NO_ACCESS = sa.GitHubError(403, "GET x: Resource not accessible by integration")
OFF = {
    "code-scanning": sa.GitHubError(404, "GET x: no analysis found"),
    "dependabot": sa.GitHubError(403, "GET x: Dependabot alerts are disabled for this repository."),
    "secret-scanning": sa.GitHubError(404, "GET x: Secret scanning is disabled on this repository."),
}


class FakeGitHub:
    def __init__(self, alerts=None, issues=(), label=True, private=False, installed=True):
        self.alerts = {"code-scanning": [], "dependabot": [], "secret-scanning": [], **(alerts or {})}
        self.issues, self.label, self.private, self.installed = list(issues), label, private, installed
        self.gets, self.posts, self.patches = [], [], []

    def get(self, path):
        self.gets.append(path)
        if "/labels/" in path:
            if self.label:
                return {}
            raise sa.GitHubError(404, "Not Found")
        value = self.alerts[path.split("/")[4]]
        if isinstance(value, Exception):
            raise value
        return value

    def get_all(self, path, limit=1000):
        if path.startswith("/installation"):
            return [{"full_name": REPO, "private": self.private}] if self.installed else []
        return self.issues

    def post(self, path, body):
        self.posts.append((path, body))

    def patch(self, path, body):
        self.patches.append((path, body))


def issue(state, body=sa.MARKER, **extra):
    return {"number": 5, "state": state, "body": body, **extra}


class SecurityAlertTests(unittest.TestCase):
    def run_check(self, gh, *options):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "fitment.json"
            config.write_text(json.dumps({"schema": "aems.fitment-config.v1", "repositories": [REPO]}))
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(out):
                code = sa.main(["--config", str(config), *options], client=gh)
        return code, out.getvalue()

    def test_each_kind_of_alert_opens_the_same_issue(self):
        bodies = set()
        for kind in sa.KINDS.values():
            with self.subTest(kind=kind):
                gh = FakeGitHub({kind: [{"secret": "synthetic-value", "rule": "synthetic-rule"}]})
                code, out = self.run_check(gh)
                [(path, body)] = gh.posts
                self.assertEqual((code, path), (0, f"/repos/{REPO}/issues"))
                self.assertEqual((body["labels"], body["assignees"]), ([sa.SECURITY_LABEL], ["dlworrell"]))
                bodies.add(body["title"] + body["body"] + out)
        # Public text: it must not reveal which kind of alert is open, or anything from it.
        self.assertEqual(len(bodies), 1)
        self.assertNotIn("synthetic", bodies.pop())

    def test_open_alert_with_incomplete_coverage_never_names_kinds(self):
        cases = (
            (("open", "off", "off"), 0, "; no results from one or more alert kinds"),
            (("open", "off", "clear"), 0, "; no results from one or more alert kinds"),
            (("open", "unreadable", "clear"), 1, "; could not read one or more alert kinds"),
            (("open", "unreadable", "unreadable"), 1, "; could not read one or more alert kinds"),
            (("open", "off", "unreadable"), 1,
             "; no results from one or more alert kinds; could not read one or more alert kinds"),
        )
        for states, expected_code, suffix in cases:
            for assignment in set(permutations(states)):
                with self.subTest(states=states, assignment=assignment):
                    alerts = {}
                    for kind, state in zip(sa.KINDS.values(), assignment):
                        alerts[kind] = {
                            "open": [{"secret": "synthetic-value", "rule": "synthetic-rule"}],
                            "clear": [],
                            "off": OFF[kind],
                            "unreadable": NO_ACCESS,
                        }[state]
                    gh = FakeGitHub(alerts)
                    code, out = self.run_check(gh)
                    self.assertEqual((code, len(gh.posts)), (expected_code, 1))
                    self.assertEqual(out, f"- {REPO}: issue opened{suffix}\n")
                    for name in sa.KINDS:
                        self.assertNotIn(name, out)
                    self.assertNotIn("synthetic", out)

    def test_the_secret_itself_is_never_requested(self):
        gh = FakeGitHub()
        self.run_check(gh)
        [path] = [p for p in gh.gets if "/secret-scanning/" in p]
        self.assertIn("hide_secret=true", path)

    def test_a_missing_label_is_created_first(self):
        gh = FakeGitHub({"dependabot": [{}]}, label=False)
        self.run_check(gh)
        self.assertEqual([p for p, _ in gh.posts], [f"/repos/{REPO}/labels", f"/repos/{REPO}/issues"])

    def test_the_issue_follows_the_alerts(self):
        cases = (([{}], "open", None, "unchanged"), ([{}], "closed", "open", "reopened"),
                 ([], "open", "closed", "closed"), ([], "closed", None, "unchanged"))
        for alerts, before, after, word in cases:
            with self.subTest(alerts=alerts, before=before):
                gh = FakeGitHub({"dependabot": alerts}, [issue(before)])
                code, out = self.run_check(gh)
                self.assertEqual((code, gh.posts), (0, []))
                self.assertEqual([b["state"] for _, b in gh.patches], [after] if after else [])
                self.assertIn(f"issue {word}\n", out)

    def test_other_issues_with_the_label_are_left_alone(self):
        gh = FakeGitHub(issues=[issue("open", body="written by a person"), issue("open", pull_request={})])
        self.run_check(gh)
        self.assertEqual((gh.posts, gh.patches), ([], []))

    def test_unreadable_alerts_fail_and_keep_the_issue(self):
        gh = FakeGitHub({"code-scanning": NO_ACCESS}, [issue("open")])
        code, out = self.run_check(gh)
        self.assertEqual((code, gh.patches), (1, []))
        self.assertIn("issue left as it is; could not read: code scanning", out)

    def test_an_open_alert_counts_when_another_kind_is_unreadable(self):
        gh = FakeGitHub({"code-scanning": NO_ACCESS, "dependabot": [{}]})
        self.assertEqual(self.run_check(gh)[0], 1)
        self.assertEqual(len(gh.posts), 1)

    def test_a_feature_that_is_off_is_named_and_is_not_an_error(self):
        code, out = self.run_check(FakeGitHub(OFF))
        self.assertEqual(code, 0)
        self.assertIn("no results from: code scanning, Dependabot, secret scanning", out)

    def test_dry_run_changes_nothing(self):
        for alerts, issues, word in (([{}], [], "opened"), ([], [issue("open")], "closed")):
            gh = FakeGitHub({"dependabot": alerts}, issues)
            code, out = self.run_check(gh, "--dry-run")
            self.assertEqual((code, gh.posts, gh.patches), (0, [], []))
            self.assertIn(f"would be {word}", out)

    def test_private_and_uninstalled_repositories_are_skipped(self):
        for gh in (FakeGitHub({"dependabot": [{}]}, private=True), FakeGitHub({"dependabot": [{}]}, installed=False)):
            code, out = self.run_check(gh)
            self.assertEqual((code, gh.gets, gh.posts), (0, [], []))
            self.assertIn("skipped", out)

    def test_a_failed_write_fails_the_run_without_details(self):
        gh = FakeGitHub({"dependabot": [{}]})
        gh.post = lambda path, body: (_ for _ in ()).throw(sa.GitHubError(410, "synthetic-detail"))
        code, out = self.run_check(gh)
        self.assertEqual(code, 1)
        self.assertIn("failed (GitHubError 410)", out)
        self.assertNotIn("synthetic-detail", out)

    def test_an_unusable_configuration_or_installation_exits_2(self):
        unlisted = FakeGitHub({"dependabot": [{}]})
        unlisted.get_all = lambda path, limit=1000: (_ for _ in ()).throw(NO_ACCESS)
        with tempfile.TemporaryDirectory() as tmp:
            good, invalid = Path(tmp) / "good.json", Path(tmp) / "invalid.json"
            good.write_text(json.dumps({"schema": "aems.fitment-config.v1", "repositories": [REPO]}))
            invalid.write_text("{")
            for name, config, gh in (("missing config", Path(tmp) / "missing.json", FakeGitHub()),
                                     ("invalid config", invalid, FakeGitHub()),
                                     ("installation unreadable", good, unlisted)):
                with self.subTest(name):
                    out, err = io.StringIO(), io.StringIO()
                    with redirect_stdout(out), redirect_stderr(err):
                        code = sa.main(["--config", str(config)], client=gh)
                    self.assertEqual((code, out.getvalue(), gh.gets, gh.posts), (2, "", [], []))
                    self.assertTrue(err.getvalue().startswith("error: "))


if __name__ == "__main__":
    unittest.main()
