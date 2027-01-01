import datetime as dt
import importlib.util
import io
from http.client import RemoteDisconnected
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("pipeline_board", ROOT / "scripts/pipeline_board.py")
pb = importlib.util.module_from_spec(spec)
sys.modules["pipeline_board"] = pb
spec.loader.exec_module(pb)

NOW = dt.datetime(2026, 11, 1, 19, 0, tzinfo=dt.timezone.utc)
REPO = "dlworrell/demo"
HEAD = "a" * 40


def check(name, *, app=pb.RING0_APP_ID, sha=HEAD, conclusion="success", summary="", run_id=51):
    return {"name": name, "head_sha": sha, "app": {"id": app}, "id": run_id,
            "status": "completed", "conclusion": conclusion, "output": {"summary": summary}}


def pull(number, base, head, merged=None, sha=None, title="t", user="dlworrell"):
    return {"number": number, "title": f"{title} {number}", "html_url": f"https://github.com/{REPO}/pull/{number}",
            "base": {"ref": base}, "head": {"ref": head}, "user": {"login": user}, "draft": False,
            "merged_at": merged, "merge_commit_sha": sha}


class FakeGitHub:
    """Commit graph: a topic merged into dev-daily (t1) promoted (p1) and released (r1); t2 only on fitment."""

    def __init__(self, contains=None, branches=True, open_pulls=None, fail=None, mergeable="clean",
                 promotions=None, candidates=None, checks=None, detail=None):
        self.contains = contains if contains is not None else {
            ("t1", "fitment"), ("t1", "main"), ("t1", "v1.0.0"), ("t1", "p1"), ("t1", "r1"),
            ("t2", "fitment"), ("t2", "p2")}
        self.branches = branches
        self.open_pulls = open_pulls if open_pulls is not None else [
            pull(9, "dev-daily", "feature"), pull(8, "main", "fitment"),
            pull(7, "main", "dependabot/pip/x", user="dependabot[bot]")]
        self.fail = fail            # path fragment whose GET raises GitHubError(500)
        self.mergeable = mergeable
        self.detail = detail or {}  # overrides for GET /pulls/N (draft, head)
        self.checks = checks if checks is not None else [check("fitment/source"), check("fitment")]
        self.promotions = promotions if promotions is not None else [
            pull(4, "fitment", "dev-daily", "2026-10-30T06:00:00Z", "p1"),
            pull(6, "fitment", "dev-daily", "2026-10-31T06:00:00Z", "p2")]
        self.candidates = candidates if candidates is not None else [
            pull(5, "main", "fitment", "2026-10-30T12:00:00Z", "r1")]
        self.posts, self.patches = [], []
        self.issues = []
        self.security = []
        self.statuses = []

    def get(self, path):
        if self.fail and self.fail in path:
            raise pb.GitHubError(500, "Server Error")
        if path == f"/repos/{REPO}":
            return {"default_branch": "main"}
        if "/branches/" in path:
            if not self.branches:
                raise pb.GitHubError(404, "Branch not found")
            return {"commit": {"sha": HEAD}}
        if "/compare/" in path:
            base, head = path.rsplit("/compare/", 1)[1].split("...")
            if base == "fitment" and head == "dev-daily":
                return {"ahead_by": 0}
            if base == "main" and head == "fitment":
                return {"ahead_by": 2}
            return {"status": "ahead" if (base, head) in self.contains else "diverged"}
        if path.startswith(f"/repos/{REPO}/pulls/"):
            return {"mergeable_state": self.mergeable, "head": {"sha": HEAD}, "draft": False, **self.detail}
        if "/check-runs?" in path:
            return {"check_runs": self.checks}
        if "/statuses?" in path:
            return self.statuses
        raise AssertionError(path)

    def get_all(self, path, limit=1000):
        if "pulls?state=open" in path:
            return self.open_pulls
        if "pulls?state=closed&base=dev-daily" in path:
            return [pull(1, "dev-daily", "fix/1", "2026-10-30T00:00:00Z", "t1"),
                    pull(2, "dev-daily", "fix/2", "2026-10-31T00:00:00Z", "t2"),
                    pull(3, "dev-daily", "old", "2026-09-01T00:00:00Z", "t0")]
        if "pulls?state=closed&base=fitment" in path:
            return self.promotions
        if "pulls?state=closed&base=main" in path:
            return self.candidates
        if "/releases" in path:
            return [{"tag_name": "v1.0.0"}]
        if f"labels={pb.SECURITY_LABEL}&" in path:
            return self.security
        if "/issues?" in path:
            return self.issues
        raise AssertionError(path)

    def post(self, path, body):
        self.posts.append((path, body))
        return {"number": 50}

    def patch(self, path, body):
        self.patches.append((path, body))
        return {}


class BoardRecoveryTests(unittest.TestCase):
    second = "dlworrell/second"

    def run_board(self, gh, *, dry_run=False):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "fitment.json"
            config.write_text(json.dumps({"schema": pb.CONFIG_SCHEMA, "repositories": [REPO, self.second]}))
            argv = ["--config", str(config)] + (["--dry-run"] if dry_run else [])
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = pb.main(argv, reader=gh, writer=gh, now=NOW)
            return code, out.getvalue(), err.getvalue()

    def test_current_actions_are_gathered_before_history_and_survive_its_deadline(self):
        second = self.second
        timer = [0.0]
        events = []

        class SlowHistory(FakeGitHub):
            def get(self, path):
                if path in (f"/repos/{REPO}", f"/repos/{second}"):
                    events.append(("current", path))
                return super().get(path.replace(second, REPO))

            def get_all(self, path, limit=1000):
                if "state=closed" in path:
                    events.append(("history", path))
                    timer[0] = 481.0
                return super().get_all(path, limit)

        gh = SlowHistory()
        with patch("time.monotonic", side_effect=lambda: timer[0]):
            code, out, err = self.run_board(gh, dry_run=True)
        self.assertEqual(code, 0, err)
        self.assertEqual(events[:2], [("current", f"/repos/{REPO}"), ("current", f"/repos/{second}")])
        self.assertEqual(sum(kind == "history" for kind, _ in events), 1)
        self.assertIn("Recent history incomplete", out)
        self.assertIn(f"| {second} |", out)
        self.assertIn(f"**{second}** release candidate", out)
        self.assertNotIn("Nothing reached main recently", out)
        self.assertEqual((gh.posts, gh.patches), ([], []))

    def test_current_deadline_never_replaces_the_published_board(self):
        second, timer = self.second, [0.0]

        class SlowCurrent(FakeGitHub):
            def get(self, path):
                if path == f"/repos/{second}":
                    timer[0] = 361.0
                return super().get(path.replace(second, REPO))

        gh = SlowCurrent()
        with patch("time.monotonic", side_effect=lambda: timer[0]):
            code, _, err = self.run_board(gh)
        self.assertEqual(code, 2)
        self.assertIn("current status budget exhausted", err)
        self.assertEqual((gh.posts, gh.patches), ([], []))

    def test_transport_failure_in_one_repository_is_not_a_clean_bill_or_a_board_abort(self):
        second = self.second

        class Disconnected(FakeGitHub):
            def get(self, path):
                if path == f"/repos/{REPO}/branches/fitment":
                    raise RemoteDisconnected("Remote end closed connection without response")
                return super().get(path.replace(second, REPO))

        gh = Disconnected()
        code, out, err = self.run_board(gh, dry_run=True)
        self.assertEqual(code, 0, err)
        self.assertIn(f"| {REPO} | ⚠️ unreadable (", out)
        self.assertIn("Current status could not be verified", out)
        self.assertIn(f"**{second}** release candidate", out)
        self.assertEqual((gh.posts, gh.patches), ([], []))

    def test_branch_lookup_distinguishes_missing_from_unreadable(self):
        second = self.second
        missing = "dev-daily or fitment branch missing"

        class BranchLookupError(FakeGitHub):
            def __init__(self, branch, status):
                super().__init__()
                self.branch = branch
                self.status = status

            def get(self, path):
                if path == f"/repos/{REPO}/branches/{self.branch}":
                    raise pb.GitHubError(self.status, "Branch lookup failed")
                return super().get(path.replace(second, REPO))

        for branch in ("dev-daily", "fitment"):
            for status in (404, 403, 500):
                with self.subTest(branch=branch, status=status):
                    gh = BranchLookupError(branch, status)
                    code, out, err = self.run_board(gh, dry_run=True)
                    self.assertEqual(code, 0, err)
                    if status == 404:
                        self.assertIn(f"| {REPO} | ⚠️ {missing}", out)
                        self.assertNotIn(f"| {REPO} | ⚠️ unreadable (", out)
                    else:
                        self.assertIn(f"| {REPO} | ⚠️ unreadable (", out)
                        self.assertNotIn(missing, out)
                    self.assertIn(f"**{second}** release candidate", out)
                    self.assertEqual((gh.posts, gh.patches), ([], []))

    def test_publish_error_is_distinct_and_does_not_retry_the_write(self):
        second = self.second

        class DisconnectedWriter(FakeGitHub):
            def get(self, path):
                return super().get(path.replace(second, REPO))

            def post(self, path, body):
                super().post(path, body)
                raise RemoteDisconnected("Remote end closed connection without response")

        gh = DisconnectedWriter()
        code, _, err = self.run_board(gh)
        self.assertEqual(code, 2)
        self.assertIn("publish board:", err)
        self.assertEqual(len(gh.posts), 1)
        self.assertEqual(gh.patches, [])

    def test_no_readable_repositories_leaves_existing_board_intact(self):
        gh = FakeGitHub(fail="/repos/")
        code, _, err = self.run_board(gh)
        self.assertEqual(code, 2)
        self.assertIn("no current repository status could be verified", err)
        self.assertEqual((gh.posts, gh.patches), ([], []))


class PipelineBoardTests(unittest.TestCase):
    def test_stages_and_nested_carriers(self):
        status = pb.inspect(FakeGitHub(), REPO, NOW)
        self.assertEqual(status.waiting_candidate, 2)
        self.assertEqual([p["number"] for p in status.open_topic], [9])
        self.assertEqual([p["number"] for p in status.open_candidate], [8])
        self.assertEqual([p["number"] for p in status.stray], [7])
        self.assertIn("ready to merge; owner action", status.open_candidate[0]["gate_status"])
        changes = {c.number: c for c in status.changes}
        self.assertNotIn(3, changes)  # older than the window
        self.assertEqual((changes[1].stage, changes[1].promotion, changes[1].candidate, changes[1].release),
                         ("released", 4, 5, "v1.0.0"))
        self.assertEqual((changes[2].stage, changes[2].promotion, changes[2].candidate), ("fitment", 6, None))

    def test_render_shows_needs_flight_and_landed(self):
        body = pb.render([pb.inspect(FakeGitHub(), REPO, NOW)], NOW)
        self.assertIn("release candidate [#8]", body)
        self.assertIn("ready to merge", body)
        self.assertIn("[#7](https://github.com/dlworrell/demo/pull/7) targets main directly", body)
        self.assertIn("🟠 fitment: **dlworrell/demo** [#2]", body)
        self.assertIn("in promotion [#6]", body)
        self.assertIn("[#1](https://github.com/dlworrell/demo/pull/1) → in promotion [#4]"
                      "(https://github.com/dlworrell/demo/pull/4) → in RC [#5]", body)
        self.assertIn("released v1.0.0", body)
        self.assertEqual(body, pb.render([pb.inspect(FakeGitHub(), REPO, NOW)], NOW))  # deterministic

    def test_same_name_from_wrong_app_or_old_head_does_not_clear_source_gate(self):
        gh = FakeGitHub(checks=[check("fitment/source", app=15368),
                               check("fitment/source", sha="b" * 40)])
        body = pb.render([pb.inspect(gh, REPO, NOW)], NOW)
        self.assertIn(HEAD[:12], body)
        self.assertIn("waiting on Ring 0 `fitment/source`", body)
        self.assertNotIn("ready to merge", body)

    def test_fitment_review_blocker_and_hosted_wait_are_distinct(self):
        held = check("fitment", conclusion="failure",
                     summary="- Open blocker or major fitment issues: #10.", run_id=53)
        gh = FakeGitHub(checks=[check("fitment/source"), check("fitment"), held])
        body = pb.render([pb.inspect(gh, REPO, NOW)], NOW)
        self.assertIn("fitment held: open reviewer findings", body)
        self.assertIn("runs/53", body)
        gh.open_pulls = []
        self.assertIn("fitment held: open reviewer findings", pb.render([pb.inspect(gh, REPO, NOW)], NOW))
        hosted = FakeGitHub(mergeable="blocked")
        self.assertIn("inspect hosted checks, reviews", pb.render([pb.inspect(hosted, REPO, NOW)], NOW))

    def test_an_advisory_review_that_could_not_run_is_not_a_problem(self):
        promotion = [pull(10, "fitment", "dev-daily")]
        failing = check("Tests", app=1, conclusion="failure")
        for merge, state, extra, ready in (("unstable", "error", [], True), ("unstable", "failure", [], False),
                                           ("unstable", "error", [failing], False), ("blocked", "error", [], False)):
            with self.subTest(merge=merge, state=state, extra=extra):
                gh = FakeGitHub(mergeable=merge, open_pulls=promotion,
                                checks=[check("fitment/source"), check("fitment"), *extra])
                gh.statuses = [{"context": "capy/review", "state": state, "creator": {"login": "capy-ai[bot]"}}]
                body = pb.render([pb.inspect(gh, REPO, NOW)], NOW)
                self.assertEqual("ready to merge; owner action (the advisory Capy review could not run)" in body,
                                 ready)
                self.assertEqual("inspect hosted checks" in body, not ready)

    def test_every_promotion_and_candidate_status_branch(self):
        # Fixes #196: each outcome of _promotion_status and _gate_reason, rendered exactly.
        commit = f"[`{HEAD[:12]}`](https://github.com/{REPO}/commit/{HEAD}): "
        gate = f"https://github.com/{REPO}/runs/53"
        source, ok_gate = check("fitment/source"), check("fitment")
        promotion, candidate = pull(10, "fitment", "dev-daily"), pull(8, "main", "fitment")

        def held(summary):
            return [source, check("fitment", conclusion="failure", summary=summary, run_id=53)]

        cases = [
            # (label, pull request, FakeGitHub arguments, expected status)
            ("head is not a SHA", candidate, {"detail": {"head": {"sha": "fitment"}}},
             "cannot verify the candidate SHA; refresh GitHub"),
            ("head SHA missing", promotion, {"detail": {"head": None}},
             "cannot verify the candidate SHA; refresh GitHub"),
            ("source check failed", promotion,
             {"checks": [check("fitment/source", conclusion="failure", run_id=52)]},
             commit + f"Ring 0 [`fitment/source`](https://github.com/{REPO}/runs/52) did not pass"),
            ("source check running", promotion, {"checks": [dict(source, status="in_progress")]},
             commit + "waiting on Ring 0 `fitment/source`; inspect the Fitment Cycle"),
            ("gate not reported", candidate, {"checks": [source]},
             commit + "waiting on Ring 0 `fitment`; inspect the Fitment Cycle"),
            ("gate held on hosted checks", candidate, {"checks": held("- Tests: 2 failing.")},
             commit + f"fitment held: hosted checks ([last fitment gate]({gate}))"),
            ("gate held on review", candidate, {"checks": held("- Review: unavailable (HTTP 529).")},
             commit + f"fitment held: review unavailable ([last fitment gate]({gate}))"),
            ("gate held on everything", candidate,
             {"checks": held("- Tests: 1 failing.\n- Review: unavailable.\n"
                             "- Open blocker or major fitment issues: #10.")},
             commit + "fitment held: hosted checks, review unavailable, open reviewer findings "
             f"([last fitment gate]({gate}))"),
            ("gate held for another reason", candidate, {"checks": held("Something else.")},
             commit + f"fitment held: inspect the Ring 0 gate ([last fitment gate]({gate}))"),
            ("draft promotion", promotion, {"detail": {"draft": True}},
             commit + "draft; the owner must mark it ready"),
            ("draft candidate", candidate, {"detail": {"draft": True}},
             commit + "draft; the owner must mark it ready"),
            ("merge conflict", promotion, {"mergeable": "dirty"},
             commit + "merge conflict; resolve it before promotion"),
            ("behind", candidate, {"mergeable": "behind"},
             commit + "behind the base branch; inspect GitHub’s update requirement"),
            ("clean promotion", promotion, {},
             commit + "ready to merge; owner action"),
            ("clean candidate", candidate, {},
             commit + f"ready to merge; owner action ([fitment review](https://github.com/{REPO}/runs/51))"),
            ("blocked candidate", candidate, {"mergeable": "blocked"},
             commit + "Ring 0 gates passed; inspect hosted checks, reviews, or other GitHub merge requirements"
             f" ([fitment review](https://github.com/{REPO}/runs/51))"),
        ]
        for label, pr, arguments, expected in cases:
            arguments.setdefault("checks", [source, ok_gate])
            with self.subTest(label):
                status = pb.inspect(FakeGitHub(open_pulls=[pr], **arguments), REPO, NOW)
                entry = (status.open_promotion + status.open_candidate)[0]
                self.assertEqual(entry["gate_status"], expected)
                kind = ("promotion" if pr["base"]["ref"] == "fitment" else "release candidate")
                arrow = "(dev-daily → fitment)" if kind == "promotion" else "(fitment → main)"
                self.assertIn(f"- **{REPO}** {kind} [#{pr['number']}](https://github.com/{REPO}/pull/"
                              f"{pr['number']}) {arrow}: {expected}\n", pb.render([status], NOW))

    def test_fitment_gate_without_an_open_candidate(self):
        # Fixes #196: the fitment-branch line when commits wait for main but no candidate PR is open.
        commit = f"[`{HEAD[:12]}`](https://github.com/{REPO}/commit/{HEAD}): "
        prefix = f"- **{REPO}**: 2 commit(s) on fitment are not on main yet; " + commit
        cases = [
            ("passed", [check("fitment", run_id=54)],
             "Ring 0 fitment review passed; waiting for the release-candidate PR to open "
             f"([last fitment gate](https://github.com/{REPO}/runs/54))"),
            ("held on hosted checks", [check("fitment", conclusion="failure", summary="- Tests: 1", run_id=54)],
             f"fitment held: hosted checks ([last fitment gate](https://github.com/{REPO}/runs/54))"),
            ("held on review", [check("fitment", conclusion="failure", summary="- Review: 529", run_id=54)],
             f"fitment held: review unavailable ([last fitment gate](https://github.com/{REPO}/runs/54))"),
            ("not reported", [], "waiting on Ring 0 `fitment`; inspect the Fitment Cycle"),
            ("wrong app", [check("fitment", app=15368)], "waiting on Ring 0 `fitment`; inspect the Fitment Cycle"),
        ]
        for label, checks, expected in cases:
            with self.subTest(label):
                status = pb.inspect(FakeGitHub(open_pulls=[], checks=checks), REPO, NOW)
                self.assertEqual(status.fitment_gate, commit + expected)
                self.assertIn(prefix + expected + "\n", pb.render([status], NOW))

    def test_missing_branches_are_reported_not_raised(self):
        status = pb.inspect(FakeGitHub(branches=False), REPO, NOW)
        self.assertEqual(status.problem, "dev-daily or fitment branch missing")
        self.assertIn("⚠️ dev-daily or fitment branch missing", pb.render([status], NOW))

    def test_publish_creates_then_skips_timestamp_only_changes_then_updates(self):
        gh = FakeGitHub()
        body = pb.render([pb.inspect(gh, REPO, NOW)], NOW)
        self.assertEqual(pb.publish(gh, "dlworrell/AEMS", body), "created")
        self.assertEqual(gh.posts[0][1]["labels"], [pb.BOARD_LABEL])
        gh.issues = [{"number": 50, "title": pb.BOARD_TITLE, "body": body}]
        later = pb.render([pb.inspect(gh, REPO, NOW + dt.timedelta(hours=1))], NOW + dt.timedelta(hours=1))
        self.assertEqual(pb.publish(gh, "dlworrell/AEMS", later), "unchanged")
        self.assertEqual(pb.publish(gh, "dlworrell/AEMS", later + "\nchanged\n"), "updated")
        self.assertEqual(gh.patches[0][0], "/repos/dlworrell/AEMS/issues/50")

    def test_config_refusals_and_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fitment.json"
            for bad in ({"schema": "x", "repositories": []},
                        {"schema": pb.CONFIG_SCHEMA, "repositories": ["a/b", "A/B"]},
                        {"schema": pb.CONFIG_SCHEMA, "repositories": ["not a repo"]}):
                path.write_text(json.dumps(bad))
                with self.subTest(bad=bad), self.assertRaises(pb.BoardError):
                    pb.load_repositories(path)
            path.write_text(json.dumps({"schema": pb.CONFIG_SCHEMA, "repositories": [REPO]}))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(pb.main(["--config", str(path), "--dry-run"], reader=FakeGitHub(), now=NOW), 0)
            self.assertIn("# Pipeline board", out.getvalue())
            gh = FakeGitHub()
            with redirect_stdout(io.StringIO()):
                self.assertEqual(pb.main(["--config", str(path)], reader=gh, writer=gh, now=NOW), 0)
            self.assertEqual(len(gh.posts), 1)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(pb.main(["--config", str(Path(tmp) / "missing.json"), "--dry-run"],
                                         reader=FakeGitHub(), now=NOW), 2)

    def test_stage_follows_ancestry_when_no_carrier_matches(self):
        # Fixes #145: a squash merge, direct push or carrier outside the window still shows its real stage.
        status = pb.inspect(FakeGitHub(promotions=[], candidates=[]), REPO, NOW)
        changes = {c.number: c for c in status.changes}
        self.assertEqual((changes[1].stage, changes[1].promotion, changes[1].candidate, changes[1].release),
                         ("released", None, None, "v1.0.0"))
        self.assertEqual((changes[2].stage, changes[2].promotion), ("fitment", None))
        body = pb.render([status], NOW)
        self.assertIn("on fitment (carrier unknown) → on main (carrier unknown) → released v1.0.0", body)
        self.assertIn("[#2](https://github.com/dlworrell/demo/pull/2) → on fitment (carrier unknown) → awaiting RC",
                      body)

    def test_compare_errors_only_invalidate_the_affected_section(self):
        # Fixes #146: a failed comparison cannot prove absence or an earlier stage.
        for fragment in ("/compare/fitment...dev-daily", "/compare/t1...fitment"):
            with self.subTest(fragment=fragment):
                with self.assertRaises(pb.GitHubError):
                    pb.inspect(FakeGitHub(fail=fragment), REPO, NOW)
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "fitment.json"
                    path.write_text(json.dumps({"schema": pb.CONFIG_SCHEMA, "repositories": [REPO]}))
                    out = io.StringIO()
                    with redirect_stdout(out):
                        self.assertEqual(pb.main(["--config", str(path), "--dry-run"],
                                                 reader=FakeGitHub(fail=fragment), now=NOW), 0)
                body = out.getvalue()
                if fragment.endswith("...dev-daily"):
                    self.assertIn(f"| {REPO} | ⚠️ unreadable (", body)
                    self.assertNotIn("up to date", body)
                else:
                    self.assertIn(f"**{REPO}** release candidate", body)
                    self.assertIn("Recent history incomplete", body)
                    self.assertIn(f"- {REPO}: unreadable (", body)
                    self.assertNotIn("Nothing reached main recently", body)

    def test_waiting_security_alerts_need_the_owner(self):
        gh = FakeGitHub()
        self.assertNotIn("security alerts", pb.render([pb.inspect(gh, REPO, NOW)], NOW))
        gh.security = [{"number": 11, "pull_request": {}}, {"number": 12}]
        needs = pb.render([pb.inspect(gh, REPO, NOW)], NOW).split("## Stages")[0]
        self.assertIn(f"security alerts waiting for a decision: [#12](https://github.com/{REPO}/issues/12)", needs)

    def test_unreadable_repository_and_remaining_needs_lines(self):
        # Fixes #148.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fitment.json"
            path.write_text(json.dumps({"schema": pb.CONFIG_SCHEMA, "repositories": [REPO]}))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(pb.main(["--config", str(path), "--dry-run"],
                                         reader=FakeGitHub(fail=f"/repos/{REPO}"), now=NOW), 0)
        self.assertIn(f"| {REPO} | ⚠️ unreadable (", out.getvalue())
        self.assertIn("No owner actions verified in the available results.", out.getvalue())
        self.assertNotIn("Nothing to merge right now.", out.getvalue())
        no_rc = pb.render([pb.inspect(FakeGitHub(open_pulls=[pull(9, "dev-daily", "feature")]), REPO, NOW)], NOW)
        self.assertIn("**dlworrell/demo**: 2 commit(s) on fitment are not on main yet", no_rc)
        promoting = FakeGitHub(open_pulls=[pull(10, "fitment", "dev-daily")], mergeable="blocked")
        body = pb.render([pb.inspect(promoting, REPO, NOW)], NOW)
        self.assertIn("**dlworrell/demo** promotion [#10](https://github.com/dlworrell/demo/pull/10) "
                      "(dev-daily → fitment):", body)
        self.assertIn("Ring 0 gates passed; inspect hosted checks", body)

    def test_main_builds_its_own_reader_with_the_documented_timeout(self):
        # Fixes #243: every other test injects reader=, so this construction never ran.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fitment.json"
            path.write_text(json.dumps({"schema": pb.CONFIG_SCHEMA, "repositories": [REPO]}))
            environment = {"RING0_APP_TOKEN": "", "GITHUB_TOKEN": "synthetic"}
            with patch.dict("os.environ", environment), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                with patch.object(pb, "GitHubClient", autospec=True, return_value=FakeGitHub()) as client:
                    self.assertEqual(pb.main(["--config", str(path), "--dry-run"], now=NOW), 0)
        client.assert_called_once_with("synthetic", agent="aems-pipeline-board", timeout=pb.REQUEST_TIMEOUT_SECONDS)
        self.assertEqual(pb.REQUEST_TIMEOUT_SECONDS, 10)

    def test_the_client_applies_its_timeout_to_the_socket(self):
        # Fixes #243: the real client, with only the network call replaced.
        with patch("urllib.request.urlopen", side_effect=TimeoutError("stopped")) as urlopen:
            with self.assertRaises((pb.GitHubError, OSError)):
                pb.GitHubClient(None, agent="test", timeout=pb.REQUEST_TIMEOUT_SECONDS).get(f"/repos/{REPO}")
        self.assertTrue(urlopen.called)
        for call in urlopen.call_args_list:
            self.assertEqual(call.kwargs["timeout"], pb.REQUEST_TIMEOUT_SECONDS)

    def test_committed_config_loads(self):
        self.assertIn("dlworrell/AEMS", pb.load_repositories(pb.DEFAULT_CONFIG))




class NotionRunPlanTests(unittest.TestCase):
    # Source: EDT #54, exact PR head and one completed GitHub CI attempt.
    repo = "dlworrell/engineering-docs-toolkit"
    repo_id = 1283349505
    head = "7cbe7c488f93c7fc70ecd6804bfea553149cb14a"

    def run_record(self, **overrides):
        record = {
            "id": 52425092915, "run_attempt": 1, "head_sha": self.head,
            "repository": {"id": self.repo_id, "full_name": self.repo},
            "status": "completed", "conclusion": "success",
            "path": ".github/workflows/ci.yml",
        }
        return {**record, **overrides}

    def plan(self, runs, rows=(), *, complete=True, problem=None):
        from notion_run_plan import plan_runs
        state = pb.RepoStatus(repository=self.repo, default="main", repository_id=self.repo_id,
                              problem=problem)
        return plan_runs([state], runs, list(rows), complete=complete)

    def test_exact_run_replay_is_a_noop_and_does_not_close_pr(self):
        first = self.plan([self.run_record()])
        self.assertEqual(len(first["creates"]), 1)
        action = first["creates"][0]
        row = action["properties"]
        self.assertEqual(row["Run key"], "gh-actions/1283349505/52425092915/1")
        self.assertEqual(row["Outcome"], "Completed")
        self.assertIn(self.head, row["Validation"])
        self.assertNotIn("Status", row)
        self.assertNotIn("Task", row)
        self.assertIn("not PR acceptance", row["Validation"])
        self.assertEqual(self.plan([self.run_record()], [row])["creates"], [])
        self.assertEqual(self.plan([self.run_record()], [row])["conflicts"], [])

    def test_attempts_are_immutable_even_when_delivered_out_of_order(self):
        newer = self.plan([self.run_record(run_attempt=2)])["creates"][0]["properties"]
        older = self.plan([self.run_record()], [newer])
        self.assertEqual(len(older["creates"]), 1)
        self.assertTrue(older["creates"][0]["properties"]["Run key"].endswith("/1"))
        self.assertNotIn("updates", older)

    def test_incomplete_read_or_unreadable_repo_cannot_create(self):
        self.assertEqual(self.plan([self.run_record()], complete=False)["creates"], [])
        self.assertEqual(self.plan([self.run_record()], problem="read failed")["creates"], [])

    def test_ambiguous_write_retry_and_duplicate_rows_do_not_create(self):
        first = self.plan([self.run_record()])["creates"][0]["properties"]
        self.assertEqual(self.plan([self.run_record()], [first])["creates"], [])
        output = self.plan([self.run_record()], [first, first])
        self.assertEqual(output["creates"], [])
        self.assertEqual(len(output["conflicts"]), 1)
        changed = dict(first, Outcome="Failed")
        output = self.plan([self.run_record()], [changed])
        self.assertEqual(output["creates"], [])
        self.assertEqual(len(output["conflicts"]), 1)

    def test_failure_cancellation_and_skipped_distinct_from_success(self):
        for conclusion, result in (("failure", "Failed"), ("cancelled", "Cancelled"),
                                   ("skipped", "Partial"), ("timed_out", "Failed")):
            with self.subTest(conclusion=conclusion):
                actual = self.plan([self.run_record(conclusion=conclusion)])["creates"][0]
                self.assertEqual(actual["properties"]["Outcome"], result)

    def test_untrusted_or_reporter_input_is_not_published(self):
        cases = [
            self.run_record(status="in_progress", conclusion=None),
            self.run_record(head_sha="not a sha"),
            self.run_record(repository={"id": 99, "full_name": self.repo}),
            self.run_record(path=".github/workflows/pipeline-board.yml"),
            self.run_record(conclusion="unrecognized"),
        ]
        for item in cases:
            with self.subTest(item=item):
                self.assertEqual(self.plan([item])["creates"], [])

    def test_duplicate_source_events_deduplicate_or_conflict(self):
        good = self.run_record()
        self.assertEqual(len(self.plan([good, good])["creates"]), 1)
        conflicting = self.plan([good, self.run_record(conclusion="failure")])
        self.assertEqual(conflicting["creates"], [])
        self.assertEqual(len(conflicting["conflicts"]), 1)



    def test_conflicting_workflow_paths_hold_the_attempt(self):
        normal = self.run_record()
        other = self.run_record(path=".github/workflows/other.yml")
        for runs in ([normal, other], [other, normal]):
            with self.subTest(runs=runs):
                result = self.plan(runs)
                self.assertEqual(result["creates"], [])
                self.assertEqual(len(result["conflicts"]), 1)

    def test_reporter_collision_holds_before_exclusion(self):
        normal = self.run_record()
        reporter = self.run_record(path=".github/workflows/pipeline-board.yml@refs/heads/main")
        self.assertEqual(self.plan([reporter, reporter])["creates"], [])
        self.assertEqual(self.plan([reporter, reporter])["conflicts"], [])
        for runs in ([normal, reporter], [reporter, normal]):
            with self.subTest(runs=runs):
                result = self.plan(runs)
                self.assertEqual(result["creates"], [])
                self.assertEqual(len(result["conflicts"]), 1)

    def test_same_normalized_workflow_path_is_one_attempt(self):
        normal = self.run_record()
        with_ref = self.run_record(path=".github/workflows/ci.yml@refs/heads/main")
        result = self.plan([normal, with_ref])
        self.assertEqual(len(result["creates"]), 1)
        self.assertEqual(result["conflicts"], [])

    def test_board_dry_run_can_emit_plan_without_writer(self):
        class WithId(FakeGitHub):
            def get(self, path):
                if path == f"/repos/{REPO}":
                    return {"default_branch": "main", "id": 7}
                return super().get(path)
        gh = WithId()
        record = self.run_record(repository={"id": 7, "full_name": REPO})
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "fitment.json"
            config.write_text(json.dumps({"schema": pb.CONFIG_SCHEMA, "repositories": [REPO]}))
            data = Path(tmp) / "notion.json"
            data.write_text(json.dumps({"complete": True, "runs": [record], "existing": []}))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = pb.main(["--config", str(config), "--dry-run", "--notion-plan-input", str(data)],
                               reader=gh, writer=gh, now=NOW)
            self.assertEqual(code, 0, err.getvalue())
            self.assertEqual(len(json.loads(out.getvalue())["creates"]), 1)
            self.assertEqual((gh.posts, gh.patches), ([], []))

    def test_notion_input_requires_explicit_dry_run(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            pb.parse_args(["--notion-plan-input", "input.json"])
        self.assertEqual(error.exception.code, 2)



    def test_incomplete_existing_row_is_not_treated_as_absent(self):
        result = self.plan([self.run_record()], [{"Outcome": "Completed"}])
        self.assertFalse(result["complete"])
        self.assertEqual(result["creates"], [])

    def test_human_owned_values_are_not_compared_or_replaced(self):
        row = self.plan([self.run_record()])["creates"][0]["properties"]
        row["Next action"] = "Owner reviewing this work"
        row["Task"] = ["linked-task"]
        result = self.plan([self.run_record()], [row])
        self.assertEqual(result["creates"], [])
        self.assertEqual(result["conflicts"], [])


if __name__ == "__main__":
    unittest.main()
