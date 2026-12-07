"""AES-SEC-003 corpus, commit-scan and workflow-lint detectors.

Every test is offline: a synthetic corpus with matching digests stands in for
SecLists. Credential-shaped strings are assembled at run time from fragments,
so this file never contains a complete token for any scanner to find.
"""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import dataclasses
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import aes_sec_003_commit_scan as scan  # noqa: E402
import aes_sec_003_corpus as corpus  # noqa: E402
import aes_sec_003_workflow_lint as lint  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
AWS = "AKIA" + "IOSFODNN7" + "EXAMPLE"  # AWS's documented example key id
GITHUB = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0" * 2
KEY_HEADER = "-----BEGIN " + "OPENSSH PRIVATE KEY" + "-----"
HIGH_ENTROPY = "q8Zr" + "T2vLx9" + "Pw4mKd7Ns1Yb"
WEAK = "let" + "me" + "in"
SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"

# Joined at run time so the commit scan does not read these as credentials.
FAKE_LISTS = {use: "\n".join(lines) + "\n" for use, lines in {
    "secret-keywords": ["api_key", "api_token", "client_secret", "password", "secret", "key", "email"],
    "common-passwords": ["123456", "password", "qwerty", WEAK, "change" + "me", "hun" + "ter2"],
    "unix-dotfiles": [".bash_history", ".htpasswd", ".ssh/authorized_keys", ".cobalt/alert/service.cgi?service=<x>"],
    "versioning-metafiles": ["HEAD", "README.md", ".git/config", ".svn/entries", "CVS/Root"],
    "db-backups": ["## comment", "dump.sql", "backup.sql.gz"],
}.items()}


def fake_corpus(directory: Path) -> corpus.Manifest:
    entries = []
    for use, text in FAKE_LISTS.items():
        path = f"fake/{use}.txt"
        target = directory / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        entries.append(corpus.ListEntry(use, path, hashlib.sha256(text.encode()).hexdigest(), ("test",)))
    return corpus.Manifest(commit="0" * 40, raw_base=corpus.ALLOWED_RAW_BASE, lists=tuple(entries))


def write_manifest(path: Path, manifest: corpus.Manifest) -> Path:
    """The manifest file for ``manifest``, in the layout parse_manifest reads."""
    path.write_text(json.dumps({
        "source": {"commit": manifest.commit, "raw_base": manifest.raw_base},
        "lists": [{"use": e.use, "path": e.path, "sha256": e.sha256, "checks": list(e.checks)}
                  for e in manifest.lists],
    }), encoding="utf-8")
    return path


def quietly(function, *args, **kwargs):
    """Call ``function``; return (result, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        result = function(*args, **kwargs)
    return result, out.getvalue(), err.getvalue()


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def new_repository(path: Path) -> Path:
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "t@example.invalid")
    git(path, "config", "user.name", "t")
    git(path, "config", "commit.gpgsign", "false")
    return path


class CorpusManifestTests(unittest.TestCase):
    def test_aems_manifest_is_pinned(self):
        manifest = corpus.load_manifest()
        self.assertRegex(manifest.commit, r"^[0-9a-f]{40}$")
        self.assertEqual(manifest.raw_base, corpus.ALLOWED_RAW_BASE)
        for entry in manifest.lists:
            self.assertRegex(entry.sha256, r"^[0-9a-f]{64}$")
            self.assertTrue(set(entry.checks) <= {"commit-scan", "hostile-input"}, entry.path)
        for use in ("secret-keywords", "common-passwords", "unix-dotfiles", "versioning-metafiles", "db-backups"):
            self.assertIn("commit-scan", manifest.entry(use).checks)

    def test_unsafe_paths_are_refused(self):
        for path in ("../etc/passwd", "/etc/passwd", "Fuzzing/../../x", "a\\b", "a/./b", "", "x\x00y"):
            with self.subTest(path=path), self.assertRaises(corpus.CorpusError):
                corpus._safe_relative(path)

    def test_branch_or_foreign_host_is_refused(self):
        for commit, base in (("master", corpus.ALLOWED_RAW_BASE), ("a" * 40, "https://example.com/SecLists")):
            data = {"source": {"commit": commit, "raw_base": base},
                    "lists": [{"use": "x", "path": "a.txt", "sha256": "0" * 64, "checks": ["t"]}]}
            with self.subTest(commit=commit, base=base), self.assertRaises(corpus.CorpusError):
                corpus.parse_manifest(data)

    def test_duplicate_and_empty_manifests_are_refused(self):
        entry = {"use": "x", "path": "a.txt", "sha256": "0" * 64}
        source = {"commit": "a" * 40, "raw_base": corpus.ALLOWED_RAW_BASE}
        for lists in ([], [entry, entry], [{**entry, "sha256": "ABC"}]):
            with self.subTest(lists=lists), self.assertRaises(corpus.CorpusError):
                corpus.parse_manifest({"source": source, "lists": lists})


class ManifestSelectionTests(unittest.TestCase):
    """Which manifest a run uses: an explicit path, then $AES_SEC_003_MANIFEST, then the committed one."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.tmp = Path(self._dir.name)
        base = fake_corpus(self.tmp / "corpus")
        self.explicit = write_manifest(self.tmp / "explicit.json", dataclasses.replace(base, commit="a" * 40))
        self.environment = write_manifest(self.tmp / "environment.json", dataclasses.replace(base, commit="b" * 40))
        committed = json.loads(corpus.MANIFEST.read_text(encoding="utf-8"))
        self.committed = committed["source"]["commit"]
        self.assertNotIn(self.committed, ("a" * 40, "b" * 40))
        # Each test sets exactly the variables it needs; the corpus location never comes from outside.
        patcher = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.tmp / "cache")})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in (corpus.MANIFEST_ENVIRONMENT, corpus.ENVIRONMENT):
            os.environ.pop(name, None)

    def test_load_manifest_precedence(self):
        self.assertEqual(corpus.load_manifest().commit, self.committed)  # neither set
        self.assertEqual(corpus.load_manifest(self.explicit).commit, "a" * 40)
        os.environ[corpus.MANIFEST_ENVIRONMENT] = str(self.environment)
        self.assertEqual(corpus.load_manifest().commit, "b" * 40)  # the environment replaces the committed one
        self.assertEqual(corpus.load_manifest(self.explicit).commit, "a" * 40)  # an explicit path wins
        os.environ[corpus.MANIFEST_ENVIRONMENT] = ""
        self.assertEqual(corpus.load_manifest().commit, self.committed)  # empty means unset

    def test_unreadable_environment_manifest_is_refused_not_skipped(self):
        os.environ[corpus.MANIFEST_ENVIRONMENT] = str(self.tmp / "missing.json")
        with self.assertRaisesRegex(corpus.CorpusError, "^cannot read "):
            corpus.load_manifest()

    def test_cli_manifest_option_falls_back_to_the_environment_then_the_committed_manifest(self):
        def cache_path(*extra: str) -> str:
            code, out, err = quietly(corpus.main, ["path", *extra])
            self.assertEqual((code, err), (corpus.PASS, ""))
            return out.strip()

        seclists = self.tmp / "cache" / "aems" / "seclists"
        self.assertEqual(cache_path(), str(seclists / self.committed))
        self.assertEqual(cache_path("--manifest", str(self.explicit)), str(seclists / ("a" * 40)))
        os.environ[corpus.MANIFEST_ENVIRONMENT] = str(self.environment)
        self.assertEqual(cache_path(), str(seclists / ("b" * 40)))
        self.assertEqual(cache_path("--manifest", str(self.explicit)), str(seclists / ("a" * 40)))

    def test_corpus_dir_follows_the_selected_manifest(self):
        os.environ[corpus.MANIFEST_ENVIRONMENT] = str(self.environment)
        self.assertEqual(corpus.corpus_dir(), self.tmp / "cache" / "aems" / "seclists" / ("b" * 40))
        os.environ[corpus.ENVIRONMENT] = str(self.tmp / "pinned")
        self.assertEqual(corpus.corpus_dir(), self.tmp / "pinned")  # $AES_SEC_003_CORPUS names the directory


class CorpusFetchTests(unittest.TestCase):
    def test_digest_mismatch_is_refused_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = fake_corpus(Path(directory) / "src")
            dest = Path(directory) / "dest"
            with self.assertRaises(corpus.CorpusError):
                corpus.fetch(manifest, dest, download=lambda url: b"tampered\n")
            self.assertFalse(any(dest.rglob("*.txt")))

    def test_fetch_requests_only_the_pinned_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "src"
            manifest = fake_corpus(source)
            urls: list[str] = []

            def download(url: str) -> bytes:
                urls.append(url)
                return (source / url.split(f"/{manifest.commit}/", 1)[1]).read_bytes()

            corpus.fetch(manifest, Path(directory) / "dest", download=download)
            self.assertEqual(len(urls), len(manifest.lists))
            self.assertTrue(all(u.startswith(f"{corpus.ALLOWED_RAW_BASE}/{manifest.commit}/") for u in urls))

    def test_tampered_cache_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = fake_corpus(root)
            self.assertEqual(corpus.verify(manifest, root), ([], []))
            (root / manifest.lists[0].path).write_text("swapped\n", encoding="utf-8")
            self.assertEqual(corpus.verify(manifest, root)[1], [manifest.lists[0].path])
            with self.assertRaises(corpus.CorpusError):
                corpus.read_list(manifest.lists[0].use, dest=root, manifest=manifest)

    def test_comment_lines_are_kept_only_on_request(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = fake_corpus(Path(directory))
            plain = corpus.read_list("db-backups", dest=Path(directory), manifest=manifest)
            raw = corpus.read_list("db-backups", dest=Path(directory), manifest=manifest, keep_comments=True)
            self.assertNotIn("## comment", plain)
            self.assertIn("## comment", raw)


class CorpusDigestOutcomeTests(unittest.TestCase):
    """A digest mismatch while fetching or reading a list is indeterminate (docs: Outcomes)."""

    def test_fetch_of_a_mismatched_download_is_indeterminate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest_path = write_manifest(root / "manifest.json", fake_corpus(root / "src"))
            dest = root / "dest"
            with mock.patch.object(corpus.urllib.request, "urlopen", return_value=io.BytesIO(b"tampered\n")):
                code, out, err = quietly(corpus.main, ["fetch", "--dest", str(dest), "--manifest", str(manifest_path)])
            self.assertEqual(code, corpus.INDETERMINATE)
            self.assertEqual(out, "")
            self.assertTrue(err.startswith("indeterminate: ") and "does not match the pinned" in err, err)
            self.assertFalse(any(dest.rglob("*.txt")))

    def test_commit_scan_reading_a_mismatched_list_is_indeterminate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = new_repository(root / "repo")
            (repo / "app.py").write_text("print('hello')\n", encoding="utf-8")
            git(repo, "add", ".")
            git(repo, "commit", "-q", "-m", "clean")
            corpus_dir = root / "corpus"
            manifest = fake_corpus(corpus_dir)
            arguments = [str(repo), "--tree", "--corpus", str(corpus_dir), "--format", "json"]
            with mock.patch.dict(os.environ, {corpus.MANIFEST_ENVIRONMENT: str(
                    write_manifest(root / "manifest.json", manifest))}):
                self.assertEqual(quietly(scan.main, arguments)[0], 0)  # control: the intact corpus passes
                (corpus_dir / manifest.lists[0].path).write_text("swapped\n", encoding="utf-8")
                code, out, _ = quietly(scan.main, arguments)
            self.assertEqual(code, 2)
            report = json.loads(out)
            self.assertEqual(report["outcome"], "indeterminate")
            self.assertIn("does not match its pinned SHA-256", json.dumps(report))


class CorpusCliExitCodeTests(unittest.TestCase):
    """``aes_sec_003_corpus.py verify``: 0 pass, 1 digest mismatch, 2 missing (module docstring)."""

    def verify(self, dest: Path, manifest_path: Path) -> tuple[int, str, str]:
        return quietly(corpus.main, ["verify", "--dest", str(dest), "--manifest", str(manifest_path)])

    def test_verify_exit_codes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = fake_corpus(root / "cache")
            manifest_path = write_manifest(root / "manifest.json", manifest)
            code, out, err = self.verify(root / "cache", manifest_path)
            self.assertEqual((code, err), (corpus.PASS, ""))
            self.assertIn(f"pass: all {len(manifest.lists)} pinned SecLists files verified", out)

            tampered, absent = manifest.lists[0].path, manifest.lists[1].path
            (root / "cache" / tampered).write_text("swapped\n", encoding="utf-8")
            code, _, err = self.verify(root / "cache", manifest_path)
            self.assertEqual(code, corpus.VIOLATION)
            self.assertEqual(err, f"violation: {tampered} does not match its pinned SHA-256\n")

            (root / "cache" / absent).unlink()  # a mismatch and a missing list: the mismatch decides
            code, _, err = self.verify(root / "cache", manifest_path)
            self.assertEqual(code, corpus.VIOLATION)
            self.assertIn(f"indeterminate: {absent} is not fetched", err)

            code, out, err = self.verify(root / "empty", manifest_path)  # nothing fetched at all
            self.assertEqual((code, out), (corpus.INDETERMINATE, ""))
            self.assertEqual(err.count("is not fetched"), len(manifest.lists))
            self.assertNotIn("violation", err)

    def test_unreadable_manifest_is_indeterminate(self):
        with tempfile.TemporaryDirectory() as directory:
            code, _, err = self.verify(Path(directory), Path(directory) / "missing.json")
            self.assertEqual(code, corpus.INDETERMINATE)
            self.assertTrue(err.startswith("indeterminate: cannot read "), err)


class CommitRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._dir = tempfile.TemporaryDirectory()
        root = Path(cls._dir.name)
        cls.rules = scan.Rules(dest=root, manifest=fake_corpus(root))

    @classmethod
    def tearDownClass(cls):
        cls._dir.cleanup()

    def hits(self, line: str) -> set[str]:
        return {f.rule for f in scan.scan_line(self.rules, "f.py", 1, line)}

    def test_tokens_are_found_and_never_echoed(self):
        for line in (f'aws = "{AWS}"', f"export GH={GITHUB}", KEY_HEADER):
            with self.subTest(line=line[:12]):
                findings = scan.scan_line(self.rules, "f.py", 1, line)
                self.assertIn("token", {f.rule for f in findings})
                secret = line.split("=")[-1].strip('" ')
                result = scan.Result("violation", "t", findings, [])
                for output_format in ("markdown", "json", "github"):
                    self.assertNotIn(secret, scan.render(result, "r", output_format))

    def test_weak_credentials_from_the_password_list(self):
        self.assertIn("weak-credential", self.hits('DB_PASSWORD = "' + WEAK + '"'))
        self.assertIn("weak-credential", self.hits('{"password": "' + "change" + "me" + '"}'))
        self.assertNotIn("weak-credential", self.hits('label = "' + WEAK + '"'))

    def test_high_entropy_secret_assignments(self):
        self.assertIn("secret-assignment", self.hits(f'client_secret = "{HIGH_ENTROPY}"'))
        self.assertIn("secret-assignment", self.hits(f"API_TOKEN: '{HIGH_ENTROPY}'"))

    def test_references_and_placeholders_are_not_secrets(self):
        for line in ('client_secret = "${{ secrets.CLIENT_SECRET }}"', 'api_key = os.environ["API_KEY"]',
                     'api_key = "<your key here>"', 'secret = "xxxxxxxxxxxxxxxx"', 'password = "${PASSWORD}"',
                     f'key = "{HIGH_ENTROPY}"', 'secret_use = "variable_time_reference"'):
            with self.subTest(line=line):
                self.assertEqual(self.hits(line), set())

    def test_sensitive_file_names(self):
        for path in (".env", "deploy/id_rsa", "server/.htpasswd", "home/.bash_history", "a/.git/config",
                     "x/.ssh/authorized_keys", "backup/dump.sql", "certs/tls.pem", "keys/release.p12"):
            with self.subTest(path=path):
                self.assertTrue(scan.scan_path(self.rules, path))
        for path in ("README.md", "HEAD", "docs/index.md", ".gitignore", "src/config.py", "scripts/key_rotation.py"):
            with self.subTest(path=path):
                self.assertFalse(scan.scan_path(self.rules, path))


class WaiverTests(unittest.TestCase):
    def test_waivers_need_owner_reason_and_future_expiry(self):
        today = dt.date(2026, 12, 3)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "waivers.json"
            path.write_text(json.dumps({"waivers": [{
                "rule": "sensitive-file", "path": "fixtures/*", "owner": "o", "reason": "fixture", "expires": "2027-01-01",
            }]}), encoding="utf-8")
            entries, problems = scan.load_waivers(path, today)
            self.assertEqual((len(entries), problems), (1, []))
            self.assertTrue(scan.waived(scan.Finding("sensitive-file", "fixtures/.env", 0, ".env", "s"), entries))
            self.assertFalse(scan.waived(scan.Finding("token", "fixtures/.env", 1, "jwt", "s"), entries))
            for waiver in ({"rule": "token", "path": "*", "owner": "o", "reason": "r", "expires": "2026-01-01"},
                           {"rule": "token", "path": "*"},
                           {"rule": "token", "path": "*", "owner": "o", "reason": "r", "expires": "soon"}):
                with self.subTest(waiver=waiver):
                    path.write_text(json.dumps({"waivers": [waiver]}), encoding="utf-8")
                    entries, problems = scan.load_waivers(path, today)
                    self.assertEqual(entries, [])
                    self.assertEqual([p.rule for p in problems], ["expired-waiver"])

    def test_malformed_waiver_file_is_indeterminate(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "waivers.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                scan.load_waivers(path)


class CommitRangeTests(unittest.TestCase):
    def test_only_what_the_range_adds_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = new_repository(Path(directory) / "repo")
            corpus_dir = Path(directory) / "corpus"
            rules = scan.Rules(dest=corpus_dir, manifest=fake_corpus(corpus_dir))
            (repo / "old.py").write_text(f'aws = "{AWS}"\n', encoding="utf-8")  # pre-existing: not in range
            git(repo, "add", ".")
            git(repo, "commit", "-q", "-m", "base")
            base = git(repo, "rev-parse", "HEAD")
            (repo / "old.py").write_text("aws = None\n", encoding="utf-8")  # removal: not reported
            (repo / "new.py").write_text('DB_PASSWORD = "' + WEAK + f'"\ntoken = "{GITHUB}"\n', encoding="utf-8")
            (repo / ".env").write_text("A=1\n", encoding="utf-8")
            git(repo, "add", ".")
            git(repo, "commit", "-q", "-m", f"add config\n\ndebug key {KEY_HEADER}")
            result = scan.scan(repo, rules, base=base, head="HEAD")
            located = {(f.rule, f.path) for f in result.findings}
            self.assertEqual(result.outcome, "violation")
            self.assertIn(("weak-credential", "new.py"), located)
            self.assertIn(("token", "new.py"), located)
            self.assertIn(("sensitive-file", ".env"), located)
            self.assertTrue(any(f.rule == "token" and f.path.startswith("commit ") for f in result.findings))
            self.assertNotIn("old.py", {f.path for f in result.findings})

            tree = scan.scan(repo, rules, tree=True)
            self.assertNotIn("old.py", {f.path for f in tree.findings})
            self.assertIn(("token", "new.py"), {(f.rule, f.path) for f in tree.findings})

            waivers = repo / scan.DEFAULT_WAIVERS
            waivers.parent.mkdir(parents=True)
            waivers.write_text(json.dumps({"waivers": [{
                "rule": "sensitive-file", "path": ".env", "owner": "o", "reason": "synthetic", "expires": "2999-01-01",
            }]}), encoding="utf-8")
            waived = scan.scan(repo, rules, base=base, head="HEAD")
            self.assertNotIn(("sensitive-file", ".env"), {(f.rule, f.path) for f in waived.findings})
            self.assertEqual(len(waived.waived), 1)

    def test_unknown_base_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = new_repository(Path(directory) / "repo")
            corpus_dir = Path(directory) / "corpus"
            rules = scan.Rules(dest=corpus_dir, manifest=fake_corpus(corpus_dir))
            for base in ("0" * 40, "f" * 40, ""):
                with self.subTest(base=base), self.assertRaises(RuntimeError):
                    scan.scan(repo, rules, base=base)

    def test_missing_corpus_is_indeterminate(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = new_repository(Path(directory) / "repo")
            code = scan.main([str(repo), "--tree", "--corpus", str(Path(directory) / "absent"), "--format", "json"])
            self.assertEqual(code, 2)
            self.assertEqual(scan.main([str(repo), "--tree", "--corpus", str(Path(directory) / "absent"),
                                        "--format", "json", "--report-only"]), 0)


HEADER = "name: t\non:\n  pull_request:\npermissions:\n  contents: read\n"


def job(steps: str, extra: str = "") -> str:
    return f"jobs:\n  j:\n    runs-on: ubuntu-latest\n{extra}    steps:\n{steps}"


class WorkflowReaderTests(unittest.TestCase):
    def test_reads_the_workflow_subset(self):
        text = (
            "name: t\n"
            "on:\n  push:\n    branches: [main, 'dev-daily']\n  workflow_dispatch:\n"
            "permissions: {}\n"
            "jobs:\n"
            "  a:\n    runs-on: ubuntu-24.04  # comment\n"
            "    steps:\n"
            "      - name: \"quoted: colon\"\n        run: |\n          echo one\n\n          echo '#two'\n"
            "      -\n        uses: x/y@" + SHA + "\n        with:\n          persist-credentials: false\n"
            "      - run: >-\n          a\n          b\n"
            "    needs:\n    - b\n"
        )
        document = lint.load_workflow(text)
        self.assertEqual(document["on"]["push"]["branches"], ["main", "dev-daily"])
        self.assertIsNone(document["on"]["workflow_dispatch"])
        self.assertEqual(document["permissions"], {})
        steps = document["jobs"]["a"]["steps"]
        self.assertEqual(steps[0]["name"], "quoted: colon")
        self.assertEqual(steps[0]["run"], "echo one\n\necho '#two'")
        self.assertIs(steps[1]["with"]["persist-credentials"], False)
        self.assertEqual(steps[2]["run"], "a b")
        self.assertEqual(document["jobs"]["a"]["needs"], ["b"])
        self.assertEqual(document["jobs"]["a"]["runs-on"], "ubuntu-24.04")

    def test_unsupported_yaml_is_indeterminate(self):
        for text in ("on: &a push\njobs: {}\n", "x: !tag y\n", "a:\n\tb: 1\n", "a: [1,\n  2]\n", "a:\n  b: 1\n c: 2\n"):
            with self.subTest(text=text):
                findings = lint.lint_text(text, "w.yml")
                self.assertEqual([f.severity for f in findings], ["indeterminate"])

    def test_every_aems_workflow_and_action_is_readable(self):
        paths = sorted((ROOT / ".github").rglob("*.yml"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=path.name):
                self.assertIsInstance(lint.load_workflow(path.read_text(encoding="utf-8")), dict)


class WorkflowRuleTests(unittest.TestCase):
    def rules(self, body: str, severity: str = "violation") -> set[str]:
        return {f.rule for f in lint.lint_text(body, "w.yml") if f.severity == severity}

    def test_clean_workflow_passes(self):
        body = HEADER + job(f"      - uses: actions/checkout@{SHA}\n        with:\n          persist-credentials: false\n"
                            "      - run: echo \"$TITLE\"\n        env:\n          TITLE: ${{ github.event.pull_request.title }}\n")
        self.assertEqual(self.rules(body), set())
        self.assertEqual(self.rules(body, "advisory"), set())

    def test_privileged_triggers(self):
        for trigger in ("pull_request_target", "workflow_run"):
            with self.subTest(trigger=trigger):
                body = f"on:\n  {trigger}:\npermissions:\n  contents: read\n" + job("      - run: true\n")
                self.assertIn("privileged-trigger", self.rules(body))
        self.assertIn("privileged-trigger", self.rules("on: [push, pull_request_target]\npermissions: {}\n"
                                                       + job("      - run: true\n")))

    def test_unpinned_actions(self):
        for ref in ("actions/checkout@v4", "actions/checkout@main", "evil/action@" + SHA[:7]):
            with self.subTest(ref=ref):
                self.assertIn("unpinned-action", self.rules(HEADER + job(f"      - uses: {ref}\n")))
        reusable = HEADER + "jobs:\n  r:\n    uses: dlworrell/AEMS/.github/workflows/x.yml@main\n"
        self.assertIn("unpinned-action", self.rules(reusable))
        self.assertEqual(self.rules(HEADER + job("      - uses: ./local/action\n")), set())

    def test_expression_injection_in_run(self):
        for context in ("github.event.pull_request.title", "github.event.issue.body", "github.head_ref",
                        "github.event.comment.body", "github.event.pull_request.head.ref",
                        "inputs.version", "github.event.commits[0].message"):
            with self.subTest(context=context):
                body = HEADER + job(f"      - run: echo \"${{{{ {context} }}}}\"\n")
                self.assertIn("expression-injection", self.rules(body))
        safe = HEADER + job("      - run: git diff ${{ github.event.pull_request.base.sha }}\n")
        self.assertNotIn("expression-injection", self.rules(safe))

    def test_typed_inputs_are_advisory(self):
        typed = ("on:\n  workflow_dispatch:\n    inputs:\n      strict:\n        type: boolean\n"
                 "      level:\n        type: choice\n        options: [a, b]\n      label:\n        type: string\n"
                 "permissions:\n  contents: read\n")
        body = typed + job("      - run: scan ${{ inputs.strict }} ${{ github.event.inputs.level || 'a' }}\n")
        self.assertEqual(self.rules(body), set())
        self.assertEqual(self.rules(body, "advisory"), {"typed-input-expression"})
        free = typed + job("      - run: echo ${{ inputs.label }}\n")
        self.assertIn("expression-injection", self.rules(free))
        mixed = typed + job("      - run: echo ${{ inputs.strict && github.head_ref }}\n")
        self.assertIn("expression-injection", self.rules(mixed))

    def test_permissions(self):
        self.assertIn("missing-permissions", self.rules("on: push\n" + job("      - run: true\n")))
        self.assertIn("missing-permissions", self.rules("on: push\npermissions: write-all\n" + job("      - run: true\n")))

    def test_pipe_to_shell(self):
        for script in ("curl -fsSL https://x.example/i.sh | bash", "wget -qO- https://x.example/i | sudo sh"):
            with self.subTest(script=script):
                self.assertIn("pipe-to-shell", self.rules(HEADER + job(f"      - run: {script}\n")))

    def test_advisories(self):
        body = HEADER + job(f"      - uses: actions/checkout@{SHA}\n      - run: echo ${{{{ secrets.DEPLOY_KEY }}}} > /dev/null\n")
        self.assertEqual(self.rules(body, "advisory"), {"persisted-credentials", "pr-secrets"})
        gated = HEADER + job("      - run: true\n        env:\n          K: ${{ secrets.K }}\n",
                             "    if: github.event_name != 'pull_request'\n")
        self.assertNotIn("pr-secrets", self.rules(gated, "advisory"))


class WorkflowLintCliExitCodeTests(unittest.TestCase):
    """``aes_sec_003_workflow_lint.py``: 0 pass, 1 violation, 2 indeterminate; --report-only exits 0."""

    CLEAN = HEADER + job(f"      - uses: actions/checkout@{SHA}\n        with:\n          persist-credentials: false\n")
    VIOLATING = HEADER + job("      - uses: actions/checkout@v4\n        with:\n          persist-credentials: false\n")
    UNPARSEABLE = "on: &a push\njobs: {}\n"

    def lint(self, workflows: dict[str, str], *extra: str) -> tuple[int, dict]:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            (root / ".github" / "workflows").mkdir(parents=True)
            for name, text in workflows.items():
                (root / ".github" / "workflows" / name).write_text(text, encoding="utf-8")
            code, out, _ = quietly(lint.main, [str(root), "--repo-name", "t/r", "--format", "json", *extra])
        return code, json.loads(out)

    def test_exit_codes_with_and_without_report_only(self):
        cases = {
            "clean": ({"a.yml": self.CLEAN}, 0, "pass"),
            "violating": ({"a.yml": self.CLEAN, "b.yml": self.VIOLATING}, 1, "violation"),
            "unparseable": ({"a.yml": self.CLEAN, "c.yml": self.UNPARSEABLE}, 2, "indeterminate"),
            "violating and unparseable": ({"b.yml": self.VIOLATING, "c.yml": self.UNPARSEABLE}, 2, "indeterminate"),
        }
        for label, (workflows, expected_code, expected_outcome) in cases.items():
            with self.subTest(label):
                code, report = self.lint(workflows)
                self.assertEqual((code, report["outcome"]), (expected_code, expected_outcome))
                self.assertEqual(report["workflows"], len(workflows))
                code, report = self.lint(workflows, "--report-only")
                self.assertEqual((code, report["outcome"]), (0, expected_outcome))  # outcome kept, exit 0

    def test_violation_detail_reaches_the_report(self):
        _, report = self.lint({"b.yml": self.VIOLATING})
        self.assertEqual({(f["severity"], f["rule"]) for f in report["findings"]}, {("violation", "unpinned-action")})


ACTION_STUB = """import json, os, sys
from pathlib import Path
name = Path(sys.argv[0]).stem
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps([name, sys.argv[1:], os.environ.get("AES_SEC_003_CORPUS")]) + "\\n")
if "--report-only" in sys.argv:
    sys.exit(0)
print(name + " report")
sys.exit(json.loads(os.environ["STUB_EXITS"]).get(name, 0))
"""
CHECK_SCRIPTS = ("aes_sec_003_corpus", "aes_sec_003_commit_scan", "aes_sec_003_workflow_lint")


class CompositeActionTests(unittest.TestCase):
    """The composite action's step script, run as GitHub runs ``shell: bash`` (``-eo pipefail``).

    The three check scripts are stubs with chosen exit codes, so each case isolates the action's own
    logic: a failing check never aborts the step, unusable bases fall back to a tree scan, an invalid
    mode is refused, and enforce exits with the worst status.
    """

    @classmethod
    def setUpClass(cls):
        document = lint.load_workflow((ROOT / ".github/actions/aes-sec-003/action.yml").read_text(encoding="utf-8"))
        cls.script = document["runs"]["steps"][0]["run"]
        cls.inputs = document["runs"]["steps"][0]["env"]

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.root = Path(self._dir.name)
        action = self.root / "aems" / ".github" / "actions" / "aes-sec-003"
        action.mkdir(parents=True)
        self.action_path = action
        (self.root / "aems" / "scripts").mkdir()
        for name in CHECK_SCRIPTS:
            (self.root / "aems" / "scripts" / f"{name}.py").write_text(ACTION_STUB, encoding="utf-8")
        self.repo = new_repository(self.root / "repo")
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "a")
        self.head = git(self.repo, "rev-parse", "HEAD")
        self.runs = 0

    def run_step(self, mode="report-only", base="", exits=None, waivers="", repository="", script=None):
        """Run the step; return (exit status, stdout, outcomes.md lines, GITHUB_OUTPUT text, stub calls)."""
        self.runs += 1
        work = self.root / f"run{self.runs}"
        work.mkdir()
        step = work / "step.sh"
        step.write_text(script if script is not None else self.script, encoding="utf-8")
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(work),
            "GITHUB_ACTION_PATH": str(self.action_path), "GITHUB_OUTPUT": str(work / "github-output"),
            "GITHUB_STEP_SUMMARY": str(work / "summary.md"), "GITHUB_REPOSITORY": "dlworrell/demo",
            "RUNNER_TEMP": str(work), "STUB_LOG": str(work / "calls.jsonl"), "STUB_EXITS": json.dumps(exits or {}),
            "AEMS_SCAN_ROOT": str(self.repo), "AEMS_REPOSITORY": repository, "AEMS_BASE": base,
            "AEMS_HEAD": "HEAD", "AEMS_WAIVERS": waivers, "AEMS_MODE": mode, "AEMS_OUTPUT_DIRECTORY": str(work / "out"),
        }
        process = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", str(step)], cwd=work, env=env,
                                 capture_output=True, text=True, timeout=120)
        outcomes = work / "out" / "outcomes.md"
        output = work / "github-output"
        calls = work / "calls.jsonl"
        self.summary = (work / "summary.md").read_text(encoding="utf-8") if (work / "summary.md").exists() else ""
        return (process.returncode, process.stdout,
                outcomes.read_text(encoding="utf-8").splitlines() if outcomes.exists() else [],
                output.read_text(encoding="utf-8") if output.exists() else "",
                [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()] if calls.exists() else [])

    def test_step_reads_every_input_it_declares(self):
        self.assertEqual(set(self.inputs), {"AEMS_SCAN_ROOT", "AEMS_REPOSITORY", "AEMS_BASE", "AEMS_HEAD",
                                            "AEMS_WAIVERS", "AEMS_MODE", "AEMS_OUTPUT_DIRECTORY"})

    def test_failing_checks_do_not_abort_the_step_under_bash_e(self):
        code, _, outcomes, output, calls = self.run_step(exits={"aes_sec_003_commit_scan": 1,
                                                                "aes_sec_003_workflow_lint": 2})
        self.assertEqual(code, 0)
        self.assertEqual(outcomes, ["- **corpus**: pass (exit 0, mode report-only)",
                                    "- **tree scan**: violation (exit 1, mode report-only)",
                                    "- **workflow lint**: indeterminate (exit 2, mode report-only)"])
        self.assertEqual(output, "outcome=indeterminate\n")
        self.assertEqual([c[0] for c in calls], ["aes_sec_003_corpus"] + ["aes_sec_003_commit_scan"] * 3
                         + ["aes_sec_003_workflow_lint"] * 3)
        self.assertEqual({c[2] for c in calls}, {str(self.root / f"run{self.runs}" / "aems-aes-sec-003-corpus")})
        self.assertTrue(self.summary.startswith("## AES-SEC-003: indeterminate (report-only)\n"))
        # Control: without the step's `set +e`, the first failing check would abort it (the bug fixed).
        code, _, outcomes, output, calls = self.run_step(
            exits={"aes_sec_003_commit_scan": 1}, script=self.script.replace("set +e -uo pipefail", "set -uo pipefail"))
        self.assertNotEqual(code, 0)
        self.assertEqual((len(outcomes), output), (1, ""))
        self.assertNotIn("aes_sec_003_workflow_lint", [c[0] for c in calls])

    def test_failed_corpus_fetch_is_recorded_and_the_checks_still_run(self):
        code, _, outcomes, output, calls = self.run_step(exits={"aes_sec_003_corpus": 2})
        self.assertEqual(code, 0)
        self.assertEqual(outcomes[0], "- **corpus**: indeterminate (exit 2, mode report-only)")
        self.assertEqual(len(outcomes), 3)
        self.assertEqual(output, "outcome=indeterminate\n")

    def test_unusable_bases_fall_back_to_a_tree_scan(self):
        cases = {"empty": "", "all zero": "0" * 40, "unknown commit": "f" * 40, "not a SHA": "main",
                 "short SHA": self.head[:12]}
        for label, base in cases.items():
            with self.subTest(label):
                code, _, outcomes, _, calls = self.run_step(base=base)
                self.assertEqual(code, 0)
                self.assertEqual(outcomes[1], "- **tree scan**: pass (exit 0, mode report-only)")
                scans = [c[1] for c in calls if c[0] == "aes_sec_003_commit_scan"]
                self.assertTrue(all("--tree" in a and "--base" not in a for a in scans), scans)
        code, _, outcomes, _, calls = self.run_step(base=self.head)
        self.assertEqual(outcomes[1], "- **commit scan**: pass (exit 0, mode report-only)")
        scan_args = [c[1] for c in calls if c[0] == "aes_sec_003_commit_scan"][0]
        self.assertEqual(scan_args, [str(self.repo), "--repo-name", "dlworrell/demo", "--base", self.head,
                                     "--head", "HEAD", "--format", "json"])

    def test_invalid_mode_is_refused_before_any_check(self):
        for mode in ("enforcing", "", "Enforce"):
            with self.subTest(mode=mode):
                code, stdout, outcomes, output, calls = self.run_step(mode=mode)
                self.assertEqual(code, 2)
                self.assertIn("::error title=AES-SEC-003::mode must be report-only or enforce", stdout)
                self.assertEqual((outcomes, output, calls), ([], "", []))

    def test_enforce_exits_with_the_worst_status(self):
        cases = [
            ({}, 0, "pass"),
            ({"aes_sec_003_commit_scan": 1}, 1, "violation"),
            ({"aes_sec_003_workflow_lint": 2}, 2, "indeterminate"),
            ({"aes_sec_003_commit_scan": 1, "aes_sec_003_workflow_lint": 2}, 2, "indeterminate"),
            ({"aes_sec_003_corpus": 3}, 2, "indeterminate"),  # any status above 1 counts as 2
        ]
        for exits, expected, outcome in cases:
            with self.subTest(exits=exits):
                code, _, outcomes, output, _ = self.run_step(mode="enforce", exits=exits)
                self.assertEqual(code, expected)
                self.assertEqual(output, f"outcome={outcome}\n")
                self.assertEqual(len(outcomes), 3)
                self.assertTrue(all(line.endswith(", mode enforce)") for line in outcomes))
                code, _, _, output, _ = self.run_step(mode="report-only", exits=exits)
                self.assertEqual((code, output), (0, f"outcome={outcome}\n"))
        self.assertIn("- **corpus**: indeterminate (exit 3, mode enforce)", self.run_step("enforce", exits={
            "aes_sec_003_corpus": 3})[2])

    def test_waivers_and_repository_name_reach_the_commit_scan(self):
        _, _, _, _, calls = self.run_step(waivers="docs/w.json", repository="dlworrell/other")
        scan_args = [c[1] for c in calls if c[0] == "aes_sec_003_commit_scan"][0]
        self.assertEqual(scan_args, [str(self.repo), "--repo-name", "dlworrell/other", "--waivers",
                                     f"{self.repo}/docs/w.json", "--tree", "--format", "json"])
        lint_args = [c[1] for c in calls if c[0] == "aes_sec_003_workflow_lint"][0]
        self.assertEqual(lint_args, [str(self.repo), "--repo-name", "dlworrell/other", "--format", "json"])


class AemsBaselineTests(unittest.TestCase):
    def test_aems_workflows_have_no_violations(self):
        outcome, count, findings = lint.lint_repository(ROOT)
        bad = [f for f in findings if f.severity != "advisory"]
        self.assertGreater(count, 0)
        self.assertEqual((outcome, bad), ("pass", []), "\n".join(f"{f.rule} {f.where}: {f.detail}" for f in bad))


class RepositoryInventoryTests(unittest.TestCase):
    def test_inventory_classifies_every_repository_once(self):
        data = json.loads((ROOT / "config" / "aes-sec-003-repositories.json").read_text(encoding="utf-8"))
        self.assertEqual(data["standard"], "AES-SEC-003")
        self.assertFalse(data["policy"]["blocking_enforcement"])
        names = [entry["full_name"] for entry in data["repositories"]]
        self.assertEqual(len(names), len(set(names)))
        allowed = set(data["policy"]["adoption_values"])
        for entry in data["repositories"]:
            with self.subTest(repository=entry["full_name"]):
                self.assertIn(entry["adoption"], allowed)
                self.assertTrue(entry["rationale"].strip())


if __name__ == "__main__":
    unittest.main()
