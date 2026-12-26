from __future__ import annotations

import base64
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import omnibus_merge as om


LEDGER = "dlworrell/AEMS"
TARGET = "dlworrell/atarix"
OTHER = "dlworrell/code-noodling"
PATH = "omnibus/wave-1.json"
HEAD_A = "a" * 40
HEAD_B = "b" * 40
MERGE = "c" * 40
BRANCH_COMMIT = "e" * 40
NOW = dt.datetime(2026, 10, 29, 12, 0, tzinfo=dt.timezone.utc)
CONFIG = om.Config(LEDGER, ("dlworrell",), ("dev-daily",), "omnibus", 100)
APPROVAL = om.Approval(90, "dlworrell", MERGE, "dev-daily", f"https://github.com/{LEDGER}/pull/90")


def manifest_text(entries=None, manifest_id="wave-1") -> str:
    entries = entries if entries is not None else [
        {"repository": TARGET, "pull_request": 7, "base": "dev-daily", "head_sha": HEAD_A, "title": "Adopt ADR-0000"},
        {"repository": OTHER, "pull_request": 3, "base": "main", "head_sha": HEAD_B, "title": "Adopt ADR-0013"},
    ]
    return json.dumps({"schema": om.MANIFEST_SCHEMA, "id": manifest_id, "summary": "Wave 1", "entries": entries})


def content(text: str) -> dict:
    return {"content": base64.b64encode(text.encode()).decode(), "encoding": "base64", "sha": "blob"}


def pull(number=7, head=HEAD_A, base="dev-daily", **overrides) -> dict:
    item = {"number": number, "state": "open", "merged": False, "draft": False, "mergeable": True,
            "mergeable_state": "clean", "title": "Adopt ADR-0000", "user": {"login": "dlworrell"},
            "head": {"sha": head, "label": "dlworrell:adopt"}, "base": {"ref": base}}
    item.update(overrides)
    return item


GREEN = {"check_runs": [{"name": "tests", "status": "completed", "conclusion": "success"}]}


class FakeGitHub:
    def __init__(self, routes: dict[str, object]):
        self.routes = routes
        self.posts: list[tuple[str, dict]] = []
        self.puts: list[tuple[str, dict]] = []
        self.gets: list[str] = []

    def get(self, path):
        self.gets.append(path)
        value = self.routes.get(path)
        if value is None:
            raise om.GitHubError(404, f"no route for {path}")
        if isinstance(value, list) and value and isinstance(value[0], tuple):  # sequential responses
            return value.pop(0)[1] if len(value) > 1 else value[0][1]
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
        return {}

    def put(self, path, body):
        self.puts.append((path, body))
        return {"sha": "9" * 40, "merged": True}

    def patch(self, path, body):
        return {}


def installed(*repos):
    return {"/installation/repositories?per_page=100": {"repositories": [{"full_name": r} for r in repos]}}


def target_routes(first=None, second=None) -> dict:
    routes = installed(TARGET, OTHER)
    routes[f"/repos/{TARGET}/pulls/7"] = first or pull()
    routes[f"/repos/{OTHER}/pulls/3"] = second or pull(3, HEAD_B, "main", title="Adopt ADR-0013")
    routes[f"/repos/{TARGET}/commits/{HEAD_A}/check-runs?per_page=100&page=1"] = GREEN
    routes[f"/repos/{OTHER}/commits/{HEAD_B}/check-runs?per_page=100&page=1"] = GREEN
    return routes


def executor(gh, dry_run=False, text=None):
    manifest = om.parse_manifest(text or manifest_text(), expected_id="wave-1", config=CONFIG)
    return om.Executor(github=gh, config=CONFIG, approval=APPROVAL, manifest=manifest, dry_run=dry_run,
                       sleep=lambda _s: None, log=lambda _m: None)


class ManifestTests(unittest.TestCase):
    def test_valid_manifest_keeps_order(self):
        manifest = om.parse_manifest(manifest_text(), expected_id="wave-1", config=CONFIG)
        self.assertEqual([e.key for e in manifest.entries], [f"{TARGET}#7", f"{OTHER}#3"])

    def test_every_problem_is_reported(self):
        bad = manifest_text([
            {"repository": "someone/else", "pull_request": 1, "base": "main", "head_sha": HEAD_A},
            {"repository": TARGET, "pull_request": 7, "base": "dev-daily", "head_sha": "abc"},
            {"repository": TARGET, "pull_request": 7, "base": "dev-daily", "head_sha": HEAD_A},
        ], manifest_id="other-id")
        with self.assertRaises(om.OmnibusError) as ctx:
            om.parse_manifest(bad, expected_id="wave-1", config=CONFIG)
        message = str(ctx.exception)
        for fragment in ("must match the file name", "not owned by an approver", "40-character", "listed twice"):
            self.assertIn(fragment, message)

    def test_empty_and_oversized_lists_are_refused(self):
        with self.assertRaisesRegex(om.OmnibusError, "non-empty"):
            om.parse_manifest(manifest_text([]), expected_id="wave-1", config=CONFIG)
        small = om.Config(LEDGER, ("dlworrell",), ("dev-daily",), "omnibus", 1)
        with self.assertRaisesRegex(om.OmnibusError, "the limit is 1"):
            om.parse_manifest(manifest_text(), expected_id="wave-1", config=small)

    def test_bots_cannot_be_approvers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "omnibus.json"
            path.write_text(json.dumps({"schema": om.CONFIG_SCHEMA, "ledger_repository": LEDGER,
                                        "approvers": ["catylist-ring-0[bot]"], "approval_branches": ["dev-daily"]}))
            with self.assertRaisesRegex(om.OmnibusError, "bots cannot approve"):
                om.Config.load(path)

    def test_repository_config_loads(self):
        config = om.Config.load(Path(__file__).resolve().parents[1] / "config" / "omnibus.json")
        self.assertEqual(config.approval_branches, ("dev-daily",))
        self.assertIn("dlworrell", config.approvers)

    def test_body_lists_entries_in_order(self):
        body = om.render_omnibus_body(om.parse_manifest(manifest_text(), expected_id="wave-1", config=CONFIG))
        self.assertLess(body.index(f"{TARGET}#7"), body.index(f"{OTHER}#3"))
        self.assertIn("ADR-0016", body)


MERGED_LIST = f"/repos/{LEDGER}/pulls?state=closed&base=dev-daily&sort=updated&direction=desc&per_page=100"


def approval_routes(merged_by="dlworrell", verified=True, current=None, history=None, files=None, merged=None) -> dict:
    text = manifest_text()
    return {
        MERGED_LIST: merged if merged is not None else [
            {"number": 88, "merged_at": "2026-10-29T10:00:00Z", "merge_commit_sha": "8" * 40},
            {"number": 90, "merged_at": "2026-10-29T11:00:00Z", "merge_commit_sha": MERGE}],
        f"/repos/{LEDGER}/pulls/88/files?per_page=100": [{"filename": "docs/other.md", "status": "added"}],
        f"/repos/{LEDGER}/pulls/90": {"number": 90, "merged_by": {"login": merged_by}, "merge_commit_sha": MERGE,
                                      "merged_at": "2026-10-29T11:00:00Z", "base": {"ref": "dev-daily"},
                                      "html_url": "u"},
        f"/repos/{LEDGER}/commits/{MERGE}": {"commit": {"verification": {"verified": verified, "reason": "valid"}}},
        f"/repos/{LEDGER}/pulls/90/files?per_page=100": files or [{"filename": "omnibus/wave-1.json",
                                                                   "status": "added"}],
        f"/repos/{LEDGER}/pulls/90/commits?per_page=100": [{"sha": BRANCH_COMMIT}],
        f"/repos/{LEDGER}/commits?path=omnibus/wave-1.json&sha=dev-daily&per_page=100":
            [{"sha": s} for s in (history or [BRANCH_COMMIT])],
        f"/repos/{LEDGER}/contents/omnibus/wave-1.json?ref={MERGE}": content(text),
        f"/repos/{LEDGER}/contents/omnibus/wave-1.json?ref=dev-daily": content(current or text),
    }


class ApprovalTests(unittest.TestCase):
    def test_owner_merge_on_push_is_the_approval(self):
        approval, text = om.find_approval(FakeGitHub(approval_routes()), CONFIG, PATH, MERGE)
        self.assertEqual((approval.pull_request, approval.merged_by), (90, "dlworrell"))
        self.assertEqual(text, manifest_text())

    def test_dispatch_finds_the_pull_request_that_added_the_manifest(self):
        approval, _ = om.find_approval(FakeGitHub(approval_routes()), CONFIG, PATH, None)
        self.assertEqual(approval.pull_request, 90)

    def test_lookup_never_uses_the_pulls_for_commit_endpoint(self):
        # GitHub returns only open pull requests there for commits off the
        # default branch, which made the first real run refuse its approval.
        gh = FakeGitHub(approval_routes())
        om.find_approval(gh, CONFIG, PATH, MERGE)
        om.find_approval(gh, CONFIG, PATH, None)
        self.assertFalse([p for p in gh.gets if re.search(r"/commits/[0-9a-f]{40}/pulls", p)])

    def test_merge_by_someone_else_is_refused(self):
        with self.assertRaisesRegex(om.OmnibusError, "not an approver"):
            om.find_approval(FakeGitHub(approval_routes(merged_by="mallory")), CONFIG, PATH, MERGE)

    def test_manifest_inside_a_larger_change_is_not_an_approval(self):
        routes = approval_routes(files=[{"filename": "omnibus/wave-1.json"}, {"filename": "scripts/tool.py"}])
        with self.assertRaisesRegex(om.OmnibusError, "may only add manifests"):
            om.find_approval(FakeGitHub(routes), CONFIG, PATH, MERGE)

    def test_manifest_not_reached_through_a_merged_pull_request_is_refused(self):
        for merged in ([],  # pushed straight to dev-daily
                       [{"number": 90, "merged_at": None, "merge_commit_sha": MERGE}],  # closed unmerged
                       [{"number": 88, "merged_at": "x", "merge_commit_sha": "8" * 40}]):  # another merge
            with self.assertRaisesRegex(om.OmnibusError, "did not reach dev-daily"):
                om.find_approval(FakeGitHub(approval_routes(merged=merged)), CONFIG, PATH, MERGE)
        routes = approval_routes()
        routes[f"/repos/{LEDGER}/pulls/90"]["base"] = {"ref": "main"}  # merged elsewhere
        with self.assertRaisesRegex(om.OmnibusError, "was not merged into dev-daily"):
            om.find_approval(FakeGitHub(routes), CONFIG, PATH, MERGE)

    def test_approval_beyond_the_scan_window_is_refused_and_says_so(self):
        older = [{"number": n, "merged_at": "x", "merge_commit_sha": f"{n:040x}"}
                 for n in range(1000, 1000 + om.MERGED_PULL_SCAN)]
        routes = approval_routes(merged=older + [{"number": 90, "merged_at": "x", "merge_commit_sha": MERGE}])
        gh = FakeGitHub(routes)
        gh.get_all = lambda path, limit=1000: list(gh.get(path))[:limit]  # the scan honours its limit
        with self.assertRaisesRegex(om.OmnibusError, f"among the {om.MERGED_PULL_SCAN} most recently updated"):
            om.find_approval(gh, CONFIG, PATH, MERGE)

    def test_dispatch_approval_beyond_the_scan_window_is_refused_and_says_so(self):
        # Fixes #91: a dispatch (no push commit) finds the approval by the added manifest, within the same window.
        older = [{"number": n, "merged_at": "x", "merge_commit_sha": f"{n:040x}"}
                 for n in range(1000, 1000 + om.MERGED_PULL_SCAN)]
        routes = approval_routes(merged=older + [{"number": 90, "merged_at": "x", "merge_commit_sha": MERGE}])
        gh = FakeGitHub(routes)
        scanned = []

        def get_all(path, limit=1000):
            if "/files" in path:
                scanned.append(path)
                if "/pulls/90/" in path:
                    return list(gh.get(path))
                return [{"filename": "docs/other.md", "status": "added"}]
            return list(gh.get(path))[:limit]
        gh.get_all = get_all
        with self.assertRaisesRegex(om.OmnibusError, f"among the {om.MERGED_PULL_SCAN} most recently updated"):
            om.find_approval(gh, CONFIG, PATH, None)
        self.assertNotIn(f"/repos/{LEDGER}/pulls/90/files?per_page=100", scanned)  # #90 lies beyond the window
        self.assertEqual(len(scanned), om.MERGED_PULL_SCAN * len(CONFIG.approval_branches))

    def test_unverified_merge_commit_is_refused(self):
        with self.assertRaisesRegex(om.OmnibusError, "not verified"):
            om.find_approval(FakeGitHub(approval_routes(verified=False)), CONFIG, PATH, MERGE)

    def test_manifest_edited_by_a_later_pull_request_is_refused(self):
        routes = approval_routes(history=["9" * 40, BRANCH_COMMIT])  # a later commit outside #90
        with self.assertRaisesRegex(om.OmnibusError, "immutable"):
            om.find_approval(FakeGitHub(routes), CONFIG, PATH, MERGE)

    def test_manifest_that_differs_on_the_branch_is_refused(self):
        changed = manifest_text([{"repository": TARGET, "pull_request": 8, "base": "dev-daily", "head_sha": HEAD_A}])
        with self.assertRaisesRegex(om.OmnibusError, "immutable"):
            om.find_approval(FakeGitHub(approval_routes(current=changed)), CONFIG, PATH, MERGE)

    def test_pushed_commit_lists_only_added_manifests(self):
        gh = FakeGitHub({f"/repos/{LEDGER}/commits/{MERGE}": {"files": [
            {"filename": "omnibus/wave-1.json", "status": "added"},
            {"filename": "omnibus/wave-0.json", "status": "modified"},
            {"filename": "omnibus/README.md", "status": "added"},
            {"filename": "docs/omnibus/x.json", "status": "added"}]}})
        self.assertEqual(om.manifests_in_commit(gh, CONFIG, MERGE), ["wave-1"])


class ExecutorTests(unittest.TestCase):
    def test_merges_in_order_at_the_approved_commit(self):
        gh = FakeGitHub(target_routes())
        self.assertEqual(executor(gh).run(), 0)
        self.assertEqual([p for p, _ in gh.puts], [f"/repos/{TARGET}/pulls/7/merge", f"/repos/{OTHER}/pulls/3/merge"])
        first = gh.puts[0][1]
        self.assertEqual((first["merge_method"], first["sha"]), ("merge", HEAD_A))
        self.assertIn(f"{LEDGER}#90", first["commit_message"])
        comments = [p for p, _ in gh.posts]
        self.assertIn(f"/repos/{TARGET}/issues/7/comments", comments)
        self.assertIn(f"/repos/{LEDGER}/issues/90/comments", comments)

    def test_failed_comment_does_not_undo_a_merge(self):
        gh = FakeGitHub(target_routes())

        def post(path, body):
            if "/issues/7/" in path:
                raise om.GitHubError(500, "boom")
            gh.posts.append((path, body))
            return {}

        gh.post = post
        run = executor(gh)
        self.assertEqual(run.run(), 0)
        self.assertEqual(run.outcomes[0].status, "merged")
        self.assertIn("comment not posted", run.outcomes[0].detail)

    def test_moved_head_stops_the_run(self):
        gh = FakeGitHub(target_routes(first=pull(head="f" * 40)))
        run = executor(gh)
        self.assertEqual(run.run(), 1)
        self.assertEqual(gh.puts, [])
        self.assertEqual([o.status for o in run.outcomes], ["refused", "not-attempted"])
        self.assertIn("head moved", run.outcomes[0].detail)

    def test_ring0_refuses_its_own_topic_pull_request(self):
        # Fixes #107: ring-0 may merge its own pull requests only in the ADR-0017 classes.
        gh = FakeGitHub(target_routes(first=pull(user={"login": "catylist-ring-0[bot]"})))
        run = executor(gh)
        self.assertEqual(run.run(), 1)
        self.assertEqual(gh.puts, [])
        self.assertIn("not a promotion, release candidate", run.outcomes[0].detail)
        self.assertIn("Code Law 4", run.outcomes[0].detail)

    def own_run(self, head_ref, base, runs, *, fork=False, default_branch="main"):
        repo = {"full_name": "someone/fork" if fork else TARGET}
        own = pull(base=base, user={"login": "catylist-ring-0[bot]"})
        own["head"].update({"ref": head_ref, "label": f"dlworrell:{head_ref}", "repo": repo})
        own["base"]["repo"] = {"default_branch": default_branch}
        routes = target_routes(first=own)
        routes[f"/repos/{TARGET}/commits/{HEAD_A}/check-runs?per_page=100&page=1"] = {"check_runs": runs}
        gh = FakeGitHub(routes)
        text = manifest_text([{"repository": TARGET, "pull_request": 7, "base": base, "head_sha": HEAD_A}])
        run = executor(gh, text=text)
        run.run()
        return gh, run

    @staticmethod
    def ring0_check(name, conclusion="success"):
        return {"name": name, "status": "completed", "conclusion": conclusion, "app": {"slug": "catylist-ring-0"}}

    def test_ring0_merges_its_own_promotion_once_approved(self):
        gh, run = self.own_run("dev-daily", "fitment", [GREEN["check_runs"][0], self.ring0_check("fitment/source")])
        self.assertEqual(run.outcomes[0].status, "merged")
        self.assertIn("promotion opened by catylist-ring-0", run.outcomes[0].detail)
        self.assertEqual(gh.puts[0][1]["sha"], HEAD_A)
        self.assertIn("ADR-0017", gh.puts[0][1]["commit_message"])
        self.assertIn("ADR-0017", gh.posts[0][1]["body"])

    def test_release_candidate_needs_the_fitment_check(self):
        source = self.ring0_check("fitment/source")
        gh, run = self.own_run("fitment", "main", [source])
        self.assertEqual(gh.puts, [])
        self.assertIn("lacks catylist-ring-0's fitment check", run.outcomes[0].detail)
        gh, run = self.own_run("fitment", "main", [source, self.ring0_check("fitment", "failure")])
        self.assertEqual(gh.puts, [])
        self.assertIn("checks failing: fitment", run.outcomes[0].detail)
        gh, run = self.own_run("fitment", "main", [source, self.ring0_check("fitment")])
        self.assertEqual(run.outcomes[0].status, "merged")
        self.assertIn("release candidate", run.outcomes[0].detail)

    def test_fitment_checks_must_come_from_ring0(self):
        spoofed = {"name": "fitment/source", "status": "completed", "conclusion": "success",
                   "app": {"slug": "someone-else"}}
        gh, run = self.own_run("dev-daily", "fitment", [spoofed])
        self.assertEqual(gh.puts, [])
        self.assertIn("lacks catylist-ring-0's fitment/source check", run.outcomes[0].detail)

    def test_ring0_merges_its_own_automation_pull_request(self):
        gh, run = self.own_run("automation/census", "dev-daily", [GREEN["check_runs"][0]])
        self.assertEqual(run.outcomes[0].status, "merged")
        self.assertIn("automation opened by catylist-ring-0", run.outcomes[0].detail)

    def test_dry_run_of_a_ring0_class_names_the_class_and_writes_nothing(self):
        # Fixes #108.
        own = pull(base="dev-daily", user={"login": "catylist-ring-0[bot]"})
        own["head"].update({"ref": "automation/census", "label": "dlworrell:automation/census",
                            "repo": {"full_name": TARGET}})
        own["base"]["repo"] = {"default_branch": "main"}
        routes = target_routes(first=own)
        routes[f"/repos/{TARGET}/commits/{HEAD_A}/check-runs?per_page=100&page=1"] = {"check_runs": [GREEN["check_runs"][0]]}
        gh = FakeGitHub(routes)
        text = manifest_text([{"repository": TARGET, "pull_request": 7, "base": "dev-daily", "head_sha": HEAD_A}])
        run = executor(gh, dry_run=True, text=text)
        run.run()
        self.assertEqual(run.outcomes[0].status, "dry-run")
        self.assertTrue(run.outcomes[0].detail.startswith("would merge; automation opened by catylist-ring-0"))
        self.assertEqual(gh.puts, [])

    def test_ring0_refuses_its_own_pull_request_outside_the_classes(self):
        for head_ref, base, fork, default in (("feat/x", "dev-daily", False, "main"),  # not a class
                                              ("main", "fitment", False, "main"),       # promotion not from dev-daily
                                              ("fitment", "main", False, "trunk"),      # main is not the default
                                              ("dev-daily", "fitment", True, "main"),   # same names from a fork
                                              ("automation/x", "dev-daily", True, "main")):  # automation from a fork
            gh, run = self.own_run(head_ref, base, [GREEN["check_runs"][0], self.ring0_check("fitment/source"),
                                                    self.ring0_check("fitment")], fork=fork, default_branch=default)
            self.assertEqual(gh.puts, [], head_ref)
            self.assertIn("Code Law 4", run.outcomes[0].detail)

    def test_failing_or_pending_checks_are_refused(self):
        for runs, fragment in (({"check_runs": []}, "no check"),
                               ({"check_runs": [{"name": "ci", "status": "in_progress"}]}, "still running"),
                               ({"check_runs": [{"name": "ci", "status": "completed", "conclusion": "failure"}]},
                                "failing")):
            routes = target_routes()
            routes[f"/repos/{TARGET}/commits/{HEAD_A}/check-runs?per_page=100&page=1"] = runs
            gh = FakeGitHub(routes)
            run = executor(gh)
            run.run()
            self.assertEqual(gh.puts, [], fragment)
            self.assertIn(fragment, run.outcomes[0].detail)

    def test_blocked_draft_wrong_base_and_closed_are_refused(self):
        cases = ((pull(mergeable_state="blocked"), "not 'clean'"),
                 (pull(draft=True), "draft"),
                 (pull(base="main"), "targets main"),
                 (pull(state="closed"), "closed without merging"),
                 (pull(mergeable=False), "not mergeable"))
        for first, fragment in cases:
            gh = FakeGitHub(target_routes(first=first))
            run = executor(gh)
            run.run()
            self.assertEqual(gh.puts, [], fragment)
            self.assertIn(fragment, run.outcomes[0].detail)

    def test_an_advisory_review_that_could_not_run_does_not_hold_a_merge(self):
        def status(state="error", context="capy/review", login="capy-ai[bot]"):
            return {"context": context, "state": state, "creator": {"login": login}}
        cases = (
            ([status()], True),
            ([status(), status("pending")], True),  # newest first: the older one is replaced
            ([status(), status("success", "build", "someone")], True),
            ([status("failure")], False),
            ([status("pending"), status()], False),
            ([status(login="someone")], False),
            ([status(context="build")], False),
            ([status(), status("failure", "build", "someone")], False),
            ([], False),
            ([status("success")], False),
            ([status()] * 100, False),
            (om.GitHubError(403, "forbidden"), False),
        )
        for statuses, merged in cases:
            with self.subTest(statuses=str(statuses)[:120]):
                routes = target_routes(first=pull(mergeable_state="unstable"))
                routes[f"/repos/{TARGET}/commits/{HEAD_A}/statuses?per_page=100"] = statuses
                gh = FakeGitHub(routes)
                run = executor(gh)
                run.run()
                self.assertEqual(run.outcomes[0].status, "merged" if merged else "refused")
                if not merged:
                    self.assertIn("'unstable', not 'clean'", run.outcomes[0].detail)

    def test_an_unrun_advisory_review_hides_no_other_problem(self):
        advisory = [{"context": "capy/review", "state": "error", "creator": {"login": "capy-ai[bot]"}}]
        for state, runs in (("blocked", GREEN), ("unstable", {"check_runs": [
                {"name": "ci", "status": "completed", "conclusion": "failure"}]})):
            with self.subTest(state=state):
                routes = target_routes(first=pull(mergeable_state=state))
                routes[f"/repos/{TARGET}/commits/{HEAD_A}/statuses?per_page=100"] = advisory
                routes[f"/repos/{TARGET}/commits/{HEAD_A}/check-runs?per_page=100&page=1"] = runs
                gh = FakeGitHub(routes)
                run = executor(gh)
                run.run()
                self.assertEqual((run.outcomes[0].status, gh.puts), ("refused", []))

    def test_already_merged_at_approved_commit_counts_as_done(self):
        gh = FakeGitHub(target_routes(first=pull(state="closed", merged=True, merge_commit_sha="m" * 40)))
        run = executor(gh)
        self.assertEqual(run.run(), 0)
        self.assertEqual([o.status for o in run.outcomes], ["already-merged", "merged"])
        self.assertEqual([p for p, _ in gh.puts], [f"/repos/{OTHER}/pulls/3/merge"])

    def test_merged_at_another_commit_is_refused_and_stops_the_run(self):
        gh = FakeGitHub(target_routes(first=pull(state="closed", merged=True, head="f" * 40)))
        run = executor(gh)
        self.assertEqual(run.run(), 1)
        self.assertEqual(gh.puts, [])
        self.assertEqual([o.status for o in run.outcomes], ["refused", "not-attempted"])
        self.assertIn("not the approved commit", run.outcomes[0].detail)

    def test_waits_for_github_to_compute_mergeability(self):
        routes = target_routes()
        routes[f"/repos/{TARGET}/pulls/7"] = [("first", pull(mergeable=None)), ("then", pull())]
        gh = FakeGitHub(routes)
        self.assertEqual(executor(gh).run(), 0)
        self.assertEqual(len(gh.puts), 2)

    def test_app_not_installed_is_refused(self):
        routes = target_routes()
        routes.update(installed(OTHER))
        run = executor(FakeGitHub(routes))
        self.assertEqual(run.run(), 1)
        self.assertIn("not installed", run.outcomes[0].detail)

    def test_dry_run_writes_nothing(self):
        gh = FakeGitHub(target_routes())
        run = executor(gh, dry_run=True)
        self.assertEqual(run.run(), 0)
        self.assertEqual((gh.puts, gh.posts), ([], []))
        self.assertEqual([o.status for o in run.outcomes], ["dry-run", "dry-run"])


class LedgerTests(unittest.TestCase):
    def test_result_is_recorded_on_the_ledger_branch(self):
        gh = FakeGitHub(target_routes())
        run = executor(gh)
        run.run()
        ledger = FakeGitHub({f"/repos/{LEDGER}/git/ref/heads/ring0/ledger": {"object": {"sha": "1" * 40}}})
        with tempfile.TemporaryDirectory() as tmp:
            om.save_result(ledger, run, NOW, False, Path(tmp))
            local = json.loads((Path(tmp) / "omnibus-result.json").read_text())
        path, body = ledger.puts[-1]
        self.assertEqual(path, f"/repos/{LEDGER}/contents/omnibus/wave-1.json")
        self.assertEqual(body["branch"], "ring0/ledger")
        self.assertEqual(local["entries"][f"{TARGET}#7"]["status"], "merged")
        self.assertEqual(local["approval"]["pull_request"], 90)

    def test_reused_id_is_refused_before_merging(self):
        previous = {"approval": {"pull_request": 42}}
        with self.assertRaisesRegex(om.OmnibusError, "never reused"):
            om.check_not_reused(previous, APPROVAL, "wave-1")

    def test_dry_run_records_locally_only(self):
        run = executor(FakeGitHub(target_routes()), dry_run=True)
        run.run()
        ledger = FakeGitHub({})
        with tempfile.TemporaryDirectory() as tmp:
            om.save_result(ledger, run, NOW, True, Path(tmp))
            self.assertTrue((Path(tmp) / "omnibus-result.json").exists())
        self.assertEqual(ledger.puts, [])


class CliTests(unittest.TestCase):
    def test_validate_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wave-1.json"
            path.write_text(manifest_text())
            config = Path(__file__).resolve().parents[1] / "config" / "omnibus.json"
            self.assertEqual(om.main(["--config", str(config), "validate", str(path)]), 0)
            bad = Path(tmp) / "wave-2.json"
            bad.write_text(manifest_text())
            with self.assertRaisesRegex(om.OmnibusError, "must match the file name"):
                om.main(["--config", str(config), "validate", str(bad)])

    def run_main(self, routes, argv, tmp):
        config = Path(__file__).resolve().parents[1] / "config" / "omnibus.json"
        gh = FakeGitHub(routes)
        with mock.patch.dict(os.environ, {"RING0_APP_TOKEN": "app-token", "LEDGER_TOKEN": ""}), \
                mock.patch.object(om, "GitHubClient", lambda *_a, **_k: gh), \
                mock.patch("builtins.print"):
            status = om.main(["--config", str(config), "run", *argv, "--output-dir", tmp])
        return status, gh, (Path(tmp) / "summary.md").read_text() if (Path(tmp) / "summary.md").exists() else ""

    def test_main_runs_an_approved_manifest_and_writes_the_summary(self):
        routes = {**approval_routes(), **target_routes()}
        with tempfile.TemporaryDirectory() as tmp:
            status, gh, summary = self.run_main(routes, ["--id", "wave-1", "--dry-run"], tmp)
            self.assertTrue((Path(tmp) / "wave-1" / "omnibus-result.json").exists())
        self.assertEqual(status, 0)
        self.assertIn("# Omnibus `wave-1`", summary)
        self.assertIn("dry-run", summary)
        self.assertEqual(gh.puts, [])

    def test_main_reports_a_refused_approval_as_not_run(self):
        routes = {**approval_routes(merged_by="mallory"), **target_routes()}
        with tempfile.TemporaryDirectory() as tmp:
            status, gh, summary = self.run_main(routes, ["--id", "wave-1", "--enforce"], tmp)
        self.assertEqual(status, 1)
        self.assertIn("Not run:", summary)
        self.assertIn("not an approver", summary)
        self.assertEqual((gh.puts, gh.posts), ([], []))

    def test_main_does_nothing_for_a_push_without_a_manifest(self):
        routes = {f"/repos/{LEDGER}/commits/{MERGE}": {"files": [{"filename": "docs/x.md", "status": "added"}]}}
        with tempfile.TemporaryDirectory() as tmp:
            status, gh, summary = self.run_main(routes, ["--push-commit", MERGE, "--enforce"], tmp)
        self.assertEqual(status, 0)
        self.assertEqual(summary, "")
        self.assertEqual((gh.puts, gh.posts), ([], []))

    def test_main_combines_statuses_across_manifests(self):
        routes = {**approval_routes(), **target_routes()}
        routes[f"/repos/{LEDGER}/commits/{MERGE}"] = {
            "commit": {"verification": {"verified": True, "reason": "valid"}},
            "files": [{"filename": "omnibus/wave-1.json", "status": "added"},
                      {"filename": "omnibus/wave-2.json", "status": "added"}]}
        with tempfile.TemporaryDirectory() as tmp:
            status, _gh, summary = self.run_main(routes, ["--push-commit", MERGE, "--dry-run"], tmp)
        self.assertEqual(status, 1)  # wave-2 is not on dev-daily, so the run as a whole fails
        self.assertIn("# Omnibus `wave-1`", summary)
        self.assertIn("# Omnibus `wave-2`", summary)
        self.assertIn("Not run:", summary)

    def test_main_reports_a_github_error_for_one_manifest_and_runs_the_rest(self):
        routes = {**approval_routes(), **target_routes()}
        routes[f"/repos/{LEDGER}/commits/{MERGE}"] = {
            "commit": {"verification": {"verified": True, "reason": "valid"}},
            "files": [{"filename": "omnibus/wave-1.json", "status": "added"},
                      {"filename": "omnibus/wave-2.json", "status": "added"}]}
        routes[f"/repos/{LEDGER}/commits?path=omnibus/wave-2.json&sha=dev-daily&per_page=100"] = \
            om.GitHubError(500, "server error")
        with tempfile.TemporaryDirectory() as tmp:
            status, _gh, summary = self.run_main(routes, ["--push-commit", MERGE, "--dry-run"], tmp)
        self.assertEqual(status, 1)
        wave1, wave2 = summary.split("# Omnibus `wave-2`")
        self.assertIn("dry-run", wave1)  # wave-1 still ran
        self.assertIn("Not run: HTTP 500", wave2)

    def test_plan_records_current_heads(self):
        gh = FakeGitHub({f"/repos/{TARGET}/pulls/7": pull(), f"/repos/{OTHER}/pulls/3": pull(3, HEAD_B, "main")})
        text = om.plan(gh, CONFIG, "wave-1", "Wave 1", [f"{TARGET}#7", f"{OTHER}#3"])
        entries = json.loads(text)["entries"]
        self.assertEqual([(e["pull_request"], e["head_sha"], e["base"]) for e in entries],
                         [(7, HEAD_A, "dev-daily"), (3, HEAD_B, "main")])


if __name__ == "__main__":
    unittest.main()
