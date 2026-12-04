#!/usr/bin/env python3
"""AES-SEC-003 commit and tracked-tree scan for secrets and sensitive files.

Modes:

    aes_sec_003_commit_scan.py ROOT --base REV [--head REV]
        lines and paths that base..head adds, plus the commit messages in the range
    aes_sec_003_commit_scan.py ROOT --tree
        every tracked file at HEAD (baseline)

Rules (each finding names its rule and its reference-corpus source):

    token              high-confidence credential formats (private keys, cloud and
                       forge tokens); built in, because SecLists ships names, not formats
    secret-assignment  an identifier containing a SecLists secret keyword assigned a
                       high-entropy quoted literal
    weak-credential    a password-like identifier assigned a value from the SecLists
                       common-password list
    sensitive-file     an added path whose name is on the SecLists dotfile, VCS-metadata
                       or database-backup lists, or has a key-store extension
    expired-waiver     a waiver that is incomplete or past its expiry (Catylist Code Law 2)

Matched values are never printed: reports carry a redacted prefix and length
(Catylist Code Law 5). Exit codes: 0 pass, 1 violation, 2 indeterminate
(Catylist ADR-0007 §2.3); ``--report-only`` always exits 0 (ADR-0007 §2.5).

Waivers live in the governed repository, by default at
``docs/engineering/AES-SEC-003-waivers.json``:

    {"waivers": [{"rule": "sensitive-file", "path": "tests/fixtures/*",
                  "detail": "", "owner": "...", "reason": "...", "expires": "2027-01-31"}]}
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass
import datetime as dt
import fnmatch
import json
import math
from pathlib import Path
import re
import subprocess
import sys
from typing import Iterable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))

import aes_sec_003_corpus as corpus  # noqa: E402


STANDARD = "AES-SEC-003"
DEFAULT_WAIVERS = "docs/engineering/AES-SEC-003-waivers.json"
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_LINE_CHARS = 4096

TOKEN_PATTERNS = {
    "private-key": re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"),
    "aws-access-key-id": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "github-token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})\b"),
    "slack-token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),
    "anthropic-key": re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    "openai-key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{40,}\b"),
    "google-api-key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    "dropbox-token": re.compile(r"\bsl\.[A-Za-z0-9_-]{100,}"),
    "jwt": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
}

# SecLists keywords too generic to signal a secret on their own (cryptographic
# "key" variables, report "email" fields, and similar).
GENERIC_KEYWORDS = {
    "key", "email", "username", "admin", "bucket", "client_id", "db_username",
    "sf_username", "authorization", "pass", "token",
}
PASSWORD_WORDS = ("password", "passwd", "passphrase", "pwd", "secret", "token", "api_key", "apikey")
ASSIGNMENT = re.compile(
    r"""(?P<name>[A-Za-z_][A-Za-z0-9_.\-]{1,80})["']?\s*(?:=|:|=>|:=)\s*(?:[rbuf]{0,2})"""
    r"""(?P<q>["'`])(?P<value>[^"'`\s]{4,200})(?P=q)"""
)
PLACEHOLDER = re.compile(r"^(?:\$\{\{.*|\$\{?[A-Za-z_]+\}?|<[^>]*>|\*+|x+|X+|\.\.\.|%\(?\w*\)?s|\{\w*\})$")
EXTRA_SENSITIVE_NAMES = {
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".env", ".netrc", "_netrc", ".git-credentials",
    ".pypirc", ".npmrc", ".dockercfg", "credentials.json", "service-account.json", ".htpasswd",
}
SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".ovpn")
# Names on the SecLists lists that are ordinary in a Git repository.
BENIGN_NAMES = {".gitignore", ".gitattributes", ".gitmodules", ".gitkeep", "config", ".git", "cvs", ".svn"}
FILE_LISTS = "SecLists Discovery/Web-Content dotfile, VCS-metadata and DB-backup lists"


@dataclass(frozen=True)
class Finding:
    rule: str
    path: str
    line: int
    detail: str
    source: str
    evidence: str = ""

    def key(self) -> tuple[str, str, int, str]:
        return (self.rule, self.path, self.line, self.detail)


def redact(value: str) -> str:
    return f"{value[:4]}…({len(value)} chars)" if len(value) > 4 else "…"


def entropy(value: str) -> float:
    counts = Counter(value)
    return -sum(n / len(value) * math.log2(n / len(value)) for n in counts.values())


def looks_random(value: str) -> bool:
    """Mixed character classes, as in a key, rather than a word or identifier."""
    classes = sum((
        any(c.islower() for c in value),
        any(c.isupper() for c in value),
        any(c.isdigit() for c in value),
        any(not c.isalnum() for c in value),
    ))
    return classes >= 3 and any(c.isdigit() for c in value)


class Rules:
    """Rule data built from the pinned reference corpus."""

    def __init__(self, dest: Path | None = None, manifest: corpus.Manifest | None = None) -> None:
        def read(use: str) -> list[str]:
            return corpus.read_list(use, dest=dest, manifest=manifest)

        keywords = {k.strip().lower().replace("-", "_") for k in read("secret-keywords")}
        self.keywords = sorted(k for k in keywords if k and k not in GENERIC_KEYWORDS)
        self.passwords = {p.strip().lower() for p in read("common-passwords") if len(p.strip()) >= 4}
        names = set(EXTRA_SENSITIVE_NAMES)
        suffix_paths: set[str] = set()
        for use in ("unix-dotfiles", "versioning-metafiles", "db-backups"):
            for raw in read(use):
                entry = raw.strip().lstrip("/")
                if not entry or any(c in entry for c in "?<>*% ") or entry.endswith("/"):
                    continue
                if "/" in entry:
                    if ".." not in entry:
                        suffix_paths.add(entry.lower())
                elif use == "versioning-metafiles":
                    # Bare names on this list (HEAD, index, README.md) are only
                    # sensitive inside a VCS directory; its path entries cover that.
                    continue
                elif entry.lower() not in BENIGN_NAMES:
                    names.add(entry.lower())
        self.sensitive_names = names
        self.sensitive_paths = suffix_paths

    def secret_keyword(self, name: str) -> str | None:
        normal = name.lower().replace("-", "_").replace(".", "_")
        for keyword in self.keywords:
            if keyword in normal:
                return keyword
        return None


def scan_line(rules: Rules, path: str, number: int, text: str) -> list[Finding]:
    text = text[:MAX_LINE_CHARS]
    found: list[Finding] = []
    for name, pattern in TOKEN_PATTERNS.items():
        for match in pattern.finditer(text):
            found.append(Finding("token", path, number, name, "built-in credential formats", redact(match.group(0))))
    for match in ASSIGNMENT.finditer(text):
        name, value = match.group("name"), match.group("value")
        if PLACEHOLDER.match(value) or value.startswith(("http://", "https://", "file:", "./", "../")):
            continue
        lowered = name.lower().replace("-", "_")
        if any(word in lowered for word in PASSWORD_WORDS) and value.lower() in rules.passwords:
            found.append(Finding(
                "weak-credential", path, number, f"{name} is a common password",
                "Passwords/Common-Credentials/10k-most-common.txt", redact(value),
            ))
            continue
        keyword = rules.secret_keyword(name)
        if keyword and len(value) >= 12 and entropy(value) >= 3.5 and looks_random(value):
            found.append(Finding(
                "secret-assignment", path, number, f"{name} (keyword {keyword!r}) holds a high-entropy literal",
                "Discovery/Variables/secret-keywords.txt", redact(value),
            ))
    return found


def scan_path(rules: Rules, path: str) -> list[Finding]:
    lower = path.lower()
    base = lower.rsplit("/", 1)[-1]
    if base in rules.sensitive_names or any(lower == p or lower.endswith("/" + p) for p in rules.sensitive_paths):
        return [Finding("sensitive-file", path, 0, f"{base} is a sensitive file name", FILE_LISTS)]
    if base.endswith(SENSITIVE_SUFFIXES):
        return [Finding("sensitive-file", path, 0, f"{base} has a key-store extension", "built-in key-store extensions")]
    return []


class Repository:
    """Read-only Git access to the governed repository."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", "-c", "core.quotePath=false", *args],
            cwd=self.root, capture_output=True, text=True, errors="replace",
        )
        if result.returncode != 0:
            raise RuntimeError(f"git {' '.join(args[:2])} failed: {result.stderr.strip()[:300]}")
        return result.stdout

    def has_commit(self, rev: str) -> bool:
        if not rev or not rev.strip("0"):
            return False
        return subprocess.run(
            ["git", "cat-file", "-e", f"{rev}^{{commit}}"], cwd=self.root, capture_output=True,
        ).returncode == 0

    def added_lines(self, base: str, head: str) -> Iterator[tuple[str, int, str]]:
        path, number = "", 0
        diff = self.git("diff", "--no-color", "--no-ext-diff", "-U0", "--diff-filter=AMR", base, head)
        for raw in diff.splitlines():
            if raw.startswith("+++ "):
                target = _unquote(raw[4:])
                path = target[2:] if target.startswith("b/") else target
            elif raw.startswith("@@"):
                match = re.search(r"\+(\d+)", raw)
                number = int(match.group(1)) if match else 0
            elif raw.startswith("+") and path:
                yield path, number, raw[1:]
                number += 1

    def added_paths(self, base: str, head: str) -> list[str]:
        return [p for p in self.git("diff", "--name-only", "-z", "--diff-filter=AR", base, head).split("\0") if p]

    def commit_messages(self, base: str, head: str) -> Iterator[tuple[str, int, str]]:
        for record in self.git("log", "--format=%H%x00%B%x1e", f"{base}..{head}").split("\x1e"):
            if "\0" in record:
                sha, body = record.strip("\n").split("\0", 1)
                for number, line in enumerate(body.splitlines(), start=1):
                    yield f"commit {sha[:12]} message", number, line

    def tracked(self) -> list[str]:
        return [p for p in self.git("ls-files", "-z").split("\0") if p]

    def tree_lines(self) -> Iterator[tuple[str, int, str]]:
        for path in self.tracked():
            file = self.root / path
            try:
                if file.is_symlink() or not file.is_file() or file.stat().st_size > MAX_FILE_BYTES:
                    continue
                data = file.read_bytes()
            except OSError:
                continue
            if b"\0" in data[:8192]:
                continue
            for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), start=1):
                yield path, number, line


def _unquote(path: str) -> str:
    if len(path) >= 2 and path[0] == path[-1] == '"':
        escaped = path[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape")
        return escaped.encode("latin-1").decode("utf-8", "replace")
    return path


def load_waivers(path: Path, today: dt.date | None = None) -> tuple[list[dict], list[Finding]]:
    """Return (entries, problems). An entry needs owner, reason and a future expiry."""
    today = today or dt.date.today()
    if not path.exists():
        return [], []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read waivers {path.name}: {exc}") from exc
    raw = data.get("waivers", []) if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise ValueError(f"{path.name}: `waivers` must be a list")
    entries: list[dict] = []
    problems: list[Finding] = []
    for index, entry in enumerate(raw, start=1):
        if not isinstance(entry, dict):
            problems.append(Finding("expired-waiver", path.name, index, f"waiver {index} is not an object", "Catylist Code Law 2"))
            continue
        missing = [k for k in ("rule", "path", "owner", "reason", "expires") if not entry.get(k)]
        if missing:
            problems.append(Finding(
                "expired-waiver", path.name, index, f"waiver {index} lacks {', '.join(missing)}", "Catylist Code Law 2",
            ))
            continue
        try:
            expires = dt.date.fromisoformat(str(entry["expires"]))
        except ValueError:
            problems.append(Finding(
                "expired-waiver", path.name, index, f"waiver {index} has no ISO expiry date", "Catylist Code Law 2",
            ))
            continue
        if expires < today:
            problems.append(Finding(
                "expired-waiver", path.name, index,
                f"waiver {index} for {entry['rule']} {entry['path']} expired {expires}", "Catylist Code Law 2",
            ))
            continue
        entries.append(entry)
    return entries, problems


def waived(finding: Finding, entries: Iterable[dict]) -> bool:
    return any(
        entry["rule"] == finding.rule
        and fnmatch.fnmatchcase(finding.path, str(entry["path"]))
        and str(entry.get("detail", "")) in finding.detail
        for entry in entries
    )


@dataclass
class Result:
    outcome: str
    scope: str
    findings: list[Finding]
    waived: list[Finding]
    error: str = ""


def scan(
    root: Path,
    rules: Rules,
    *,
    base: str | None = None,
    head: str = "HEAD",
    tree: bool = False,
    waivers: Path | None = None,
    today: dt.date | None = None,
) -> Result:
    repository = Repository(root)
    scope = "tracked files at HEAD" if tree else f"{(base or '')[:12]}..{head}"
    if not tree and not repository.has_commit(base or ""):
        raise RuntimeError(f"diff base {base!r} is unknown; scan with --tree instead")
    findings: list[Finding] = []
    if tree:
        paths = repository.tracked()
        lines: Iterable[tuple[str, int, str]] = repository.tree_lines()
    else:
        assert base is not None
        paths = repository.added_paths(base, head)
        lines = (*repository.added_lines(base, head), *repository.commit_messages(base, head))
    for path in paths:
        findings += scan_path(rules, path)
    for path, number, text in lines:
        findings += scan_line(rules, path, number, text)
    entries, problems = load_waivers(waivers or root / DEFAULT_WAIVERS, today)
    unique = {f.key(): f for f in findings}
    open_findings = sorted((f for f in unique.values() if not waived(f, entries)), key=Finding.key) + problems
    covered = sorted((f for f in unique.values() if waived(f, entries)), key=Finding.key)
    return Result("violation" if open_findings else "pass", scope, open_findings, covered)


def render(result: Result, repo_name: str, output_format: str) -> str:
    if output_format == "json":
        return json.dumps({
            "standard": STANDARD,
            "check": "commit-scan",
            "repository": repo_name,
            "outcome": result.outcome,
            "scope": result.scope,
            "error": result.error,
            "findings": [asdict(f) for f in result.findings],
            "waived": [asdict(f) for f in result.waived],
        }, indent=2, sort_keys=True) + "\n"
    if output_format == "github":
        lines = []
        for f in result.findings:
            location = f"file={f.path},line={max(f.line, 1)}," if not f.path.startswith("commit ") else ""
            lines.append(f"::warning {location}title={STANDARD} {f.rule}::{f.detail} ({f.evidence or 'path'})")
        if result.error:
            lines.append(f"::warning title={STANDARD} commit scan::indeterminate: {result.error}")
        return "\n".join(lines) + ("\n" if lines else "")
    lines = [f"### {STANDARD} commit scan: {result.outcome}", "", f"Repository: `{repo_name}`", f"Scope: {result.scope}", ""]
    if result.error:
        lines += [f"Indeterminate: {result.error}", ""]
    if result.findings:
        lines += ["| Rule | Location | Detail | Evidence (redacted) | Source |", "|---|---|---|---|---|"]
        lines += [f"| {f.rule} | `{f.path}:{f.line}` | {f.detail} | `{f.evidence}` | {f.source} |" for f in result.findings]
    elif not result.error:
        lines.append("No open findings.")
    if result.waived:
        lines += ["", f"{len(result.waived)} finding(s) covered by unexpired waivers."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", type=Path, help="governed repository checkout")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--base")
    group.add_argument("--tree", action="store_true")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--repo-name", default="")
    parser.add_argument("--waivers", type=Path, help=f"waiver file (default ROOT/{DEFAULT_WAIVERS})")
    parser.add_argument("--corpus", type=Path, help=f"corpus directory (default ${corpus.ENVIRONMENT} or the cache)")
    parser.add_argument("--format", choices=("markdown", "json", "github"), default="markdown")
    parser.add_argument("--report-only", action="store_true", help="always exit 0 (Catylist ADR-0007 §2.5)")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    repo_name = args.repo_name or root.name
    try:
        rules = Rules(dest=args.corpus)
        result = scan(root, rules, base=args.base, head=args.head, tree=args.tree, waivers=args.waivers)
    except (corpus.CorpusError, RuntimeError, ValueError, OSError) as exc:
        scope = "tracked files at HEAD" if args.tree else f"{(args.base or '')[:12]}..{args.head}"
        result = Result("indeterminate", scope, [], [], str(exc))
    sys.stdout.write(render(result, repo_name, args.format))
    if args.report_only:
        return 0
    return {"pass": 0, "violation": 1}.get(result.outcome, 2)


if __name__ == "__main__":
    sys.exit(main())
