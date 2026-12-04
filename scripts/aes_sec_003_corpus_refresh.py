#!/usr/bin/env python3
"""Refresh the pinned AES-SEC-003 SecLists corpus, or run the unpinned canary.

    aes_sec_003_corpus_refresh.py refresh [--write] [--target SHA] ...
        Resolve SecLists' latest default-branch commit, download every listed
        file at it, and compare each SHA-256 with the pin. Report each file as
        unchanged, changed (lines added and removed) or deleted/moved upstream,
        list new candidate lists in the same directories, and run the
        AES-SEC-003 checks against the pinned and the new corpus. With --write,
        rewrite only the commit, committed date and digests in the manifest.
        Exit 0: unchanged, no relevant change, or changed; 1: blocked (a listed
        file was deleted or moved upstream, so the manifest is not rewritten);
        2: indeterminate (SecLists could not be read or verified).

    aes_sec_003_corpus_refresh.py canary ...
        The same assessment, report-only. It never writes the manifest and
        always exits 0. UNPINNED CANARY, NOT EVIDENCE: only the pinned run is
        evidence under AES-SEC-003.

    aes_sec_003_corpus_refresh.py canary-issue --report FILE
        Open, update or close the single canary issue from a canary report,
        with GITHUB_TOKEN and GITHUB_REPOSITORY.

SecLists is read with ``git ls-remote`` and a tree-only, depth-1 fetch from
github.com (no API, no blobs), and file bytes from raw.githubusercontent.com.
Every downloaded file is checked against the Git blob id of the tree it came
from, so a report names exactly the bytes it tested. The manifest may be
AEMS's JSON or the TOML form used by code-noodling's ``scripts/ci/seclists.toml``.
Decision: docs/adr/AEMS-ADR-003-seclists-reference-corpus.md.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass, field
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Protocol

sys.path.insert(0, str(Path(__file__).resolve().parent))

import aes_sec_003_commit_scan as commit_scan  # noqa: E402
import aes_sec_003_corpus as corpus  # noqa: E402


SECLISTS_GIT = "https://github.com/danielmiessler/SecLists"
REPORT_PATH = "docs/engineering/reports/aes-sec-003-corpus-refresh.md"
CANARY_LABEL = "aes-sec-003-canary"
CANARY_MARKER = "<!-- aes-sec-003-canary -->"
CANARY_BANNER = "Unpinned canary, not evidence"
GIT_TIMEOUT = 180
TEST_TIMEOUT = 1800
MAX_CANDIDATES = 60
UNCHANGED, NO_RELEVANT, CHANGED, BLOCKED, INDETERMINATE = (
    "unchanged", "no-relevant-change", "changed", "blocked", "indeterminate")
GOVERNING = (
    "AEMS-ADR-003 (SecLists reference corpus: a pin change is a reviewed dependency change)",
    "Catylist ADR-0012 (ring-0 opens verified automation pull requests)",
    "Catylist ADR-0013 (automation pull requests go into dev-daily)",
    "Catylist ADR-0016 (owner-approved omnibus merges; ring-0 never merges its own pull request otherwise)",
)
_SHA = re.compile(r"[0-9a-f]{40}")


# ---------------------------------------------------------------------------
# Upstream access
# ---------------------------------------------------------------------------


class Upstream(Protocol):
    def resolve(self) -> str: ...
    def prepare(self, *commits: str) -> None: ...
    def committed(self, commit: str) -> str: ...
    def tree(self, commit: str) -> dict[str, str]: ...
    def changes(self, old: str, new: str) -> list[tuple[str, str]]: ...
    def download(self, commit: str, path: str) -> bytes: ...


def git_blob_id(data: bytes) -> str:
    """The Git object id of a blob with these bytes."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class GitUpstream:
    """SecLists through git (commits and trees) and raw.githubusercontent.com (bytes).

    Needs no GitHub API access, so it works the same in Actions and in
    sandboxes where only git and raw content are reachable.
    """

    def __init__(self, workdir: Path, url: str = SECLISTS_GIT, raw_base: str = corpus.ALLOWED_RAW_BASE,
                 download: Callable[[str], bytes] = corpus._download) -> None:
        self.workdir = workdir
        self.url = url
        self.raw_base = raw_base
        self._download = download
        self._ready = False

    def _git(self, *args: str, cwd: bool = True) -> str:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        try:
            return subprocess.run(["git", *args], cwd=self.workdir if cwd else None, env=env, check=True,
                                  capture_output=True, text=True, timeout=GIT_TIMEOUT).stdout
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            detail = getattr(exc, "stderr", "") or str(exc)
            raise corpus.CorpusError(f"git {args[0]} failed: {str(detail).strip()[:300]}") from exc

    def resolve(self) -> str:
        for line in self._git("ls-remote", self.url, "HEAD", cwd=False).splitlines():
            sha, _, ref = line.partition("\t")
            if ref == "HEAD" and _SHA.fullmatch(sha):
                return sha
        raise corpus.CorpusError(f"{self.url} reported no HEAD commit")

    def prepare(self, *commits: str) -> None:
        if not self._ready:
            self.workdir.mkdir(parents=True, exist_ok=True)
            self._git("init", "--quiet", "--bare", ".")
            self._ready = True
        # Trees only: the listed files' bytes come from raw.githubusercontent.com.
        self._git("fetch", "--quiet", "--no-tags", "--depth=1", "--filter=blob:none", self.url, *commits)

    def committed(self, commit: str) -> str:
        seconds = int(self._git("show", "-s", "--format=%ct", commit).strip())
        return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def tree(self, commit: str) -> dict[str, str]:
        result: dict[str, str] = {}
        for record in self._git("ls-tree", "-r", "-z", "--full-tree", commit).split("\0"):
            meta, _, path = record.partition("\t")
            parts = meta.split()
            if len(parts) == 3 and parts[1] == "blob":
                result[path] = parts[2]
        return result

    def changes(self, old: str, new: str) -> list[tuple[str, str]]:
        fields = self._git("diff-tree", "-r", "-z", "--no-renames", "--name-status", old, new).split("\0")
        fields = [f for f in fields if f]
        return [(fields[i][:1], fields[i + 1]) for i in range(0, len(fields) - 1, 2)]

    def download(self, commit: str, path: str) -> bytes:
        url = f"{self.raw_base}/{commit}/{urllib.parse.quote(path)}"
        try:
            return self._download(url)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise corpus.CorpusError(f"could not download {path} at {commit[:12]}: {exc}") from exc


# ---------------------------------------------------------------------------
# Manifest documents (JSON or TOML), rewritten without reformatting
# ---------------------------------------------------------------------------


@dataclass
class ManifestDocument:
    path: Path
    text: str
    data: dict[str, Any]
    kind: str  # "json" or "toml"

    @classmethod
    def load(cls, path: Path) -> "ManifestDocument":
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise corpus.CorpusError(f"cannot read {path}: {exc}") from exc
        kind = "toml" if path.suffix == ".toml" else "json"
        return cls(path, text, parse_document(text, kind), kind)

    @property
    def manifest(self) -> corpus.Manifest:
        return corpus.parse_manifest(self.data)


def parse_document(text: str, kind: str) -> dict[str, Any]:
    try:
        if kind == "toml":
            import tomllib  # Python 3.11+; only needed for TOML manifests
            return tomllib.loads(text)
        data = json.loads(text)
    except Exception as exc:  # json or toml decode errors
        raise corpus.CorpusError(f"cannot parse the {kind} manifest: {exc}") from exc
    if not isinstance(data, dict):
        raise corpus.CorpusError("the manifest must be an object")
    return data


def _json_spans(text: str) -> dict[tuple[Any, ...], tuple[int, int]]:
    """Map the key path of every JSON object and array to its (start, end) span."""
    spans: dict[tuple[Any, ...], tuple[int, int]] = {}
    stack: list[list[Any]] = []  # [kind, start, path, index, key]
    last_string: str | None = None
    i = 0
    while i < len(text):
        char = text[i]
        if char == '"':
            j = i + 1
            while text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            last_string = json.loads(text[i:j + 1])
            i = j + 1
            continue
        if char == ":" and stack:
            stack[-1][4] = last_string
        elif char == "," and stack and stack[-1][0] == "[":
            stack[-1][3] += 1
        elif char in "{[":
            path: tuple[Any, ...] = ()
            if stack:
                parent = stack[-1]
                path = parent[2] + ((parent[4] if parent[0] == "{" else parent[3]),)
            stack.append([char, i, path, 0, None])
        elif char in "}]":
            _, start, path, _, _ = stack.pop()
            spans[path] = (start, i + 1)
        i += 1
    return spans


def _replace_once(text: str, start: int, end: int, pattern: re.Pattern[str], value: str, what: str) -> str:
    matches = list(pattern.finditer(text, start, end))
    if len(matches) != 1:
        raise corpus.CorpusError(f"the manifest has {len(matches)} {what} values where one is expected")
    match = matches[0]
    return text[:match.start("value")] + value + text[match.end("value"):]


def _json_value(key: str) -> re.Pattern[str]:
    return re.compile(r'"' + re.escape(key) + r'"\s*:\s*"(?P<value>(?:[^"\\]|\\.)*)"')


def _toml_value(key: str) -> re.Pattern[str]:
    return re.compile(r"(?m)^[ \t]*" + re.escape(key) + r'[ \t]*=[ \t]*"(?P<value>[^"\\\n]*)"')


def _toml_tables(text: str) -> tuple[tuple[int, int], list[tuple[int, int]]]:
    """Spans of the [source] table and of each [[lists]] table, in order."""
    headers = [(m.start(), m.group(1).strip()) for m in re.finditer(r"(?m)^[ \t]*(\[\[?[^\]\n]+\]\]?)[ \t]*$", text)]
    bounds = [(start, headers[n + 1][0] if n + 1 < len(headers) else len(text), name)
              for n, (start, name) in enumerate(headers)]
    source = [(s, e) for s, e, name in bounds if name == "[source]"]
    lists = [(s, e) for s, e, name in bounds if name == "[[lists]]"]
    if len(source) != 1:
        raise corpus.CorpusError("the TOML manifest needs exactly one [source] table")
    return source[0], lists


def rewrite(document: ManifestDocument, commit: str, committed: str, digests: dict[str, str]) -> str:
    """The manifest text with a new commit, committed date and digests; nothing else changes.

    ``digests`` maps a list path to its new SHA-256. The result is parsed and
    compared with the expected data, so a rewrite that changed anything else,
    or missed a value, is refused instead of written.
    """
    if not _SHA.fullmatch(commit):
        raise corpus.CorpusError(f"refusing to pin {commit!r}: a full 40-hex commit is required")
    lists = document.data.get("lists") or []
    if set(digests) != {item.get("path") for item in lists}:
        raise corpus.CorpusError("every listed path needs exactly one new digest")
    toml = document.kind == "toml"
    value = _toml_value if toml else _json_value

    def spans(current: str) -> tuple[tuple[int, int], list[tuple[int, int]]]:
        if toml:
            source, tables = _toml_tables(current)
        else:
            found = _json_spans(current)
            if ("source",) not in found:
                raise corpus.CorpusError("the manifest has no source object")
            source = found[("source",)]
            tables = [found[key] for key in sorted(k for k in found if len(k) == 2 and k[0] == "lists")
                      if isinstance(key[1], int)]
        if len(tables) != len(lists):
            raise corpus.CorpusError("the manifest's list entries do not match the parsed lists")
        return source, tables

    text = document.text
    _, tables = spans(text)
    # Each edit is inside one entry; going backwards keeps the earlier spans valid.
    for (start, end), item in sorted(zip(tables, lists), key=lambda pair: pair[0], reverse=True):
        text = _replace_once(text, start, end, value("sha256"), digests[item["path"]], f"sha256 for {item['path']}")
    if "committed" in (document.data.get("source") or {}):
        source, _ = spans(text)
        text = _replace_once(text, *source, value("committed"), committed, "source.committed")
    source, _ = spans(text)
    text = _replace_once(text, *source, value("commit"), commit, "source.commit")
    expected = json.loads(json.dumps(document.data))
    expected["source"]["commit"] = commit
    if "committed" in expected["source"]:
        expected["source"]["committed"] = committed
    for item in expected["lists"]:
        item["sha256"] = digests[item["path"]]
    if parse_document(text, document.kind) != expected:
        raise corpus.CorpusError("the rewritten manifest differs from the expected data; nothing written")
    corpus.parse_manifest(expected)
    return text


# ---------------------------------------------------------------------------
# Assessment
# ---------------------------------------------------------------------------


@dataclass
class FileStatus:
    use: str
    path: str
    status: str  # unchanged, changed or deleted
    pinned_sha256: str
    latest_sha256: str = ""
    pinned_lines: int = 0
    latest_lines: int = 0
    added: int = 0
    removed: int = 0
    moved_to: list[str] = field(default_factory=list)


@dataclass
class CheckOutcome:
    name: str
    outcome: str  # pass, violation or indeterminate
    detail: str = ""
    findings: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Assessment:
    mode: str  # refresh or canary
    status: str
    pinned_commit: str
    latest_commit: str = ""
    latest_committed: str = ""
    error: str = ""
    files: list[FileStatus] = field(default_factory=list)
    candidates: list[dict[str, str]] = field(default_factory=list)
    candidates_total: int = 0
    other_changes: int = 0
    pinned_checks: list[CheckOutcome] = field(default_factory=list)
    latest_checks: list[CheckOutcome] = field(default_factory=list)
    comparison: list[dict[str, Any]] = field(default_factory=list)
    manifest_path: str = ""
    manifest_written: bool = False
    canary_run: str = ""
    run_url: str = ""
    resolved: bool = True  # False when --target named the commit

    @property
    def new_findings(self) -> list[dict[str, Any]]:
        return [f for row in self.comparison for f in row["new_findings"]]

    @property
    def regressions(self) -> list[dict[str, Any]]:
        """Checks whose latest outcome adds a violation the pinned run does not have."""
        return [row for row in self.comparison if row["new_findings"]
                or (row["latest"] == "violation" and row["pinned"] != "violation")]

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["regressions"] = len(self.regressions)
        data["title"] = title(self)
        return data


def line_delta(old: bytes, new: bytes) -> tuple[int, int, int, int]:
    """(pinned lines, latest lines, added, removed), comparing lines as multisets.

    Wordlists are sets of entries, so a moved line is neither added nor removed.
    """
    before = Counter(old.decode("utf-8", errors="replace").splitlines())
    after = Counter(new.decode("utf-8", errors="replace").splitlines())
    return sum(before.values()), sum(after.values()), sum((after - before).values()), sum((before - after).values())


def assess_files(manifest: corpus.Manifest, upstream: Upstream, latest: str, pinned_dir: Path,
                 latest_dir: Path) -> tuple[list[FileStatus], list[tuple[str, str]], dict[str, str]]:
    """Download each listed file at ``latest`` into ``latest_dir`` and compare it with the pin."""
    old_tree = upstream.tree(manifest.commit)
    new_tree = upstream.tree(latest)
    by_blob: dict[str, list[str]] = {}
    for path, blob in new_tree.items():
        by_blob.setdefault(blob, []).append(path)
    statuses: list[FileStatus] = []
    digests: dict[str, str] = {}
    for entry in manifest.lists:
        pinned = (pinned_dir / entry.path).read_bytes()
        status = FileStatus(entry.use, entry.path, "unchanged", entry.sha256)
        blob = new_tree.get(entry.path)
        if blob is None:
            status.status = "deleted"
            name = posixpath.basename(entry.path)
            moved = by_blob.get(old_tree.get(entry.path, ""), []) or \
                sorted(p for p in new_tree if posixpath.basename(p) == name)
            status.moved_to = sorted(moved)[:5]
            status.pinned_lines = line_delta(pinned, b"")[0]
            statuses.append(status)
            continue
        body = upstream.download(latest, entry.path)
        if len(body) > corpus.MAX_FILE_BYTES:
            raise corpus.CorpusError(f"{entry.path} at {latest[:12]} exceeds {corpus.MAX_FILE_BYTES} bytes")
        if git_blob_id(body) != blob:
            raise corpus.CorpusError(f"{entry.path}: downloaded bytes do not match blob {blob[:12]} at {latest[:12]}")
        target = latest_dir / entry.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        status.latest_sha256 = digests[entry.path] = corpus.digest(body)
        status.pinned_lines, status.latest_lines, status.added, status.removed = line_delta(pinned, body)
        if status.latest_sha256 != entry.sha256:
            status.status = "changed"
        statuses.append(status)
    return statuses, upstream.changes(manifest.commit, latest), digests


def candidate_lists(manifest: corpus.Manifest, changes: list[tuple[str, str]]) -> list[dict[str, str]]:
    """Files added or modified upstream in the directories of the listed files.

    Suggestions for review only: choosing a list is a review decision, so they
    are never added to the manifest automatically.
    """
    directories = {posixpath.dirname(e.path) for e in manifest.lists}
    listed = {e.path for e in manifest.lists}
    names = {"A": "added", "M": "modified"}
    return [{"path": path, "change": names[kind], "directory": posixpath.dirname(path)}
            for kind, path in sorted(changes, key=lambda c: c[1])
            if kind in names and path not in listed and posixpath.dirname(path) in directories]


def _finding(f: commit_scan.Finding) -> dict[str, Any]:
    # Evidence is already redacted by the commit scan (prefix and length only).
    return {"rule": f.rule, "path": f.path, "line": f.line, "detail": f.detail, "source": f.source,
            "evidence": f.evidence}


def run_checks(manifest: corpus.Manifest, directory: Path, scan_roots: list[Path],
               test_command: list[str] | None = None, manifest_file: Path | None = None) -> list[CheckOutcome]:
    """Run the corpus-dependent AES-SEC-003 checks against one corpus directory."""
    outcomes: list[CheckOutcome] = []
    missing, mismatched = corpus.verify(manifest, directory)
    if mismatched:
        outcomes.append(CheckOutcome("corpus", "violation", f"{len(mismatched)} digest mismatch(es)"))
    elif missing:
        outcomes.append(CheckOutcome("corpus", "indeterminate", "missing: " + ", ".join(missing)))
    else:
        outcomes.append(CheckOutcome("corpus", "pass", f"{len(manifest.lists)} lists verified"))
    for root in scan_roots:
        name = f"commit-scan --tree {root.name}"
        try:
            rules = commit_scan.Rules(dest=directory, manifest=manifest)
            result = commit_scan.scan(root, rules, tree=True)
            outcomes.append(CheckOutcome(name, result.outcome, f"{len(result.findings)} open finding(s)",
                                         [_finding(f) for f in result.findings]))
        except (corpus.CorpusError, RuntimeError, ValueError, OSError) as exc:
            outcomes.append(CheckOutcome(name, "indeterminate", str(exc)[:300]))
    hostile = [e for e in manifest.lists if "hostile-input" in e.checks]
    try:
        counts = [len(corpus.read_list(e.use, keep_comments=True, dest=directory, manifest=manifest)) for e in hostile]
        empty = [e.use for e, n in zip(hostile, counts) if n == 0]
        outcomes.append(CheckOutcome(
            "hostile-input lists", "indeterminate" if empty else "pass",
            f"empty: {', '.join(empty)}" if empty else f"{len(hostile)} lists, {sum(counts)} payloads readable"))
    except corpus.CorpusError as exc:
        outcomes.append(CheckOutcome("hostile-input lists", "indeterminate", str(exc)[:300]))
    if test_command:
        env = {**os.environ, corpus.ENVIRONMENT: str(directory)}
        if manifest_file is not None:
            env[corpus.MANIFEST_ENVIRONMENT] = str(manifest_file)
        name = "tests: " + " ".join(test_command)[:80]
        try:
            done = subprocess.run(test_command, env=env, capture_output=True, text=True, timeout=TEST_TIMEOUT)
            outcome = {0: "pass", 1: "violation"}.get(done.returncode, "indeterminate")
            tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or [""]
            outcomes.append(CheckOutcome(name, outcome, f"exit {done.returncode}: {tail[0][:200]}"))
        except (OSError, subprocess.TimeoutExpired) as exc:
            outcomes.append(CheckOutcome(name, "indeterminate", str(exc)[:200]))
    return outcomes


def compare_checks(pinned: list[CheckOutcome], latest: list[CheckOutcome]) -> list[dict[str, Any]]:
    """Per check: both outcomes, and findings only one corpus produces."""
    def key(f: dict[str, Any]) -> tuple[Any, ...]:
        return (f["rule"], f["path"], f["line"], f["detail"])

    before = {c.name: c for c in pinned}
    rows = []
    for check in latest:
        old = before.get(check.name, CheckOutcome(check.name, "not run"))
        old_keys = {key(f) for f in old.findings}
        new_keys = {key(f) for f in check.findings}
        rows.append({
            "check": check.name, "pinned": old.outcome, "latest": check.outcome,
            "changed": old.outcome != check.outcome or old_keys != new_keys,
            "new_findings": [f for f in check.findings if key(f) not in old_keys],
            "cleared_findings": [f for f in old.findings if key(f) not in new_keys],
        })
    return rows


def candidate_document_data(document: ManifestDocument, commit: str, committed: str,
                            digests: dict[str, str]) -> dict[str, Any]:
    data = json.loads(json.dumps(document.data))
    data["source"]["commit"] = commit
    data["source"]["committed"] = committed
    data["lists"] = [{**item, "sha256": digests[item["path"]]} for item in data["lists"] if item["path"] in digests]
    return data


def assess(document: ManifestDocument, upstream: Upstream, workdir: Path, *, mode: str,
           target: str | None = None, scan_roots: list[Path] | None = None,
           test_command: list[str] | None = None,
           download: Callable[[str], bytes] = corpus._download) -> tuple[Assessment, dict[str, str]]:
    """Compare the pinned corpus with SecLists at ``target`` (default: its latest commit)."""
    manifest = document.manifest
    shown = document.path.resolve()
    if shown.is_relative_to(Path.cwd()):
        shown = shown.relative_to(Path.cwd())
    result = Assessment(mode=mode, status=INDETERMINATE, pinned_commit=manifest.commit,
                        manifest_path=shown.as_posix(), resolved=target is None)
    digests: dict[str, str] = {}
    try:
        latest = target or upstream.resolve()
        if not _SHA.fullmatch(latest):
            raise corpus.CorpusError(f"{latest!r} is not a full 40-hex commit")
        result.latest_commit = latest
        if latest == manifest.commit:
            result.status = UNCHANGED
            return result, digests
        upstream.prepare(manifest.commit, latest)
        result.latest_committed = upstream.committed(latest)
        pinned_dir, latest_dir = workdir / "pinned", workdir / "latest"
        corpus.fetch(manifest, pinned_dir, download)
        result.files, changes, digests = assess_files(manifest, upstream, latest, pinned_dir, latest_dir)
        found = candidate_lists(manifest, changes)
        result.candidates_total = len(found)
        result.candidates = found[:MAX_CANDIDATES]
        listed = {e.path for e in manifest.lists}
        result.other_changes = sum(1 for _, path in changes if path not in listed)
        if any(f.status == "deleted" for f in result.files):
            result.status = BLOCKED
        elif any(f.status == "changed" for f in result.files):
            result.status = CHANGED
        else:
            result.status = NO_RELEVANT
        if result.status == NO_RELEVANT and mode == "refresh":
            return result, digests
        # Deleted lists stay in the candidate manifest with their pinned digest, so
        # the checks that need them read as indeterminate instead of passing.
        latest_data = candidate_document_data(document, latest, result.latest_committed, digests)
        latest_manifest = corpus.Manifest(latest, manifest.raw_base, tuple(
            corpus.ListEntry(e.use, e.path, digests.get(e.path, e.sha256), e.checks) for e in manifest.lists))
        latest_file = workdir / "latest-manifest.json"
        latest_file.write_text(json.dumps(latest_data, indent=2) + "\n", encoding="utf-8")
        roots = scan_roots or []
        result.pinned_checks = run_checks(manifest, pinned_dir, roots, test_command,
                                          document.path if document.kind == "json" else None)
        result.latest_checks = run_checks(latest_manifest, latest_dir, roots, test_command,
                                          latest_file if document.kind == "json" else None)
        result.comparison = compare_checks(result.pinned_checks, result.latest_checks)
    except corpus.CorpusError as exc:
        result.status = INDETERMINATE
        result.error = str(exc)
    return result, digests


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------


def code(value: object) -> str:
    """Inline code for text that came from upstream: no backticks, pipes or line breaks."""
    text = "".join(c if c.isprintable() else "?" for c in str(value)).replace("`", "'").replace("|", "\\|")
    return f"`{text}`" if text else "``"


def short(sha: str) -> str:
    return sha[:12] if sha else "?"


def title(a: Assessment) -> str:
    if a.mode == "canary":
        return f"AES-SEC-003 unpinned canary (not evidence): {len(a.new_findings)} new finding(s) at SecLists {short(a.latest_commit)}"
    if a.status == BLOCKED:
        gone = sum(1 for f in a.files if f.status == "deleted")
        return f"deps(aes-sec-003): SecLists {short(a.latest_commit)} refresh blocked, {gone} listed file(s) deleted or moved upstream"
    return f"deps(aes-sec-003): refresh SecLists pin to {short(a.latest_commit)}"


def _commit_link(sha: str) -> str:
    return f"[`{short(sha)}`]({SECLISTS_GIT}/commit/{sha})" if _SHA.fullmatch(sha or "") else code(sha)


def _file_rows(a: Assessment, canary: bool) -> list[str]:
    head = "Status against the pin" if canary else "Status"
    rows = [f"| List | Path | {head} | Lines (pinned → latest) | Added | Removed | SHA-256 at latest |",
            "|---|---|---|---|---|---|---|"]
    for f in a.files:
        status = f.status
        if f.status == "deleted":
            status = "**deleted or moved upstream**" + (
                " (now at " + ", ".join(code(p) for p in f.moved_to) + "?)" if f.moved_to else "")
        latest = code(f.latest_sha256[:16] + "…") if f.latest_sha256 else "—"
        rows.append(f"| {code(f.use)} | {code(f.path)} | {status} | {f.pinned_lines} → {f.latest_lines} | "
                    f"{f.added} | {f.removed} | {latest} |")
    return rows


def _check_rows(a: Assessment) -> list[str]:
    rows = ["| Check | Pinned corpus | Latest corpus | New findings | Cleared findings |", "|---|---|---|---|---|"]
    for row in a.comparison:
        marker = " (changed)" if row["changed"] else ""
        rows.append(f"| {code(row['check'])} | {row['pinned']} | {row['latest']}{marker} | "
                    f"{len(row['new_findings'])} | {len(row['cleared_findings'])} |")
    return rows


def _finding_rows(findings: list[dict[str, Any]]) -> list[str]:
    rows = ["| Rule | Location | Detail | Evidence (redacted) | Source |", "|---|---|---|---|---|"]
    rows += [f"| {f['rule']} | {code(str(f['path']) + ':' + str(f['line']))} | {code(f['detail'])} | "
             f"{code(f['evidence'] or 'path')} | {code(f['source'])} |" for f in findings[:50]]
    if len(findings) > 50:
        rows.append(f"| … | {len(findings) - 50} more in the JSON report | | | |")
    return rows


def render(a: Assessment) -> str:
    canary = a.mode == "canary"
    lines: list[str] = []
    if canary:
        lines += [f"## AES-SEC-003 corpus canary: {CANARY_BANNER.lower()}", "",
                  f"> **{CANARY_BANNER}.** This run used SecLists at its latest commit, not the pinned "
                  "commit. Its results are a preview of what a pin refresh would change and are never "
                  "evidence under AES-SEC-003; only the pinned run is (AEMS-ADR-003).", ""]
    else:
        lines += ["## AES-SEC-003 SecLists pin refresh", "",
                  "Automated refresh of the pinned SecLists reference corpus. A pin change is a dependency "
                  "change (AEMS-ADR-003): review the per-file changes and the check comparison below before "
                  "approving the merge.", ""]
    lines += [f"- Pinned commit: {_commit_link(a.pinned_commit)}",
              f"- {'Latest default-branch' if a.resolved else 'Requested'} commit: {_commit_link(a.latest_commit)}"
              + (f" (committed {a.latest_committed})" if a.latest_committed else ""),
              f"- Status: **{a.status}**"]
    if not canary and a.manifest_written:
        lines.append(f"- Manifest rewritten: {code(a.manifest_path)} (commit, committed date and digests only)")
    if a.run_url:
        lines.append(f"- Run: {a.run_url}")
    if a.canary_run:
        lines.append(f"- Latest canary run for this commit ({CANARY_BANNER.lower()}): {a.canary_run}")
    lines.append("")
    if a.error:
        lines += [f"Indeterminate: {code(a.error)}", ""]
    if a.status == UNCHANGED:
        lines += ["SecLists' default branch is still at the pinned commit. Nothing to do.", ""]
    if a.status == NO_RELEVANT:
        lines += [f"No relevant change: {a.other_changes} file(s) outside the list changed upstream and every "
                  "listed digest is the same. Nothing to do.", ""]
    if a.files:
        lines += ["### Listed files", "", *_file_rows(a, canary), ""]
        if a.status == BLOCKED:
            lines += ["**Blocked.** At least one listed file no longer exists at the latest commit. The manifest "
                      "was not rewritten: a reviewer chooses a replacement path (or drops the list) in a "
                      "separate reviewed change, and then the next refresh can pin the new commit.", ""]
    if a.files:
        lines += ["### New candidate lists (suggestions only)", ""]
        if a.candidates:
            lines += ["Files added or modified upstream since the pin, in the directories of the listed files. "
                      "Choosing a list is a review decision; none of these was added to the manifest.", "",
                      "| Path | Change |", "|---|---|"]
            lines += [f"| {code(c['path'])} | {c['change']} |" for c in a.candidates]
            if a.candidates_total > len(a.candidates):
                lines.append(f"| … | {a.candidates_total - len(a.candidates)} more in the JSON report |")
        else:
            lines.append("None.")
        lines.append("")
    if a.comparison:
        lines += ["### Check outcomes: pinned corpus vs latest corpus", "", *_check_rows(a), ""]
        new = a.new_findings
        if new:
            lines += ["#### Findings only the latest corpus produces", "", *_finding_rows(new), ""]
        cleared = [f for row in a.comparison for f in row["cleared_findings"]]
        if cleared:
            lines += ["#### Findings only the pinned corpus produces", "", *_finding_rows(cleared), ""]
        if not new and not cleared and not any(r["changed"] for r in a.comparison):
            lines += ["The bump changes no check outcome and no finding.", ""]
    if not canary and a.status in (CHANGED, BLOCKED):
        lines += ["### Governing decisions", ""] + [f"- {g}" for g in GOVERNING] + [
            "", "ring-0 opened this pull request from the workflow's GitHub-signed commit and never approves "
            "or merges it. The owner merges it directly or through an omnibus.", ""]
    if canary:
        lines += [f"_{CANARY_BANNER}: report-only; it never fails a check, gates a pull request or changes "
                  "the manifest._", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Canary issue
# ---------------------------------------------------------------------------


def github_request(method: str, path: str, body: Any = None) -> Any:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request("https://api.github.com" + path, data=data, method=method, headers={
        "Authorization": "Bearer " + os.environ["GITHUB_TOKEN"], "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json",
        "User-Agent": "aems-aes-sec-003-canary/1"})
    with urllib.request.urlopen(request, timeout=45) as reply:
        raw = reply.read()
    return json.loads(raw) if raw else None


def canary_issue(report: dict[str, Any], body_markdown: str, repository: str,
                 request: Callable[[str, str, Any], Any] = github_request) -> str:
    """Keep one open canary issue while the latest corpus adds violations; close it when they clear."""
    base = f"/repos/{repository}"
    try:
        request("POST", f"{base}/labels", {"name": CANARY_LABEL, "color": "fbca04",
                                           "description": "AES-SEC-003 unpinned canary (not evidence)"})
    except urllib.error.HTTPError as exc:
        if exc.code != 422:  # 422: the label already exists
            raise
    issues = request("GET", f"{base}/issues?state=open&labels={CANARY_LABEL}&per_page=100", None) or []
    existing = next((i for i in issues if "pull_request" not in i and CANARY_MARKER in (i.get("body") or "")), None)
    regressions = report.get("regressions", 0)
    if report.get("status") == INDETERMINATE:
        return "canary indeterminate; issue left unchanged"
    if regressions:
        body = f"{CANARY_MARKER}\n{body_markdown}"
        if existing is None:
            created = request("POST", f"{base}/issues", {"title": report["title"], "body": body,
                                                         "labels": [CANARY_LABEL]})
            return f"opened issue #{(created or {}).get('number', '?')}"
        if existing.get("body") != body or existing.get("title") != report["title"]:
            request("PATCH", f"{base}/issues/{existing['number']}", {"title": report["title"], "body": body})
            return f"updated issue #{existing['number']}"
        return f"issue #{existing['number']} already current"
    if existing is not None:
        note = (f"The unpinned canary at SecLists {short(report.get('latest_commit', ''))} no longer adds "
                f"violations over the pinned corpus. Closing. {report.get('run_url', '')}").strip()
        request("POST", f"{base}/issues/{existing['number']}/comments", {"body": note})
        request("PATCH", f"{base}/issues/{existing['number']}", {"state": "closed", "state_reason": "completed"})
        return f"closed issue #{existing['number']}"
    return "no new violations; no issue"


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def write_outputs(a: Assessment, args: argparse.Namespace) -> None:
    text = render(a)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text, encoding="utf-8")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(a.to_json(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    print(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("refresh", "canary"):
        p = sub.add_parser(name)
        p.add_argument("--manifest", type=Path, default=corpus.MANIFEST, help="JSON (AEMS) or TOML manifest")
        p.add_argument("--target", help="SecLists commit to assess (default: its latest default-branch commit)")
        p.add_argument("--scan-root", type=Path, action="append", default=[],
                       help="checkout to commit-scan with both corpora (repeatable)")
        p.add_argument("--test-command", help="command run with each corpus (AES_SEC_003_CORPUS and, for JSON "
                                              "manifests, AES_SEC_003_MANIFEST set)")
        p.add_argument("--workdir", type=Path, help="scratch directory (default: a temporary directory)")
        p.add_argument("--report", type=Path, help="Markdown report")
        p.add_argument("--json", type=Path, help="JSON report")
        p.add_argument("--run-url", default="", help="link to this run, recorded in the report")
        if name == "refresh":
            p.add_argument("--write", action="store_true", help="rewrite the manifest when the pin changes")
            p.add_argument("--canary-run", default="", help="link to the canary run that tested the same commit")
    p = sub.add_parser("canary-issue")
    p.add_argument("--report", type=Path, required=True, help="canary JSON report")
    p.add_argument("--markdown", type=Path, required=True, help="canary Markdown report")
    args = parser.parse_args(argv)

    if args.command == "canary-issue":
        repository = os.environ.get("GITHUB_REPOSITORY", "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) or not os.environ.get("GITHUB_TOKEN"):
            print("canary-issue needs GITHUB_REPOSITORY and GITHUB_TOKEN", file=sys.stderr)
            return corpus.INDETERMINATE
        report = json.loads(args.report.read_text(encoding="utf-8"))
        if report.get("mode") != "canary":
            print("canary-issue reads only canary reports", file=sys.stderr)
            return corpus.INDETERMINATE
        print(canary_issue(report, args.markdown.read_text(encoding="utf-8"), repository))
        return corpus.PASS

    test_command = shlex.split(args.test_command) if args.test_command else None
    try:
        document = ManifestDocument.load(args.manifest)
        document.manifest  # validate before any download
    except corpus.CorpusError as exc:
        print(f"indeterminate: {exc}", file=sys.stderr)
        return corpus.PASS if args.command == "canary" else corpus.INDETERMINATE
    with tempfile.TemporaryDirectory(prefix="aes-sec-003-refresh-") as scratch:
        workdir = args.workdir or Path(scratch)
        upstream = GitUpstream(workdir / "seclists.git", raw_base=document.manifest.raw_base)
        assessment, digests = assess(document, upstream, workdir, mode=args.command, target=args.target,
                                     scan_roots=[r.resolve() for r in args.scan_root], test_command=test_command)
        assessment.run_url = args.run_url
        if args.command == "refresh":
            assessment.canary_run = args.canary_run
            if args.canary_run:
                assessment.resolved = True  # --target is the latest commit the canary resolved
            if args.write and assessment.status == CHANGED:
                try:
                    text = rewrite(document, assessment.latest_commit, assessment.latest_committed, digests)
                    document.path.write_text(text, encoding="utf-8")
                    assessment.manifest_written = True
                except corpus.CorpusError as exc:
                    assessment.status, assessment.error = INDETERMINATE, str(exc)
        write_outputs(assessment, args)
    if args.command == "canary":
        return corpus.PASS  # report-only: never fails
    return {BLOCKED: corpus.VIOLATION, INDETERMINATE: corpus.INDETERMINATE}.get(assessment.status, corpus.PASS)


if __name__ == "__main__":
    sys.exit(main())
