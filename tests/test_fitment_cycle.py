from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fitment_cycle as fc


REPO = "dlworrell/ruleset-sandbox"
NOW = dt.datetime(2026, 10, 26, 12, 0, tzinfo=dt.timezone.utc)
FIT = "f" * 40
DAILY = "d" * 40
MAIN = "a" * 40
FAKE_KEY = "sk-" + "ant-" + "x" * 30
CONFIG = fc.Config("dlworrell/AEMS", "claude-opus-5-5", "medium", (REPO,))


def finding(**overrides) -> dict:
    item = {"file": "src/tool.py", "kind": "test", "severity": "major", "title": "New --strict flag has no test",
            "detail": "The patch adds --strict but no test exercises it.", "remedy": "Add a refusal-case test."}
    item.update(overrides)
    return item


class FakeBlock:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class FakeResponse:
    def __init__(self, text, stop_reason="end_turn"):
        self.content = [FakeBlock(text)]
        self.stop_reason = stop_reason


class FakeModel:
    def __init__(self, responder):
        self.responder = responder
        self.requests: list[dict] = []
        self.beta = self
        self.messages = self

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return self.responder(kwargs)


def reviewer(findings=None, key=FAKE_KEY, responder=None):
    model = FakeModel(responder or (lambda _r: FakeResponse(json.dumps({"findings": findings or [], "summary": "ok"}))))
    return fc.Reviewer(prompt="prompt", model="claude-opus-5-5", effort="medium", api_key=key,
                       client_factory=lambda _k: model), model


class FakeGitHub:
    def __init__(self, routes: dict[str, object]):
        self.routes = routes
        self.posts: list[tuple[str, dict]] = []
        self.patches: list[tuple[str, dict]] = []
        self.puts: list[tuple[str, dict]] = []

    def get(self, path):
        if path in self.routes:
            value = self.routes[path]
        else:
            matches = [k for k in self.routes if path.startswith(k + "?")]
            if not matches:
                raise fc.GitHubError(404, f"no route for {path}")
            value = self.routes[max(matches, key=len)]
        if isinstance(value, Exception):
            raise value
        return value

    def get_all(self, path, limit=1000):
        value = self.get(path)
        if isinstance(value, dict) and "repositories" in value:
            value = value["repositories"]
        return list(value)[:limit]

    def post(self, path, body):
        self.posts.append((path, body))
        number = 100 + len(self.posts)
        if path == f"/repos/{REPO}/pulls":
            head = body["head"]
            pr = promotion(number, head, body["base"], DAILY if head == "dev-daily" else FIT)
            self.routes[f"/repos/{REPO}/pulls/{number}"] = pr
            return pr
        return {"number": number}

    def put(self, path, body):
        self.puts.append((path, body))
        return {}

    def patch(self, path, body):
        self.patches.append((path, body))
        return {}

    def graphql(self, query, variables):
        return {}

    def raw(self, url):
        return None


def promotion(number, head="dev-daily", base="fitment", sha=DAILY, repository=REPO, state="open"):
    return {"number": number, "state": state, "head": {"ref": head, "sha": sha, "repo": {"full_name": repository}},
            "base": {"ref": base, "repo": {"full_name": REPO}}}


class PromotionGitHub(FakeGitHub):
    """Model a just-created PR and allow its live subject to change before the verification read."""

    def __init__(self, *, live=None, create_error=None, created_override=None):
        super().__init__(routes(**{f"/repos/{REPO}/compare/main...fitment": promoted(),
                                   f"/repos/{REPO}/compare/fitment...dev-daily": {"ahead_by": 1}}))
        self.live = live or (lambda pr: pr)
        self.create_error = create_error
        self.created_override = created_override or {}
        self.created = []

    def post(self, path, body):
        if path == f"/repos/{REPO}/pulls":
            if self.create_error:
                raise self.create_error
            super().post(path, body)
            head, base = body["head"], body["base"]
            pr = promotion(100 + len(self.created), head, base, DAILY if head == "dev-daily" else FIT)
            self.created.append(pr)
            self.routes[f"/repos/{REPO}/pulls/{pr['number']}"] = self.live(pr)
            owner = REPO.split("/")[0]
            self.routes[f"/repos/{REPO}/pulls?state=open&head={owner}:{head}&base={base}&per_page=10"] = [pr]
            self.routes[f"/repos/{REPO}/pulls?state=open&base={base}&per_page=100"] = [pr]
            return {**pr, **self.created_override}
        return super().post(path, body)


class PagedChecksGitHub(FakeGitHub):
    """Serve a commit's check runs 100 to a page with ``total_count``, as GitHub does."""

    def __init__(self, routes_: dict[str, object], runs_by_sha: dict[str, list[dict]]):
        super().__init__(routes_)
        self.runs_by_sha = runs_by_sha
        self.pages: list[tuple[str, int]] = []

    def get(self, path):
        prefix, _, query = path.partition("/check-runs?")
        sha = prefix.rsplit("/", 1)[-1]
        if query and sha in self.runs_by_sha:
            params = dict(part.split("=", 1) for part in query.split("&"))
            if params.get("per_page") != "100" or "page" not in params:
                raise fc.GitHubError(404, f"unpaged check-runs read: {path}")
            page = int(params["page"])
            self.pages.append((sha, page))
            runs = self.runs_by_sha[sha]
            return {"total_count": len(runs), "check_runs": runs[(page - 1) * 100:page * 100]}
        return super().get(path)


def green(*names):
    return {"check_runs": [{"name": n, "status": "completed", "conclusion": "success"} for n in names or ("Test",)]}


def routes(**extra) -> dict:
    base = {
        "/installation/repositories": {"repositories": [{"full_name": REPO}]},
        f"/repos/{REPO}": {"default_branch": "main"},
        f"/repos/{REPO}/branches/dev-daily": {"commit": {"sha": DAILY}},
        f"/repos/{REPO}/branches/fitment": {"commit": {"sha": FIT}},
        # The shared fixture models branches with both deletion and PR rules.
        f"/repos/{REPO}/rules/branches/dev-daily": [{"type": "deletion"}, {"type": "pull_request"}],
        f"/repos/{REPO}/rules/branches/fitment": [{"type": "deletion"}, {"type": "pull_request"}],
        f"/repos/{REPO}/pulls?state=open&base=fitment&per_page=100": [],
        f"/repos/{REPO}/pulls?state=open&base=main&per_page=100": [],
        f"/repos/{REPO}/issues?state=open&labels=fitment&per_page=100": [],
        f"/repos/{REPO}/compare/main...fitment": {"ahead_by": 0, "commits": [], "files": []},
        f"/repos/{REPO}/compare/main...{FIT}": {"ahead_by": 0, "commits": [], "files": []},
        f"/repos/{REPO}/compare/fitment...dev-daily": {"ahead_by": 0},
        f"/repos/{REPO}/commits/{FIT}/check-runs": green(),
        f"/repos/{REPO}/commits/{DAILY}/check-runs": green(),
        f"/repos/{REPO}/pulls?state=open&head=dlworrell:dev-daily&base=fitment&per_page=10": [],
        f"/repos/{REPO}/pulls?state=open&head=dlworrell:fitment&base=main&per_page=10": [],
        f"/repos/{REPO}/commits": [{"author": {"login": "contributor"}}],
        f"/repos/{REPO}/assignees/contributor": {},
    }
    base.update(extra)
    return base


def promoted(files=("src/tool.py",), messages=("feat: add --strict",)) -> dict:
    return {"ahead_by": len(messages), "status": "ahead",
            "html_url": f"https://github.com/{REPO}/compare/main...{FIT}",
            "commits": [{"sha": "c" * 40, "commit": {"message": m}} for m in messages],
            "files": [{"filename": f, "status": "modified", "patch": "@@ -1 +1,2 @@\n x\n+y"} for f in files]}


class PureTests(unittest.TestCase):
    def test_parse_review_validates_and_scopes_findings(self):
        found, summary = fc.parse_review({"findings": [finding(), finding(file="other.py")], "summary": "s"},
                                         {"src/tool.py"})
        self.assertEqual([f.file for f in found], ["src/tool.py"])
        self.assertEqual(summary, "s")
        for bad in ({}, {"findings": "x"}, {"findings": [finding(kind="style")]},
                    {"findings": [finding(severity="critical")]}, {"findings": [finding(title="")]}, {"findings": [1]}):
            with self.subTest(bad=bad), self.assertRaises(fc.ReviewUnavailable):
                fc.parse_review(bad, {"src/tool.py"})

    def test_fingerprint_ignores_case_and_punctuation_but_not_file_or_kind(self):
        a = fc.ReviewFinding("a.py", "test", "major", "New --strict flag has no test!", "", "")
        b = fc.ReviewFinding("a.py", "test", "minor", "new strict FLAG has no test", "x", "y")
        self.assertEqual(a.fingerprint, b.fingerprint)
        self.assertNotEqual(a.fingerprint, fc.ReviewFinding("b.py", "test", "major", a.title, "", "").fingerprint)
        self.assertNotEqual(a.fingerprint, fc.ReviewFinding("a.py", "documentation", "major", a.title, "", "").fingerprint)

    def test_batches_split_and_omit_oversized_patches_without_truncating(self):
        files = [{"path": f"f{i}", "status": "modified", "patch": "x" * 400} for i in range(10)]
        batches = fc.review_batches(files, limit=1200)
        self.assertGreater(len(batches), 1)
        self.assertEqual(sum(len(b) for b in batches), 10)
        huge = fc.review_batches([{"path": "big", "status": "added", "patch": "x" * 5000}], limit=1200)
        self.assertIsNone(huge[0][0]["patch"])
        self.assertIn("patch_omitted", huge[0][0])

    def test_closing_references(self):
        self.assertEqual(fc.closing_references("Fixes #12, closes #3 and resolved #40; see #7"), {12, 3, 40})

    def test_closing_references_close_every_number_in_a_list(self):
        self.assertEqual(fc.closing_references("Fixes #1, #2 and #3"), {1, 2, 3})
        self.assertEqual(fc.closing_references("closes #3, and #4"), {3, 4})
        self.assertEqual(fc.closing_references("Fixes: #5"), {5})
        self.assertEqual(fc.closing_references("fix(x): y\n\nFixes #8\nFixes #9\n"), {8, 9})
        self.assertEqual(fc.closing_references("Fixes #10, see #11"), {10})
        self.assertEqual(fc.closing_references("Fixes dlworrell/Catylist#26"), set())
        self.assertEqual(fc.closing_references("see #7 and #8"), set())

    def test_issue_age_days(self):
        self.assertEqual(fc.issue_age_days("2026-01-01T00:00:00Z", dt.datetime(2026, 1, 15, tzinfo=dt.timezone.utc)), 14)
        self.assertIsNone(fc.issue_age_days("", NOW))
        self.assertIsNone(fc.issue_age_days("yesterday", NOW))

    def test_ci_outcome(self):
        self.assertFalse(fc.ci_outcome([])[0])
        self.assertFalse(fc.ci_outcome([{"name": "fitment", "status": "completed", "conclusion": "success"}])[0])
        self.assertIn("Waiting", fc.ci_outcome([{"name": "Test", "status": "in_progress"}])[1])
        self.assertIn("Failing: Test", fc.ci_outcome([{"name": "Test", "status": "completed", "conclusion": "failure"}])[1])
        self.assertTrue(fc.ci_outcome(green("Test", "Lint")["check_runs"])[0])

    def test_release_outcome_holds_on_incomplete_code_scanning(self):
        def codeql(title, slug="github-advanced-security", conclusion="neutral"):
            return {"name": "CodeQL", "status": "completed", "conclusion": conclusion,
                    "app": {"slug": slug}, "output": {"title": title}}
        tests = green("Test")["check_runs"]
        for title in ("6 configurations not found", "1 configuration not found"):
            runs = [*tests, codeql(title)]
            passed, why = fc.release_outcome(runs)
            self.assertFalse(passed)
            self.assertIn(title, why)
            self.assertTrue(fc.ci_outcome(runs)[0])  # dev-daily scans only changed languages
        for run in (codeql("No new alerts", conclusion="success"), codeql(None), codeql("1 configuration not found", "other")):
            self.assertTrue(fc.release_outcome([*tests, run])[0])
        self.assertIn("Failing", fc.release_outcome([codeql("2 new alerts", conclusion="failure")])[1])

    def test_gate(self):
        ok = (True, "fine")
        self.assertEqual(fc.gate(ok, [], ok)[0], "success")
        self.assertEqual(fc.gate((False, "Failing: Test."), [], ok)[0], "failure")
        self.assertEqual(fc.gate(ok, [], (False, "could not run"))[0], "failure")
        conclusion, _, summary = fc.gate(ok, [{"number": 7}], ok)
        self.assertEqual(conclusion, "failure")
        self.assertIn("#7", summary)

    def test_source_rules(self):
        self.assertEqual(fc.source_outcome("fitment", "dev-daily", "main")[0], "success")
        self.assertEqual(fc.source_outcome("fitment", "fix/1-x", "main")[0], "failure")
        self.assertEqual(fc.source_outcome("main", "fitment", "main")[0], "success")
        self.assertEqual(fc.source_outcome("main", "dev-daily", "main")[0], "failure")
        self.assertIsNone(fc.source_outcome("dev-daily", "fix/1-x", "main"))

    def test_config_refuses_bad_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            for data in ({"schema": "x"},
                         {"schema": fc.CONFIG_SCHEMA, "ledger_repository": "dlworrell/AEMS", "model": "m",
                          "effort": "huge", "repositories": []},
                         {"schema": fc.CONFIG_SCHEMA, "ledger_repository": "dlworrell/AEMS", "model": "m",
                          "effort": "medium", "repositories": ["no slash"]}):
                path.write_text(json.dumps(data))
                with self.subTest(data=data), self.assertRaises(fc.FitmentError):
                    fc.Config.load(path)


class CycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, gh, review=None, dry_run=False, state=None):
        review = review or reviewer()[0]
        store = fc.StateStore(None, "dlworrell/AEMS", dry_run, Path(self.tmp.name))
        if state is not None:
            store.load = lambda: state  # type: ignore[assignment]
        return fc.Cycle(github=gh, store=store, reviewer=review, config=CONFIG, now=NOW, dry_run=dry_run,
                        log=lambda _m: None)

    def checks(self, gh, name):
        return [b for p, b in gh.posts if p.endswith("/check-runs") and b["name"] == name]

    def test_uninstalled_and_private_repositories_are_skipped_not_failed(self):
        # Owner decision 2026-11-06: skip private repositories and any the App cannot reach.
        for installed in ([], [{"full_name": REPO, "private": True}]):
            with self.subTest(installed=installed):
                gh = FakeGitHub(routes(**{"/installation/repositories": {"repositories": installed}}))
                cycle = self.make(gh)
                self.assertEqual(cycle.run(), 0)
                self.assertEqual(cycle.errors, [])
                self.assertEqual(len(cycle.skipped), 1)
                self.assertIn(REPO, cycle.skipped[0])
                self.assertEqual((gh.posts, gh.patches, gh.puts), ([], [], []))

    def test_missing_branch_is_an_error(self):
        gh = FakeGitHub(routes(**{f"/repos/{REPO}/branches/fitment": fc.GitHubError(404, "missing")}))
        cycle = self.make(gh)
        self.assertEqual(cycle.run(), 1)
        self.assertIn("fitment: branch is missing", cycle.errors[0])
        self.assertEqual((gh.posts, gh.patches, gh.puts), ([], [], []))

    def test_unprotected_integration_branch_stops_before_any_cycle_write(self):
        for branch in (fc.DAILY, fc.FITMENT):
            with self.subTest(branch=branch):
                gh = FakeGitHub(routes(**{
                    f"/repos/{REPO}/rules/branches/{branch}": [],
                    f"/repos/{REPO}/compare/fitment...dev-daily": {"ahead_by": 1},
                    f"/repos/{REPO}/compare/main...{FIT}": promoted(),
                }))
                review, model = reviewer([finding()])
                cycle = self.make(gh, review)
                self.assertEqual(cycle.run(), 1)
                self.assertIn(f"{branch}: no active deletion rule", cycle.errors[0])
                self.assertEqual((gh.posts, gh.patches, gh.puts), ([], [], []))
                self.assertEqual(model.requests, [])

    def test_unavailable_retention_evidence_stops_even_a_dry_run(self):
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/rules/branches/dev-daily": fc.GitHubError(403, "forbidden"),
        }))
        cycle = self.make(gh, dry_run=True)
        self.assertEqual(cycle.run(), 1)
        self.assertIn("retention is unverified", cycle.errors[0])
        self.assertEqual((gh.posts, gh.patches, gh.puts), ([], [], []))

    def test_finding_is_filed_to_the_author_and_holds_the_gate(self):
        open_issues = []
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/compare/main...{FIT}": promoted(),
            f"/repos/{REPO}/compare/main...fitment": promoted(),
            f"/repos/{REPO}/issues?state=open&labels=fitment&per_page=100": open_issues,
        }))
        review, model = reviewer([finding()])
        original_post = gh.post

        def post(path, body):  # issues filed this run become open issues for the gate
            result = original_post(path, body)
            if path == f"/repos/{REPO}/issues":
                open_issues.append({"number": result["number"], "body": body["body"],
                                    "labels": [{"name": n} for n in body["labels"]]})
            return result
        gh.post = post
        cycle = self.make(gh, review)
        self.assertEqual(cycle.run(), 0, cycle.errors)
        issues = [b for p, b in gh.posts if p == f"/repos/{REPO}/issues"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["assignees"], ["contributor"])
        self.assertEqual(issues[0]["labels"], ["fitment", "major", "test"])
        self.assertIn("@contributor", issues[0]["body"])
        self.assertIn("Fixes #<this issue number>", issues[0]["body"])
        self.assertIn("Not human review", issues[0]["body"])
        gate = self.checks(gh, "fitment")
        self.assertEqual((gate[0]["head_sha"], gate[0]["conclusion"]), (FIT, "failure"))
        self.assertFalse([b for p, b in gh.posts if p.endswith("/pulls")])
        self.assertEqual(cycle.state["repos"][REPO]["reviewed"], FIT)
        sent = json.loads(model.requests[0]["messages"][0]["content"].split("<change>\n", 1)[1].rsplit("\n</change>", 1)[0])
        self.assertEqual(sent["files"][0]["path"], "src/tool.py")
        self.assertEqual(model.requests[0]["output_config"]["format"]["schema"], fc.REVIEW_SCHEMA)

    def test_known_finding_is_not_filed_again(self):
        fp = fc.ReviewFinding(**finding()).fingerprint
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/compare/main...{FIT}": promoted(),
            f"/repos/{REPO}/issues?state=open&labels=fitment&per_page=100": [
                {"number": 5, "body": f"<!-- fitment:fp={fp} -->", "labels": [{"name": "fitment"}, {"name": "minor"}]}],
        }))
        cycle = self.make(gh, reviewer([finding()])[0])
        cycle.run()
        self.assertFalse([p for p, _ in gh.posts if p == f"/repos/{REPO}/issues"])

    def _review_copies(self, *, tree=None, reviewed="c" * 40, status="added", sha="a1"):
        """The files sent to the model when one skill copy and one source file changed."""
        skill = ".agents/skills/x/SKILL.md"
        compare = promoted(files=(skill, "src/a.py"))
        compare["files"][0].update(sha=sha, status=status)
        source = fc.SHARED_COPIES_SOURCE
        if tree is None:
            tree = {"tree": [{"path": skill, "sha": "a1", "type": "blob"}]}
        gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/main...{FIT}": compare,
                                  f"/repos/{source}/git/trees/{reviewed}?recursive=1": tree}))
        review, model = reviewer()
        cycle = self.make(gh, review)
        load = cycle.store.load

        def with_source():
            state = load()
            if reviewed:
                state["repos"][source] = {"reviewed": reviewed}
            return state
        with mock.patch.object(cycle.store, "load", with_source):
            self.assertEqual(cycle.run(), 0)
        self.assertEqual(len(model.requests), 1)
        item = json.loads(model.requests[0]["messages"][0]["content"].split("<change>\n", 1)[1]
                          .rsplit("\n</change>", 1)[0])
        return [f["path"] for f in item["files"]], item["all_changed_files"]

    def test_an_identical_skill_copy_is_not_reviewed_again(self):
        sent, listed = self._review_copies()
        self.assertEqual(sent, ["src/a.py"])
        self.assertEqual([f["path"] for f in listed], [".agents/skills/x/SKILL.md", "src/a.py"])
        self.assertIn("already reviewed", listed[0]["note"])
        self.assertNotIn("note", listed[1])

    def test_any_doubt_about_a_skill_copy_means_a_review(self):
        for case in ({"sha": "b2"}, {"sha": None}, {"status": "removed"}, {"status": "renamed"}, {"reviewed": None},
                     {"tree": {"truncated": True, "tree": [
                         {"path": ".agents/skills/x/SKILL.md", "sha": "a1", "type": "blob"}]}},
                     {"tree": {"tree": [{"path": ".agents/skills/y/SKILL.md", "sha": "a1", "type": "blob"}]}},
                     {"tree": fc.GitHubError(502, "unavailable")}):
            with self.subTest(case=case):
                sent, _ = self._review_copies(**case)
                self.assertEqual(sent, [".agents/skills/x/SKILL.md", "src/a.py"])

    def test_a_change_of_only_identical_copies_asks_the_model_nothing(self):
        skill, source, seen = ".agents/skills/x/SKILL.md", fc.SHARED_COPIES_SOURCE, "c" * 40
        compare = promoted(files=(skill,))
        compare["files"][0]["sha"] = "a1"
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/compare/main...{FIT}": compare,
            f"/repos/{source}/git/trees/{seen}?recursive=1": {"tree": [{"path": skill, "sha": "a1", "type": "blob"}]}}))
        review, model = reviewer([finding(file=skill)])
        cycle = self.make(gh, review)
        cycle.state = {"repos": {source: {"reviewed": seen}}}
        passed, _ = cycle.review(REPO, "main", FIT)
        self.assertTrue(passed)
        self.assertEqual(model.requests, [])
        self.assertEqual(cycle.state["repos"][REPO]["reviewed"], FIT)
        self.assertFalse([p for p, _ in gh.posts if p == f"/repos/{REPO}/issues"])
        self.assertIn("1 shared copies not reviewed again", str(cycle.summary))

    def test_the_source_repository_reviews_its_own_copies(self):
        gh = FakeGitHub(routes())
        cycle = self.make(gh, reviewer()[0])
        cycle.state = {"repos": {fc.SHARED_COPIES_SOURCE: {"reviewed": "c" * 40}}}
        files = [{"filename": ".agents/skills/x/SKILL.md", "sha": "a1", "status": "modified"}]
        self.assertEqual(cycle.reviewed_copies(fc.SHARED_COPIES_SOURCE, files), set())

    def test_every_review_request_lists_all_changed_files(self):
        # code-noodling #272-#274: a source file and its tests landed in different requests,
        # and the reviewer, seeing only its own batch, reported the tests as missing.
        big = "@@ -1 +1,2 @@\n x\n+" + "y" * (fc.MAX_MODEL_INPUT_CHARS // 3)
        compare = promoted(files=("src/a.py", "src/tool.py", "tests/test_tool.py"))
        for entry in compare["files"]:
            entry["patch"] = big
        gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/main...{FIT}": compare}))
        review, model = reviewer()
        self.assertEqual(self.make(gh, review).run(), 0)
        items = [json.loads(r["messages"][0]["content"].split("<change>\n", 1)[1].rsplit("\n</change>", 1)[0])
                 for r in model.requests]
        self.assertGreater(len(items), 1)
        everything = ["src/a.py", "src/tool.py", "tests/test_tool.py"]
        for number, item in enumerate(items, start=1):
            self.assertEqual(item["request"], f"{number} of {len(items)}")
            self.assertEqual([f["path"] for f in item["all_changed_files"]], everything)
            self.assertTrue(all(set(f) == {"path", "status"} for f in item["all_changed_files"]))
        # Each file's patch is still sent exactly once, in some request.
        self.assertEqual(sorted(f["path"] for item in items for f in item["files"]), everything)

    def _fix_routes(self, issue_labels=("fitment", "minor"), comments=None, other_files=()):
        fix = "f" * 40
        compare = promoted(files=("src/tool.py", *other_files), messages=("fix: tighten --strict\n\nFixes #12",))
        compare["commits"][0]["sha"] = fix
        return FakeGitHub(routes(**{
            f"/repos/{REPO}/compare/main...{FIT}": compare,
            f"/repos/{REPO}/issues/12": {"number": 12, "labels": [{"name": n} for n in issue_labels]},
            f"/repos/{REPO}/commits/{fix}": {"files": [{"filename": "src/tool.py"}]},
            f"/repos/{REPO}/issues/12/comments": comments if comments is not None else [],
        }))

    def test_minor_finding_in_a_fix_is_a_comment_on_the_fixed_issue(self):
        gh = self._fix_routes(other_files=("src/other.py",))
        review, _ = reviewer([finding(severity="minor"),
                              finding(severity="minor", file="src/other.py", title="Other gap"),
                              finding(severity="major", title="Major gap in the fix")])
        self.assertEqual(self.make(gh, review).run(), 0)
        comments = [b for p, b in gh.posts if p == f"/repos/{REPO}/issues/12/comments"]
        self.assertEqual(len(comments), 1)
        self.assertIn("New --strict flag has no test", comments[0]["body"])
        self.assertIn("does not block release", comments[0]["body"])
        self.assertIn(f"fitment:fp={fc.ReviewFinding(**finding(severity='minor')).fingerprint}", comments[0]["body"])
        filed = sorted(b["title"] for p, b in gh.posts if p == f"/repos/{REPO}/issues")
        # The minor gap in a file the fix did not touch, and the major gap in the fixed file, stay issues.
        self.assertEqual(filed, ["fitment: Major gap in the fix (src/tool.py)", "fitment: Other gap (src/other.py)"])

    def test_follow_up_is_not_posted_twice_and_needs_a_fitment_issue(self):
        fp = fc.ReviewFinding(**finding(severity="minor")).fingerprint
        gh = self._fix_routes(comments=[{"body": f"earlier <!-- fitment:fp={fp} -->"}])
        self.make(gh, reviewer([finding(severity="minor")])[0]).run()
        self.assertFalse([p for p, _ in gh.posts if p.startswith(f"/repos/{REPO}/issues")
                          and not p.endswith("/labels")])
        gh = self._fix_routes(issue_labels=("bug",))  # Fixes #12 where #12 is not a fitment issue
        self.make(gh, reviewer([finding(severity="minor")])[0]).run()
        self.assertFalse([p for p, _ in gh.posts if p == f"/repos/{REPO}/issues/12/comments"])
        self.assertEqual(len([p for p, _ in gh.posts if p == f"/repos/{REPO}/issues"]), 1)

    def test_lowest_fixed_issue_wins_when_two_fixes_touch_one_file(self):
        # Fixes #158.
        fix12, fix7 = "f" * 40, "e" * 40
        compare = promoted(messages=("fix: a\n\nFixes #12", "fix: b\n\nFixes #7"))
        compare["commits"][0]["sha"], compare["commits"][1]["sha"] = fix12, fix7
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/compare/main...{FIT}": compare,
            f"/repos/{REPO}/issues/12": {"number": 12, "labels": [{"name": "fitment"}]},
            f"/repos/{REPO}/issues/7": {"number": 7, "labels": [{"name": "fitment"}]},
            f"/repos/{REPO}/commits/{fix12}": {"files": [{"filename": "src/tool.py"}]},
            f"/repos/{REPO}/commits/{fix7}": {"files": [{"filename": "src/tool.py"}]},
            f"/repos/{REPO}/issues/7/comments": [],
        }))
        self.make(gh, reviewer([finding(severity="minor")])[0]).run()
        self.assertEqual([p for p, _ in gh.posts if p.endswith("/comments")], [f"/repos/{REPO}/issues/7/comments"])

    def test_failed_lookups_file_a_new_issue(self):
        # Fixes #158: a lookup that fails only means the old behaviour.
        for broken in ("issues/12", "commits/" + "f" * 40):
            with self.subTest(broken=broken):
                gh = self._fix_routes()
                gh.routes[f"/repos/{REPO}/{broken}"] = fc.GitHubError(500, "boom")
                self.assertEqual(self.make(gh, reviewer([finding(severity="minor")])[0]).run(), 0)
                self.assertFalse([p for p, _ in gh.posts if p.endswith("/issues/12/comments")])
                self.assertEqual(len([p for p, _ in gh.posts if p == f"/repos/{REPO}/issues"]), 1)

    def test_dry_run_posts_no_follow_up(self):
        gh = self._fix_routes()
        self.make(gh, reviewer([finding(severity="minor")])[0], dry_run=True).run()
        self.assertEqual(gh.posts, [])

    def test_follow_up_routing_survives_a_filing_retry(self):
        state = {"repos": {REPO: {"reviewed": FIT, "pending_compare": "u", "pending_followups": {"src/tool.py": 12},
                                  "pending_findings": [finding(severity="minor")]}}, "posted": {}}
        gh = self._fix_routes()
        cycle = self.make(gh, reviewer()[0], state=state)
        cycle.run()
        self.assertEqual(len([p for p, _ in gh.posts if p == f"/repos/{REPO}/issues/12/comments"]), 1)
        self.assertNotIn("pending_followups", cycle.state["repos"][REPO])

    def test_bot_author_is_not_assigned(self):
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/compare/main...{FIT}": promoted(),
            f"/repos/{REPO}/commits": [{"author": {"login": "github-actions[bot]"}}],
        }))
        self.make(gh, reviewer([finding(severity="minor")])[0]).run()
        issue = next(b for p, b in gh.posts if p == f"/repos/{REPO}/issues")
        self.assertNotIn("assignees", issue)
        self.assertIn("the owner", issue["body"])

    def test_unassignable_author_falls_back_to_the_owner_without_a_mention(self):
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/compare/main...{FIT}": promoted(),
            f"/repos/{REPO}/commits": [{"author": {"login": "claude"}}],
        }))
        cycle = self.make(gh, reviewer([finding(severity="minor")])[0])
        self.assertEqual(cycle.run(), 0, cycle.errors)
        issue = next(b for p, b in gh.posts if p == f"/repos/{REPO}/issues")
        self.assertEqual(issue["assignees"], ["dlworrell"])
        self.assertNotIn("@claude", issue["body"])
        self.assertIn("`claude` last changed this file but cannot be assigned", issue["body"])

    def test_review_that_cannot_run_holds_the_gate_and_is_retried(self):
        gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/main...{FIT}": promoted()}))
        review, model = reviewer(key=None)
        cycle = self.make(gh, review)
        cycle.run()
        gate = self.checks(gh, "fitment")[0]
        self.assertEqual(gate["conclusion"], "failure")
        self.assertIn("could not run", gate["output"]["summary"])
        self.assertNotIn("reviewed", cycle.state["repos"][REPO])
        self.assertEqual(model.requests, [])

    def test_unconfigured_reviewer_never_uses_up_attempts(self):
        # Fixes #103: without a key nothing is paid, so the cycle keeps retrying past MAX_REVIEW_ATTEMPTS.
        state = {"repos": {}, "posted": {}}
        for _ in range(fc.MAX_REVIEW_ATTEMPTS + 2):
            state["posted"] = {}  # repost the gate each round so its text can be checked
            gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/main...{FIT}": promoted()}))
            review, model = reviewer(key=None)
            self.make(gh, review, state=state).run()
            repo_state = state["repos"][REPO]
            self.assertNotIn("review_attempts", repo_state)
            self.assertNotIn("review_error_head", repo_state)
            summary = self.checks(gh, "fitment")[0]["output"]["summary"]
            self.assertIn("retried on the next cycle", summary)
            self.assertNotIn("after", summary.split("could not run", 1)[1][:20])
            self.assertEqual(model.requests, [])

    def test_failed_reviews_stop_paying_after_the_attempt_limit(self):
        state = {"repos": {}, "posted": {}}
        requests = 0
        for attempt in range(fc.MAX_REVIEW_ATTEMPTS + 2):
            gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/main...{FIT}": promoted()}))
            review, model = reviewer(responder=lambda _r: FakeResponse("not json"))
            cycle = self.make(gh, review, state=state)
            cycle.run()
            requests += len(model.requests)
            if attempt == 0:
                self.assertEqual(self.checks(gh, "fitment")[0]["conclusion"], "failure")
        self.assertEqual(requests, fc.MAX_REVIEW_ATTEMPTS)
        self.assertIn(f"not retried: {fc.MAX_REVIEW_ATTEMPTS} failed attempts", fc.render_summary(cycle))
        self.assertNotIn("reviewed", state["repos"][REPO])  # the gate still holds

    def test_a_new_fitment_head_resets_the_attempt_limit(self):
        state = {"repos": {REPO: {"review_error_head": "0" * 40, "review_attempts": fc.MAX_REVIEW_ATTEMPTS,
                                  "review_error": "x"}}, "posted": {}}
        gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/main...{FIT}": promoted()}))
        review, model = reviewer()
        cycle = self.make(gh, review, state=state)
        self.assertEqual(cycle.run(), 0, cycle.errors)
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(state["repos"][REPO]["reviewed"], FIT)
        self.assertNotIn("review_attempts", state["repos"][REPO])

    def test_findings_from_a_paid_review_are_refiled_without_reviewing_again(self):
        state = {"repos": {}, "posted": {}}
        gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/main...{FIT}": promoted()}))
        original_post = gh.post

        def failing_post(path, body):
            if path == f"/repos/{REPO}/issues":
                raise fc.GitHubError(422, "Validation Failed")
            return original_post(path, body)
        gh.post = failing_post
        review, model = reviewer([finding(severity="minor")])
        cycle = self.make(gh, review, state=state)
        self.assertEqual(cycle.run(), 1)
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(state["repos"][REPO]["reviewed"], FIT)
        self.assertEqual(len(state["repos"][REPO]["pending_findings"]), 1)

        gh2 = FakeGitHub(routes(**{f"/repos/{REPO}/compare/main...{FIT}": promoted()}))
        review2, model2 = reviewer([finding(severity="minor")])
        cycle2 = self.make(gh2, review2, state=state)
        self.assertEqual(cycle2.run(), 0, cycle2.errors)
        self.assertEqual(model2.requests, [])  # filed from the stored findings
        self.assertEqual(len([p for p, _ in gh2.posts if p == f"/repos/{REPO}/issues"]), 1)
        self.assertNotIn("pending_findings", state["repos"][REPO])

    def test_a_run_stopped_while_filing_keeps_the_paid_review(self):
        # Regression, 2026-12-26: state was saved only at the end, so a run stopped at the job's
        # time limit lost every review, and the next run paid for them and filed them again.
        gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/main...{FIT}": promoted()}))
        gh.post = mock.Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            self.make(gh, reviewer([finding()])[0]).run()
        saved = json.loads((Path(self.tmp.name) / "fitment-state.json").read_text())["repos"][REPO]
        self.assertEqual(saved["reviewed"], FIT)
        self.assertEqual(len(saved["pending_findings"]), 1)

    def test_a_run_stopped_in_one_repository_keeps_the_ones_before_it(self):
        other = "dlworrell/other"
        gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/main...{FIT}": promoted(),
                                  "/installation/repositories": {"repositories": [{"full_name": REPO},
                                                                                  {"full_name": other}]}}))
        cycle = self.make(gh, reviewer([finding()])[0])
        cycle.config = fc.Config("dlworrell/AEMS", "m", "medium", (REPO, other))
        one = cycle.cycle_repository
        cycle.cycle_repository = lambda name: one(name) if name == REPO else (_ for _ in ()).throw(KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            cycle.run()
        saved = json.loads((Path(self.tmp.name) / "fitment-state.json").read_text())["repos"][REPO]
        self.assertEqual(saved, {"reviewed": FIT})

    def test_stored_findings_are_filed_after_fitment_moves(self):
        old = "1" * 40
        stored = finding(title="Stored finding from the old head")
        state = {"repos": {REPO: {"reviewed": old, "pending_findings": [stored],
                                  "pending_compare": f"https://github.com/{REPO}/compare/main...{old}"}},
                 "posted": {}}
        gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/{old}...{FIT}": promoted()}))
        review, model = reviewer([finding(severity="minor", title="New finding on the new head")])
        cycle = self.make(gh, review, state=state)
        cycle.run()
        filed = [b for p, b in gh.posts if p == f"/repos/{REPO}/issues"]
        self.assertEqual(sorted(b["title"] for b in filed),
                         sorted([fc.issue_title(fc.ReviewFinding(**stored)),
                                 fc.issue_title(fc.ReviewFinding(**finding(severity="minor",
                                                                           title="New finding on the new head")))]))
        self.assertIn(old[:12], next(b["body"] for b in filed if "Stored finding" in b["title"]))
        self.assertEqual(len(model.requests), 1)  # only the new range is reviewed
        self.assertEqual(state["repos"][REPO]["reviewed"], FIT)
        self.assertNotIn("pending_findings", state["repos"][REPO])

    def test_refusal_and_malformed_reviews_hold_the_gate(self):
        for responder in (lambda _r: FakeResponse("{}", stop_reason="refusal"),
                          lambda _r: FakeResponse("not json")):
            with self.subTest():
                gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/main...{FIT}": promoted()}))
                self.make(gh, reviewer(responder=responder)[0]).run()
                self.assertEqual(self.checks(gh, "fitment")[0]["conclusion"], "failure")

    def test_clean_fitment_opens_the_release_candidate(self):
        gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/main...fitment": promoted()}))
        cycle = self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}})
        self.assertEqual(cycle.run(), 0, cycle.errors)
        self.assertEqual(self.checks(gh, "fitment")[0]["conclusion"], "success")
        pulls = [b for p, b in gh.posts if p == f"/repos/{REPO}/pulls"]
        self.assertEqual([(b["head"], b["base"]) for b in pulls], [("fitment", "main")])
        self.assertIn("ADR: Catylist ADR-0013", pulls[0]["body"])
        self.assertIn("never approves or merges", pulls[0]["body"])
        self.assertFalse(gh.patches)

    def test_failing_ci_on_fitment_blocks_release(self):
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/compare/main...fitment": promoted(),
            f"/repos/{REPO}/commits/{FIT}/check-runs": {"check_runs": [
                {"name": "Test", "status": "completed", "conclusion": "failure"}]},
        }))
        self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}}).run()
        self.assertEqual(self.checks(gh, "fitment")[0]["conclusion"], "failure")
        self.assertFalse([b for p, b in gh.posts if p == f"/repos/{REPO}/pulls"])

    def test_incomplete_code_scanning_holds_the_release_but_not_the_promotion(self):
        partial = {"check_runs": [*green()["check_runs"], {
            "name": "CodeQL", "status": "completed", "conclusion": "neutral",
            "app": {"slug": "github-advanced-security"}, "output": {"title": "6 configurations not found"}}]}
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/compare/main...fitment": promoted(),
            f"/repos/{REPO}/compare/fitment...dev-daily": {"ahead_by": 3},
            f"/repos/{REPO}/commits/{FIT}/check-runs": partial,
            f"/repos/{REPO}/commits/{DAILY}/check-runs": partial,
        }))
        self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}}).run()
        gate = self.checks(gh, "fitment")[0]
        self.assertEqual(gate["conclusion"], "failure")
        self.assertIn("Code scanning is incomplete", gate["output"]["summary"])
        pulls = [(b["head"], b["base"]) for p, b in gh.posts if p == f"/repos/{REPO}/pulls"]
        self.assertEqual(pulls, [("dev-daily", "fitment")])

    def test_green_dev_daily_ahead_is_promoted_once(self):
        gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/fitment...dev-daily": {"ahead_by": 3}}))
        self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}}).run()
        pulls = [(b["head"], b["base"]) for p, b in gh.posts if p == f"/repos/{REPO}/pulls"]
        self.assertEqual(pulls, [("dev-daily", "fitment")])
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/compare/fitment...dev-daily": {"ahead_by": 3},
            f"/repos/{REPO}/pulls?state=open&head=dlworrell:dev-daily&base=fitment&per_page=10": [{"number": 9}],
        }))
        self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}}).run()
        self.assertFalse([b for p, b in gh.posts if p == f"/repos/{REPO}/pulls"])

    def test_unprotected_head_branch_is_never_promoted(self):
        # Regression: atarix #86 merged dev-daily into fitment before
        # protect-integration-branches applied; delete-on-merge removed
        # dev-daily and GitHub retargeted atarix #83 to fitment.
        for branch, extra in (("dev-daily", {f"/repos/{REPO}/compare/fitment...dev-daily": {"ahead_by": 2}}),
                              ("fitment", {f"/repos/{REPO}/compare/main...fitment": promoted()})):
            with self.subTest(branch=branch):
                gh = FakeGitHub(routes(**extra, **{f"/repos/{REPO}/rules/branches/{branch}": []}))
                cycle = self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}})
                self.assertEqual(cycle.run(), 1)
                self.assertFalse([b for p, b in gh.posts if p == f"/repos/{REPO}/pulls"])
                # inspect_branches (the shared preflight in cycle_repository)
                # is the single retention check: it reads every page of
                # effective rules before any write. Bind the diagnostic to the
                # affected branch and retain the no-side-effects check.
                self.assertIn(f"{branch}: no active deletion rule", cycle.errors[0])
                self.assertEqual((gh.posts, gh.patches, gh.puts), ([], [], []))

    def test_red_dev_daily_is_not_promoted(self):
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/compare/fitment...dev-daily": {"ahead_by": 3},
            f"/repos/{REPO}/commits/{DAILY}/check-runs": {"check_runs": [
                {"name": "Test", "status": "completed", "conclusion": "failure"}]},
        }))
        self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}}).run()
        self.assertFalse([b for p, b in gh.posts if p == f"/repos/{REPO}/pulls" and b["base"] == "fitment"])

    def test_fix_reaching_fitment_closes_its_issue(self):
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/issues?state=open&labels=fitment&per_page=100": [
                {"number": 12, "body": "", "labels": [{"name": "fitment"}, {"name": "major"}]}],
            f"/repos/{REPO}/compare/main...fitment": promoted(messages=("fix(tool): test --strict\n\nFixes #12",)),
        }))
        self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}}).run()
        self.assertIn((f"/repos/{REPO}/issues/12", {"state": "closed", "state_reason": "completed"}), gh.patches)
        self.assertTrue(any(p == f"/repos/{REPO}/issues/12/comments" for p, _ in gh.posts))

    def test_failing_check_on_the_second_page_fails_the_gate(self):
        runs = green(*[f"Test {n}" for n in range(100)])["check_runs"] + [
            {"name": "Late", "status": "completed", "conclusion": "failure"}]
        gh = PagedChecksGitHub(routes(**{f"/repos/{REPO}/compare/main...fitment": promoted()}), {FIT: runs})
        self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}}).run()
        self.assertIn((FIT, 2), gh.pages)
        gate = self.checks(gh, fc.CHECK_FITMENT)
        self.assertEqual([b["conclusion"] for b in gate], ["failure"])
        self.assertIn("Late", json.dumps(gate[0]["output"]))

    def test_pending_check_on_the_second_page_holds_the_promotion(self):
        runs = green(*[f"Test {n}" for n in range(100)])["check_runs"] + [
            {"name": "Late", "status": "in_progress", "conclusion": None}]
        gh = PagedChecksGitHub(routes(**{f"/repos/{REPO}/compare/fitment...dev-daily": {"ahead_by": 1}}),
                               {DAILY: runs})
        cycle = self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}})
        cycle.run()
        self.assertIn((DAILY, 2), gh.pages)
        self.assertFalse([b for p, b in gh.posts if p == f"/repos/{REPO}/pulls" and b["base"] == "fitment"])
        self.assertTrue(any(a == "promotion" and "not promoted" in d for _, a, d in cycle.summary), cycle.summary)

    def test_every_issue_in_a_closing_list_closes(self):
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/issues?state=open&labels=fitment&per_page=100": [
                {"number": n, "body": "", "labels": [{"name": "fitment"}, {"name": "minor"}]} for n in (12, 13, 14)],
            f"/repos/{REPO}/compare/main...fitment": promoted(messages=("docs: fix three findings\n\nFixes #12, #13 and #14",)),
        }))
        self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}}).run()
        closed = sorted(int(p.rsplit("/", 1)[1]) for p, b in gh.patches if b.get("state") == "closed")
        self.assertEqual(closed, [12, 13, 14])

    def test_fix_released_before_a_cycle_saw_it_still_closes(self):
        # The owner merged the promotion and the release candidate between two cycles, so the
        # fix is on main and no longer in main...fitment. fitment's history still has it.
        created = "2026-11-20T10:00:00Z"
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/issues?state=open&labels=fitment&per_page=100": [
                {"number": 12, "created_at": created, "body": "", "labels": [{"name": "fitment"}, {"name": "minor"}]},
                {"number": 15, "created_at": "2026-11-25T10:00:00Z", "body": "",
                 "labels": [{"name": "fitment"}, {"name": "minor"}]}],
            f"/repos/{REPO}/commits?sha=fitment&since={created}&per_page=100": [
                {"sha": "d" * 40, "commit": {"message": "fix(tool): document --strict\n\nFixes #12"}},
                {"sha": "e" * 40, "commit": {"message": "Merge pull request #9 from dlworrell/dev-daily"}}],
        }))
        cycle = self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}})
        cycle.run()
        self.assertEqual([p for p, b in gh.patches if b.get("state") == "closed"], [f"/repos/{REPO}/issues/12"])
        comments = [b["body"] for p, b in gh.posts if p == f"/repos/{REPO}/issues/12/comments"]
        self.assertEqual(len(comments), 1)
        self.assertIn("released to `main`", comments[0])
        self.assertEqual(cycle.open_findings[REPO], (1, "2026-11-25T10:00:00Z"))

    def test_a_fix_in_both_sources_is_closed_once(self):
        created = "2026-11-20T10:00:00Z"
        fix = {"sha": "c" * 40, "commit": {"message": "fix: x\n\nFixes #12"}}
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/issues?state=open&labels=fitment&per_page=100": [
                {"number": 12, "created_at": created, "body": "", "labels": [{"name": "fitment"}, {"name": "minor"}]}],
            f"/repos/{REPO}/compare/main...fitment": {**promoted(), "commits": [fix]},
            f"/repos/{REPO}/commits?sha=fitment&since={created}&per_page=100": [fix],
        }))
        self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}}).run()
        comments = [b["body"] for p, b in gh.posts if p == f"/repos/{REPO}/issues/12/comments"]
        self.assertEqual(len(comments), 1)
        self.assertIn("The next fitment review covers it", comments[0])

    def test_dry_run_reports_closures_without_writing(self):
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/issues?state=open&labels=fitment&per_page=100": [
                {"number": 12, "body": "", "labels": [{"name": "fitment"}, {"name": "minor"}]}],
            f"/repos/{REPO}/compare/main...fitment": promoted(messages=("fix: x\n\nFixes #12",)),
        }))
        cycle = self.make(gh, dry_run=True, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}})
        cycle.run()
        self.assertFalse([p for p, _ in gh.patches if p.endswith("/issues/12")])
        self.assertIn((REPO, "close", f"#12: fix reached fitment in {'c' * 12}"), cycle.summary)

    def test_summary_lists_open_fitment_issues_and_marks_stale_ones(self):
        old, recent = "2026-10-01T00:00:00Z", NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/issues?state=open&labels=fitment&per_page=100": [
                {"number": 3, "created_at": recent, "body": "", "labels": [{"name": "fitment"}, {"name": "minor"}]},
                {"number": 2, "created_at": old, "body": "", "labels": [{"name": "fitment"}, {"name": "minor"}]}],
            f"/repos/{REPO}/commits?sha=fitment&since={old}&per_page=100": [],
        }))
        cycle = self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}})
        cycle.run()
        summary = fc.render_summary(cycle)
        self.assertIn("## Open fitment issues", summary)
        age = fc.issue_age_days(old, NOW)
        self.assertIn(f"| {REPO} | 2 | 2026-10-01 | {age} (stale) |", summary)
        quiet = FakeGitHub(routes())
        cycle = self.make(quiet, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}})
        cycle.run()
        self.assertNotIn("## Open fitment issues", fc.render_summary(cycle))

    def test_source_check_on_promotion_pull_requests(self):
        def pr(number, head):
            return promotion(number, head, "main" if number == 4 else "fitment", str(number) * 40)
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/pulls?state=open&base=fitment&per_page=100": [pr(1, "dev-daily"), pr(2, "fix/3-x")],
            f"/repos/{REPO}/pulls?state=open&base=main&per_page=100": [pr(4, "feat/y")],
            **{f"/repos/{REPO}/pulls/{n}": pr(n, h) for n, h in ((1, "dev-daily"), (2, "fix/3-x"), (4, "feat/y"))},
        }))
        self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}}).run()
        source = {b["head_sha"][0]: b["conclusion"] for b in self.checks(gh, "fitment/source")}
        self.assertEqual(source, {"1": "success", "2": "failure", "4": "failure"})

    def test_new_promotions_get_source_checks_in_their_creation_cycle(self):
        gh = PromotionGitHub()
        state = {"repos": {REPO: {"reviewed": FIT}}, "posted": {}}
        cycle = self.make(gh, state=state)
        self.assertEqual(cycle.run(), 0, cycle.errors)
        self.assertEqual([(b["head_sha"], b["conclusion"]) for b in self.checks(gh, fc.CHECK_SOURCE)],
                         [(DAILY, "success"), (FIT, "success")])
        # Each check names its own pull request: #100 is dev-daily -> fitment, #101 fitment -> main.
        summaries = {b["head_sha"]: b["output"]["summary"] for b in self.checks(gh, fc.CHECK_SOURCE)}
        self.assertTrue(summaries[DAILY].startswith("Pull request #100: dev-daily → fitment."), summaries[DAILY])
        self.assertTrue(summaries[FIT].startswith("Pull request #101: fitment → main."), summaries[FIT])
        self.assertEqual(len(gh.created), 2)
        second = self.make(gh, state=state)
        self.assertEqual(second.run(), 0, second.errors)
        self.assertEqual(len(self.checks(gh, fc.CHECK_SOURCE)), 2)
        self.assertEqual(len(gh.created), 2)

    def test_changed_head_is_held_then_rechecked_on_the_current_pr_head(self):
        moved = "a" * 40
        for head in ("dev-daily", "fitment"):
            with self.subTest(head=head):
                def live(pr):
                    return {**pr, "head": {**pr["head"], "sha": moved}} if pr["head"]["ref"] == head else pr
                gh = PromotionGitHub(live=live)
                state = {"repos": {REPO: {"reviewed": FIT}}, "posted": {}}
                cycle = self.make(gh, state=state)
                self.assertEqual(cycle.run(), 1)
                self.assertIn("changed", cycle.errors[0])
                self.assertFalse(any(b["head_sha"] in (moved, DAILY if head == "dev-daily" else FIT)
                                     for b in self.checks(gh, fc.CHECK_SOURCE)))
                second = self.make(gh, state=state)
                self.assertEqual(second.run(), 0, second.errors)
                self.assertIn(moved, [b["head_sha"] for b in self.checks(gh, fc.CHECK_SOURCE)])

    def test_creation_failure_or_unverifiable_response_never_posts_source_success(self):
        for kwargs in ({"create_error": fc.GitHubError(422, "creation rejected")},
                       {"created_override": {"head": {"ref": "dev-daily"}}},
                       {"live": lambda pr: {**pr, "state": "closed"}},
                       {"live": lambda pr: {**pr, "base": {**pr["base"], "ref": "main"}}},
                       {"live": lambda pr: {**pr, "head": {**pr["head"], "repo": None}}}):
            with self.subTest(kwargs=kwargs):
                gh = PromotionGitHub(**kwargs)
                cycle = self.make(gh)
                self.assertEqual(cycle.run(), 1)
                self.assertFalse(self.checks(gh, fc.CHECK_SOURCE))

    def test_dry_run_plans_both_promotions_without_source_writes(self):
        gh = PromotionGitHub()
        cycle = self.make(gh, dry_run=True)
        self.assertEqual(cycle.run(), 0, cycle.errors)
        self.assertEqual(sum(a == "pull request" for _, a, _ in cycle.summary), 2)
        self.assertEqual((gh.posts, gh.patches, gh.puts), ([], [], []))

    def test_unchanged_checks_are_not_reposted(self):
        state = {"repos": {REPO: {"reviewed": FIT}}, "posted": {}}
        gh = FakeGitHub(routes())
        self.make(gh, state=state).run()
        first = len(self.checks(gh, "fitment"))
        self.make(gh, state=state).run()
        self.assertEqual(len(self.checks(gh, "fitment")), first)

    def test_dry_run_writes_nothing(self):
        gh = FakeGitHub(routes(**{
            f"/repos/{REPO}/compare/main...{FIT}": promoted(),
            f"/repos/{REPO}/compare/fitment...dev-daily": {"ahead_by": 2},
        }))
        cycle = self.make(gh, reviewer([finding()])[0], dry_run=True)
        cycle.run()
        self.assertEqual((gh.posts, gh.patches, gh.puts), ([], [], []))
        self.assertTrue(any(action == "issue" for _, action, _ in cycle.summary))
        self.assertTrue((Path(self.tmp.name) / "fitment-state.json").exists())

    def test_never_approves_merges_or_pushes(self):
        gh = FakeGitHub(routes(**{f"/repos/{REPO}/compare/main...fitment": promoted(),
                                  f"/repos/{REPO}/compare/fitment...dev-daily": {"ahead_by": 1}}))
        self.make(gh, state={"repos": {REPO: {"reviewed": FIT}}, "posted": {}}).run()
        for path, _ in gh.posts + gh.puts + gh.patches:
            self.assertNotRegex(path, r"/reviews|/merge|/git/refs|/contents/")


class StateStoreTests(unittest.TestCase):
    def test_save_creates_the_ledger_branch_when_missing(self):
        # Regression: the first scheduled cycle ran before any ring-0 sweep had
        # created ring0/ledger, and the state write failed with 404.
        gh = FakeGitHub({
            "/repos/dlworrell/AEMS/git/ref/heads/ring0/ledger": fc.GitHubError(404, "Not Found"),
            "/repos/dlworrell/AEMS": {"default_branch": "main"},
            "/repos/dlworrell/AEMS/git/ref/heads/main": {"object": {"sha": MAIN}},
        })
        with tempfile.TemporaryDirectory() as tmp:
            store = fc.StateStore(gh, "dlworrell/AEMS", False, Path(tmp))
            store.save({"schema": fc.STATE_SCHEMA, "repos": {}, "posted": {}}, NOW)
        self.assertEqual(gh.posts, [("/repos/dlworrell/AEMS/git/refs",
                                     {"ref": "refs/heads/ring0/ledger", "sha": MAIN})])
        self.assertEqual(gh.puts[0][1]["branch"], "ring0/ledger")

    def test_save_leaves_an_existing_ledger_branch_alone(self):
        gh = FakeGitHub({"/repos/dlworrell/AEMS/git/ref/heads/ring0/ledger": {"object": {"sha": MAIN}}})
        with tempfile.TemporaryDirectory() as tmp:
            fc.StateStore(gh, "dlworrell/AEMS", False, Path(tmp)).save({"repos": {}, "posted": {}}, NOW)
        self.assertEqual(gh.posts, [])
        self.assertEqual(len(gh.puts), 1)

    def test_a_run_can_save_several_times_and_skips_an_unchanged_state(self):
        gh = FakeGitHub({"/repos/dlworrell/AEMS/git/ref/heads/ring0/ledger": {"object": {"sha": MAIN}}})
        gh.put = lambda path, body: (gh.puts.append((path, body)),
                                     {"content": {"sha": f"blob{len(gh.puts)}"}})[1]
        state = {"repos": {}, "posted": {}}
        with tempfile.TemporaryDirectory() as tmp:
            store = fc.StateStore(gh, "dlworrell/AEMS", False, Path(tmp))
            store.save(state, NOW)
            store.save(state, NOW)
            self.assertEqual(len(gh.puts), 1)
            state["repos"][REPO] = {"reviewed": FIT}
            store.save(state, NOW)
        # The second write names the blob from the first, or GitHub would refuse it.
        self.assertEqual([body.get("sha") for _, body in gh.puts], [None, "blob1"])


if __name__ == "__main__":
    unittest.main()
