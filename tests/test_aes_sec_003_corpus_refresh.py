"""AES-SEC-003 SecLists pin refresh and unpinned canary.

Every test is offline: a fake upstream stands in for SecLists' git trees and
raw downloads. Credential-shaped strings are assembled at run time, so this
file never contains a complete weak credential for the commit scan to find.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import aes_sec_003_corpus as corpus  # noqa: E402
import aes_sec_003_corpus_refresh as refresh  # noqa: E402


_real_fetch = corpus.fetch
OLD = "a" * 40
NEW = "b" * 40
WEAK = "sun" + "flower" + "77"
BASE_FILES = {
    "Discovery/Variables/secret-keywords.txt": b"api_key\npassword\nsecret\n",
    "Passwords/Common-Credentials/top.txt": b"123456\nqwerty\n",
    "Discovery/Web-Content/dotfiles.txt": b".bash_history\n.htpasswd\n",
    "Discovery/Web-Content/vcs.txt": b".git/config\n.svn/entries\n",
    "Discovery/Web-Content/backups.txt": b"dump.sql\n",
    "Fuzzing/naughty.txt": b"#\tcomment payload\n'\n\"\n",
    "Fuzzing/other-dir/unrelated.txt": b"x\n",
    "README.md": b"SecLists\n",
}
USES = {
    "Discovery/Variables/secret-keywords.txt": ("secret-keywords", "commit-scan"),
    "Passwords/Common-Credentials/top.txt": ("common-passwords", "commit-scan"),
    "Discovery/Web-Content/dotfiles.txt": ("unix-dotfiles", "commit-scan"),
    "Discovery/Web-Content/vcs.txt": ("versioning-metafiles", "commit-scan"),
    "Discovery/Web-Content/backups.txt": ("db-backups", "commit-scan"),
    "Fuzzing/naughty.txt": ("naughty-strings", "hostile-input"),
}


def manifest_text(files: dict[str, bytes], commit: str = OLD) -> str:
    """A manifest in AEMS's own layout (two-space JSON, source first)."""
    lists = [{"use": use, "path": path, "sha256": corpus.digest(files[path]), "checks": [check]}
             for path, (use, check) in USES.items()]
    return json.dumps({
        "standard": "AES-SEC-003",
        "purpose": "test",
        "source": {"repository": "danielmiessler/SecLists", "commit": commit,
                   "committed": "2026-12-02T11:14:31Z", "license": "MIT", "raw_base": corpus.ALLOWED_RAW_BASE},
        "lists": lists,
    }, indent=2) + "\n"


class FakeUpstream:
    def __init__(self, commits: dict[str, dict[str, bytes]], head: str = NEW):
        self.commits = commits
        self.head = head
        self.downloads: list[str] = []
        self.tamper: dict[str, bytes] = {}

    def resolve(self):
        return self.head

    def prepare(self, *commits):
        for commit in commits:
            if commit not in self.commits:
                raise corpus.CorpusError(f"unknown commit {commit}")

    def committed(self, commit):
        return "2026-12-03T11:13:51Z"

    def tree(self, commit):
        return {path: refresh.git_blob_id(body) for path, body in self.commits[commit].items()}

    def changes(self, old, new):
        before, after = self.commits[old], self.commits[new]
        out = [("D", p) for p in before if p not in after]
        out += [("A", p) for p in after if p not in before]
        out += [("M", p) for p in after if p in before and after[p] != before[p]]
        return out

    def download(self, commit, path):
        self.downloads.append(f"{commit[:4]}:{path}")
        return self.tamper.get(path) or self.commits[commit][path]

    def raw(self, url):
        """corpus.fetch's downloader for the pinned files."""
        prefix = corpus.ALLOWED_RAW_BASE + "/"
        commit, _, quoted = url[len(prefix):].partition("/")
        return self.commits[commit][urllib.parse.unquote(quoted)]


class RefreshCase(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._dir.name)
        self.manifest = self.tmp / "manifest.json"
        self.manifest.write_text(manifest_text(BASE_FILES), encoding="utf-8")

    def tearDown(self):
        self._dir.cleanup()

    def run_assess(self, new_files, mode="refresh", head=NEW, **kwargs):
        upstream = FakeUpstream({OLD: dict(BASE_FILES), NEW: new_files}, head=head)
        document = refresh.ManifestDocument.load(self.manifest)
        work = self.tmp / f"work-{mode}-{len(list(self.tmp.iterdir()))}"
        result, digests = refresh.assess(document, upstream, work, mode=mode, download=upstream.raw, **kwargs)
        return result, digests, upstream, document

    def repository(self, text: str) -> Path:
        repo = self.tmp / "repo"
        repo.mkdir()
        for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@example.invalid"),
                     ("config", "user.name", "t"), ("config", "commit.gpgsign", "false")):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
        (repo / "settings.py").write_text(text, encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "x"], cwd=repo, check=True, capture_output=True)
        return repo


class StatusTests(RefreshCase):
    def test_unchanged_commit_does_nothing(self):
        result, digests, upstream, _ = self.run_assess(dict(BASE_FILES), head=OLD)
        self.assertEqual(result.status, refresh.UNCHANGED)
        self.assertEqual((digests, upstream.downloads, result.files), ({}, [], []))
        self.assertIn("still at the pinned commit", refresh.render(result))

    def test_only_unlisted_files_changed_is_no_relevant_change(self):
        new = {**BASE_FILES, "README.md": b"SecLists 2\n", "Other/new.txt": b"x\n"}
        result, _, _, _ = self.run_assess(new)
        self.assertEqual(result.status, refresh.NO_RELEVANT)
        self.assertEqual(result.other_changes, 2)
        self.assertTrue(all(f.status == "unchanged" for f in result.files))
        self.assertIn("No relevant change", refresh.render(result))
        self.assertEqual(result.comparison, [])  # refresh stops before the checks

    def test_changed_digest_reports_line_counts(self):
        new = {**BASE_FILES, "Passwords/Common-Credentials/top.txt": b"123456\nletme\nqwerty2\n"}
        result, digests, _, _ = self.run_assess(new)
        self.assertEqual(result.status, refresh.CHANGED)
        changed = [f for f in result.files if f.status == "changed"]
        self.assertEqual([f.path for f in changed], ["Passwords/Common-Credentials/top.txt"])
        self.assertEqual((changed[0].pinned_lines, changed[0].latest_lines, changed[0].added, changed[0].removed),
                         (2, 3, 2, 1))
        self.assertEqual(digests["Passwords/Common-Credentials/top.txt"],
                         corpus.digest(new["Passwords/Common-Credentials/top.txt"]))
        self.assertEqual(len(digests), len(USES))

    def test_reordered_lines_are_neither_added_nor_removed(self):
        self.assertEqual(refresh.line_delta(b"a\nb\nc\n", b"c\nb\na\n"), (3, 3, 0, 0))

    def test_deleted_or_moved_file_blocks_the_refresh(self):
        new = dict(BASE_FILES)
        moved = new.pop("Fuzzing/naughty.txt")
        new["Fuzzing/Strings/naughty.txt"] = moved
        result, digests, _, _ = self.run_assess(new)
        self.assertEqual(result.status, refresh.BLOCKED)
        gone = [f for f in result.files if f.status == "deleted"]
        self.assertEqual(gone[0].moved_to, ["Fuzzing/Strings/naughty.txt"])
        self.assertNotIn("Fuzzing/naughty.txt", digests)
        text = refresh.render(result)
        self.assertIn("deleted or moved upstream", text)
        self.assertIn("Blocked", text)
        self.assertIn("refresh blocked", refresh.title(result))
        hostile = [r for r in result.comparison if r["check"] == "hostile-input lists"][0]
        self.assertEqual((hostile["pinned"], hostile["latest"]), ("pass", "indeterminate"))

    def test_deleted_file_is_never_silently_dropped_from_the_manifest(self):
        new = dict(BASE_FILES)
        del new["Fuzzing/naughty.txt"]
        before = self.manifest.read_text(encoding="utf-8")
        upstream = FakeUpstream({OLD: dict(BASE_FILES), NEW: new})
        with mock.patch.object(refresh, "GitUpstream", lambda *a, **k: upstream), \
                mock.patch.object(refresh.corpus, "fetch",
                                  lambda m, d, download=None: _real_fetch(m, d, upstream.raw)), \
                mock.patch("sys.stdout", io.StringIO()):
            status = refresh.main(["refresh", "--manifest", str(self.manifest), "--write",
                                   "--json", str(self.tmp / "r.json")])
        self.assertEqual(status, corpus.VIOLATION)
        self.assertEqual(self.manifest.read_text(encoding="utf-8"), before)
        self.assertEqual(json.loads((self.tmp / "r.json").read_text())["status"], "blocked")

    def test_downloaded_bytes_must_match_the_tree(self):
        upstream = FakeUpstream({OLD: dict(BASE_FILES), NEW: {**BASE_FILES, "README.md": b"2\n"}})
        upstream.tamper["Fuzzing/naughty.txt"] = b"swapped\n"
        document = refresh.ManifestDocument.load(self.manifest)
        result, _ = refresh.assess(document, upstream, self.tmp / "w", mode="refresh", download=upstream.raw)
        self.assertEqual(result.status, refresh.INDETERMINATE)
        self.assertIn("do not match blob", result.error)

    def test_unreachable_upstream_is_indeterminate(self):
        class Down(FakeUpstream):
            def resolve(self):
                raise corpus.CorpusError("git ls-remote failed")

        document = refresh.ManifestDocument.load(self.manifest)
        result, _ = refresh.assess(document, Down({}), self.tmp / "w", mode="canary")
        self.assertEqual((result.status, result.error), (refresh.INDETERMINATE, "git ls-remote failed"))


class GitUpstreamTests(unittest.TestCase):
    """The real GitUpstream against a local SecLists stand-in, read through a file:// URL (offline)."""

    FIRST_DATE, SECOND_DATE = "2026-12-02T11:14:31Z", "2026-12-03T11:13:51Z"

    def git(self, cwd: Path, *args: str, date: str | None = None) -> str:
        env = {**os.environ, "GIT_AUTHOR_DATE": date or self.FIRST_DATE, "GIT_COMMITTER_DATE": date or self.FIRST_DATE}
        return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.tmp = Path(self._dir.name)
        source = self.tmp / "seclists"
        source.mkdir()
        for args in (("init", "-q", "-b", "master"), ("config", "user.email", "t@example.invalid"),
                     ("config", "user.name", "t"), ("config", "commit.gpgsign", "false"),
                     # Serve partial fetches, as GitHub does, so blob:none really leaves the blobs behind.
                     ("config", "uploadpack.allowFilter", "true")):
            self.git(source, *args)
        files = {"Fuzzing/keep.txt": "same\n", "Passwords/top.txt": "123456\n",
                 "Discovery/old.txt": "gone\n", "Discovery/with space.txt": "spaced\n"}
        for path, text in files.items():
            (source / path).parent.mkdir(parents=True, exist_ok=True)
            (source / path).write_text(text, encoding="utf-8")
        self.git(source, "add", ".")
        self.git(source, "commit", "-q", "-m", "first", date=self.FIRST_DATE)
        self.first = self.git(source, "rev-parse", "HEAD")
        (source / "Passwords/top.txt").write_text("123456\nqwerty\n", encoding="utf-8")  # changed
        (source / "Discovery/old.txt").unlink()  # deleted
        (source / "Discovery/new list.txt").write_text("added\n", encoding="utf-8")  # added
        self.git(source, "add", "-A")
        self.git(source, "commit", "-q", "-m", "second", date=self.SECOND_DATE)
        self.second = self.git(source, "rev-parse", "HEAD")
        self.source = source
        self.workdir = self.tmp / "work"
        self.upstream = refresh.GitUpstream(self.workdir, url=source.as_uri())

    def blob(self, commit: str, path: str) -> str:
        return self.git(self.source, "rev-parse", f"{commit}:{path}")

    def test_resolve_reads_head_from_ls_remote(self):
        self.assertEqual(self.upstream.resolve(), self.second)

    def test_partial_fetch_into_a_bare_repository_with_no_configured_remote(self):
        self.upstream.prepare(self.first, self.second)
        self.assertEqual(self.git(self.workdir, "rev-parse", "--is-bare-repository"), "true")
        urls = subprocess.run(["git", "config", "--get-regexp", r"^remote\..*\.url$"], cwd=self.workdir,
                              capture_output=True, text=True)
        self.assertEqual((urls.returncode, urls.stdout), (1, ""))  # fetched by URL; no remote was added
        present = self.git(self.workdir, "cat-file", "--batch-check", "--batch-all-objects")
        self.assertIn(f"{self.second} commit", present)
        for path in ("Passwords/top.txt", "Fuzzing/keep.txt", "Discovery/new list.txt"):
            self.assertNotIn(self.blob(self.second, path), present)  # trees only: blob:none worked
        self.upstream.prepare(self.second)  # a second prepare reuses the repository

    def test_tree_parses_ls_tree_z_including_spaces(self):
        self.upstream.prepare(self.first, self.second)
        paths = ("Discovery/new list.txt", "Discovery/with space.txt", "Fuzzing/keep.txt", "Passwords/top.txt")
        self.assertEqual(self.upstream.tree(self.second), {p: self.blob(self.second, p) for p in paths})
        self.assertIn("Discovery/old.txt", self.upstream.tree(self.first))

    def test_changes_pairs_diff_tree_status_and_path(self):
        self.upstream.prepare(self.first, self.second)
        self.assertEqual(sorted(self.upstream.changes(self.first, self.second)),
                         [("A", "Discovery/new list.txt"), ("D", "Discovery/old.txt"), ("M", "Passwords/top.txt")])
        self.assertEqual(self.upstream.changes(self.second, self.second), [])

    def test_committed_is_the_utc_commit_time(self):
        self.upstream.prepare(self.first, self.second)
        self.assertEqual(self.upstream.committed(self.second), self.SECOND_DATE)
        self.assertEqual(self.upstream.committed(self.first), self.FIRST_DATE)

    def test_git_failures_become_corpus_errors(self):
        missing = refresh.GitUpstream(self.tmp / "other", url=(self.tmp / "absent").as_uri())
        with self.assertRaisesRegex(corpus.CorpusError, "^git ls-remote failed"):
            missing.resolve()
        with self.assertRaisesRegex(corpus.CorpusError, "^git fetch failed"):
            self.upstream.prepare("c" * 40)  # not a commit upstream


class CandidateTests(RefreshCase):
    def test_new_lists_in_listed_directories_are_suggested_only(self):
        new = {**BASE_FILES,
               "Fuzzing/new-payloads.txt": b"x\n",                       # same directory: suggested
               "Discovery/Web-Content/backups.txt": b"dump.sql\nx.bak\n",  # listed itself: not a candidate
               "Discovery/Web-Content/raft.txt": b"admin\n",             # same directory: suggested
               "Fuzzing/other-dir/unrelated.txt": b"y\n",                # other directory: not suggested
               "Fuzzing/deeper/new.txt": b"z\n"}                         # subdirectory: not suggested
        result, digests, _, _ = self.run_assess(new)
        self.assertEqual([(c["path"], c["change"]) for c in result.candidates],
                         [("Discovery/Web-Content/raft.txt", "added"), ("Fuzzing/new-payloads.txt", "added")])
        self.assertEqual(set(digests), set(USES))  # never added to the manifest
        self.assertIn("suggestions only", refresh.render(result))


class RewriteTests(RefreshCase):
    def digests(self, **overrides):
        values = {path: corpus.digest(BASE_FILES[path]) for path in USES}
        values.update(overrides)
        return values

    def test_json_rewrite_changes_only_commit_date_and_digests(self):
        text = self.manifest.read_text(encoding="utf-8")
        path = "Passwords/Common-Credentials/top.txt"
        new_digest = "f" * 64
        document = refresh.ManifestDocument.load(self.manifest)
        out = refresh.rewrite(document, NEW, "2026-12-03T11:13:51Z", self.digests(**{path: new_digest}))
        expected = (text.replace(OLD, NEW).replace("2026-12-02T11:14:31Z", "2026-12-03T11:13:51Z")
                    .replace(corpus.digest(BASE_FILES[path]), new_digest))
        self.assertEqual(out, expected)

    def test_unusual_formatting_and_key_order_survive(self):
        text = ('{"lists": [ {"sha256":"' + "0" * 64 + '", "path": "x/a.txt","use":"a","checks":["hostile-input"]},\n'
                '\t{ "use": "b", "checks": [ "hostile-input" ], "path": "x/b.txt", "sha256": "' + "1" * 64 + '" } ],\n'
                '  "source" : { "raw_base": "' + corpus.ALLOWED_RAW_BASE + '", "commit" : "' + OLD + '" },\n'
                '  "note": "commit \\"' + OLD + '\\" stays" }\n')
        self.manifest.write_text(text, encoding="utf-8")
        document = refresh.ManifestDocument.load(self.manifest)
        out = refresh.rewrite(document, NEW, "2026-12-03T00:00:00Z", {"x/a.txt": "2" * 64, "x/b.txt": "3" * 64})
        self.assertEqual(out, text.replace('"commit" : "' + OLD, '"commit" : "' + NEW)
                         .replace("0" * 64, "2" * 64).replace("1" * 64, "3" * 64))
        self.assertNotIn("committed", out)  # absent keys are not added

    def test_toml_rewrite_preserves_comments_and_layout(self):
        text = ("# Pinned SecLists corpus\n\n[source]\nrepository = \"danielmiessler/SecLists\"\n"
                f"commit = \"{OLD}\"\ncommitted = \"2026-12-02T11:14:31Z\"\n"
                f"raw_base = \"{corpus.ALLOWED_RAW_BASE}\"\n\n# lists\n\n[[lists]]\nuse = \"a\"\n"
                f"path = \"x/a.txt\"\nsha256 = \"{'0' * 64}\"\nchecks = [\"hostile-input\"]\n\n"
                f"[[lists]]\nuse = \"b\"\npath = \"x/b.txt\"\nsha256 = \"{'1' * 64}\"\nchecks = [\"hostile-input\"]\n")
        path = self.tmp / "seclists.toml"
        path.write_text(text, encoding="utf-8")
        document = refresh.ManifestDocument.load(path)
        out = refresh.rewrite(document, NEW, "2026-12-03T11:13:51Z", {"x/a.txt": "0" * 64, "x/b.txt": "9" * 64})
        self.assertEqual(out, text.replace(OLD, NEW).replace("2026-12-02T11:14:31Z", "2026-12-03T11:13:51Z")
                         .replace("1" * 64, "9" * 64))

    def test_incomplete_or_unsafe_rewrites_are_refused(self):
        document = refresh.ManifestDocument.load(self.manifest)
        digests = self.digests()
        partial = dict(digests)
        partial.pop("Fuzzing/naughty.txt")
        for commit, values in (("main", digests), (NEW, partial), (NEW, {**digests, "extra.txt": "0" * 64})):
            with self.subTest(commit=commit, n=len(values)), self.assertRaises(corpus.CorpusError):
                refresh.rewrite(document, commit, "2026-12-03T00:00:00Z", values)
        with self.assertRaises(corpus.CorpusError):
            refresh.rewrite(document, NEW, "2026-12-03T00:00:00Z", {**digests, "Fuzzing/naughty.txt": "NOT-HEX"})

    def test_main_rewrites_only_on_a_relevant_change(self):
        path = "Passwords/Common-Credentials/top.txt"
        cases = {"no-relevant-change": {**BASE_FILES, "README.md": b"2\n"},
                 "changed": {**BASE_FILES, path: b"123456\n"}}
        for status, new in cases.items():
            with self.subTest(status=status):
                self.manifest.write_text(manifest_text(BASE_FILES), encoding="utf-8")
                upstream = FakeUpstream({OLD: dict(BASE_FILES), NEW: new})
                with mock.patch.object(refresh, "GitUpstream", lambda *a, **k: upstream), \
                        mock.patch.object(refresh.corpus, "fetch",
                                          lambda m, d, download=None: _real_fetch(m, d, upstream.raw)), \
                        mock.patch("sys.stdout", io.StringIO()):
                    code = refresh.main(["refresh", "--manifest", str(self.manifest), "--write",
                                         "--report", str(self.tmp / "r.md")])
                self.assertEqual(code, 0)
                after = corpus.load_manifest(self.manifest)
                if status == "changed":
                    self.assertEqual(after.commit, NEW)
                    self.assertEqual(after.entry("common-passwords").sha256, corpus.digest(new[path]))
                    self.assertIn("Manifest rewritten", (self.tmp / "r.md").read_text())
                else:
                    self.assertEqual(after.commit, OLD)


class CanaryTests(RefreshCase):
    def test_canary_reports_new_findings_without_echoing_values(self):
        repo = self.repository('DB_PASSWORD = "' + WEAK + '"\n')
        new = {**BASE_FILES, "Passwords/Common-Credentials/top.txt": b"123456\nqwerty\n" + WEAK.encode() + b"\n"}
        before = self.manifest.read_text(encoding="utf-8")
        result, _, _, _ = self.run_assess(new, mode="canary", scan_roots=[repo])
        self.assertEqual(self.manifest.read_text(encoding="utf-8"), before)  # the canary never writes
        scan_row = [r for r in result.comparison if r["check"].startswith("commit-scan")][0]
        self.assertEqual((scan_row["pinned"], scan_row["latest"], scan_row["changed"]), ("pass", "violation", True))
        self.assertEqual([f["rule"] for f in result.new_findings], ["weak-credential"])
        self.assertEqual(len(result.regressions), 1)
        text = refresh.render(result)
        self.assertIn("Unpinned canary, not evidence", text)
        self.assertIn("never evidence under AES-SEC-003", text)
        self.assertIn("not evidence", refresh.title(result))
        self.assertNotIn(WEAK, text)
        self.assertNotIn(WEAK, json.dumps(result.to_json()))

    def test_cleared_findings_are_reported_too(self):
        pinned = refresh.CheckOutcome("scan", "violation", "", [
            {"rule": "weak-credential", "path": "a", "line": 1, "detail": "d", "source": "s", "evidence": "e"}])
        latest = refresh.CheckOutcome("scan", "pass")
        row = refresh.compare_checks([pinned], [latest])[0]
        self.assertEqual((len(row["new_findings"]), len(row["cleared_findings"]), row["changed"]), (0, 1, True))

    def test_test_command_runs_against_each_corpus(self):
        new = {**BASE_FILES, "Fuzzing/naughty.txt": b"'\n"}
        probe = ("import os,sys,json;sys.exit(0 if json.load(open(os.environ['AES_SEC_003_MANIFEST']))"
                 "['source']['commit'].startswith('a') else 1)")
        result, _, _, _ = self.run_assess(new, mode="canary", test_command=[sys.executable, "-c", probe])
        row = [r for r in result.comparison if r["check"].startswith("tests:")][0]
        self.assertEqual((row["pinned"], row["latest"]), ("pass", "violation"))

    def test_canary_main_always_exits_zero(self):
        class Down(FakeUpstream):
            def resolve(self):
                raise corpus.CorpusError("offline")

        with mock.patch.object(refresh, "GitUpstream", lambda *a, **k: Down({})), \
                mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(refresh.main(["canary", "--manifest", str(self.manifest),
                                           "--json", str(self.tmp / "c.json")]), 0)
        self.assertEqual(json.loads((self.tmp / "c.json").read_text())["status"], "indeterminate")

    def test_upstream_names_cannot_break_out_of_markdown(self):
        self.assertEqual(refresh.code("a`b|c\nd"), "`a'b\\|c?d`")


class FakeIssues:
    def __init__(self, issues=None, label_exists=True):
        self.issues = issues or []
        self.calls: list[tuple[str, str, object]] = []
        self.label_exists = label_exists

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path.endswith("/labels") and self.label_exists:
            raise urllib.error.HTTPError(path, 422, "exists", {}, None)
        if method == "GET":
            return self.issues
        if method == "POST" and path.endswith("/issues"):
            return {"number": 9}
        return {}


class CanaryIssueTests(unittest.TestCase):
    REPORT = {"mode": "canary", "status": "changed", "regressions": 1, "latest_commit": NEW,
              "title": "AES-SEC-003 unpinned canary (not evidence): 1 new finding(s)", "run_url": "https://run"}

    def test_opens_one_labelled_issue(self):
        api = FakeIssues()
        self.assertEqual(refresh.canary_issue(self.REPORT, "report", "o/r", api), "opened issue #9")
        created = [b for m, p, b in api.calls if m == "POST" and p == "/repos/o/r/issues"][0]
        self.assertEqual(created["labels"], [refresh.CANARY_LABEL])
        self.assertTrue(created["body"].startswith(refresh.CANARY_MARKER))

    def test_updates_the_existing_issue_instead_of_duplicating(self):
        existing = {"number": 4, "title": "old", "body": refresh.CANARY_MARKER + "\nold"}
        api = FakeIssues([existing], label_exists=False)
        self.assertEqual(refresh.canary_issue(self.REPORT, "report", "o/r", api), "updated issue #4")
        self.assertFalse([p for m, p, _ in api.calls if m == "POST" and p.endswith("/issues")])
        current = {"number": 4, "title": self.REPORT["title"], "body": refresh.CANARY_MARKER + "\nreport"}
        self.assertEqual(refresh.canary_issue(self.REPORT, "report", "o/r", FakeIssues([current])),
                         "issue #4 already current")

    def test_closes_the_issue_when_findings_clear(self):
        existing = {"number": 4, "title": "t", "body": refresh.CANARY_MARKER}
        api = FakeIssues([existing])
        result = refresh.canary_issue({**self.REPORT, "regressions": 0}, "report", "o/r", api)
        self.assertEqual(result, "closed issue #4")
        self.assertIn(("PATCH", "/repos/o/r/issues/4", {"state": "closed", "state_reason": "completed"}), api.calls)

    def test_other_issues_and_indeterminate_runs_are_left_alone(self):
        api = FakeIssues([{"number": 5, "body": "someone else's issue"}, {"number": 6, "pull_request": {},
                                                                         "body": refresh.CANARY_MARKER}])
        self.assertEqual(refresh.canary_issue({**self.REPORT, "regressions": 0}, "r", "o/r", api),
                         "no new violations; no issue")
        api = FakeIssues([{"number": 4, "body": refresh.CANARY_MARKER}])
        self.assertIn("indeterminate", refresh.canary_issue({**self.REPORT, "status": "indeterminate"}, "r", "o/r", api))
        self.assertFalse([c for c in api.calls if c[0] == "PATCH"])


class WorkflowTests(unittest.TestCase):
    WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/aes-sec-003-corpus-refresh.yml"

    def test_workflow_is_labelled_and_least_privilege(self):
        text = self.WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("not evidence", text.splitlines()[0])
        self.assertNotIn("pull_request_target", text)
        self.assertIn("permissions: {}", text)
        self.assertIn("--pr-opener ring-0", text)
        self.assertIn("automation/aes-sec-003-corpus-refresh", text)
        self.assertNotIn("secrets.", text)
        self.assertEqual(text.count("persist-credentials: false"), text.count("actions/checkout@"))

    def test_ring0_publishes_the_refresh_branch_into_dev_daily(self):
        config = json.loads((Path(__file__).resolve().parents[1] / "config/ring0.json").read_text())
        target = [t for t in config["automation_publishing"]["dlworrell/AEMS"]
                  if t["branch"] == "automation/aes-sec-003-corpus-refresh"][0]
        self.assertEqual(target["base"], "dev-daily")
        self.assertEqual(target["body_path"], refresh.REPORT_PATH)
        self.assertEqual(set(target["paths"]), {"config/aes-sec-003-seclists.json", refresh.REPORT_PATH})


if __name__ == "__main__":
    unittest.main()
