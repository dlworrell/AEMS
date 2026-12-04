#!/usr/bin/env python3
"""Fetch, verify and read the pinned AES-SEC-003 hostile-input corpus.

The corpus is the subset of SecLists named in ``config/aes-sec-003-seclists.json``
at one pinned commit. Nothing is vendored: ``fetch`` downloads each listed file
into a cache directory and refuses any file whose SHA-256 differs from the
manifest. Checks read the corpus through ``AES_SEC_003_CORPUS`` or ``--dest``.

Commands (exit codes follow the pass/violation/indeterminate outcomes of
Catylist ADR-0007 §2.3):

    aes_sec_003_corpus.py fetch  [--dest DIR]  0 pass; 2 indeterminate (download or digest failure)
    aes_sec_003_corpus.py verify [--dest DIR]  0 pass; 1 violation (digest mismatch); 2 indeterminate (missing)
    aes_sec_003_corpus.py path   [--dest DIR]  print the corpus directory
    aes_sec_003_corpus.py pin    --from DIR    print digests of a local SecLists checkout (maintainer use)

Pin refreshes and the unpinned canary are scripts/aes_sec_003_corpus_refresh.py.

The default cache is ``$XDG_CACHE_HOME/aems/seclists/<commit>`` (or
``~/.cache/...``). Decision: docs/adr/AEMS-ADR-003-seclists-reference-corpus.md.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable


AEMS_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = AEMS_ROOT / "config" / "aes-sec-003-seclists.json"
ENVIRONMENT = "AES_SEC_003_CORPUS"
# Set only by scripts/aes_sec_003_corpus_refresh.py, to run a test command
# against a candidate manifest. Evidence runs use the committed manifest.
MANIFEST_ENVIRONMENT = "AES_SEC_003_MANIFEST"
PASS, VIOLATION, INDETERMINATE = 0, 1, 2
MAX_FILE_BYTES = 8 * 1024 * 1024
TIMEOUT_SECONDS = 60
ALLOWED_RAW_BASE = "https://raw.githubusercontent.com/danielmiessler/SecLists"
_COMMIT = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


class CorpusError(Exception):
    """The manifest or the corpus cannot be trusted; report indeterminate."""


@dataclass(frozen=True)
class ListEntry:
    use: str
    path: str
    sha256: str
    checks: tuple[str, ...]


@dataclass(frozen=True)
class Manifest:
    commit: str
    raw_base: str
    lists: tuple[ListEntry, ...]

    def entry(self, use: str) -> ListEntry:
        for item in self.lists:
            if item.use == use:
                return item
        raise CorpusError(f"no SecLists list is pinned for {use!r}")


def _safe_relative(path: str) -> str:
    """Reject manifest paths that could escape the cache directory."""
    if not path or path.startswith("/") or "\\" in path or "\x00" in path:
        raise CorpusError(f"unsafe SecLists path in manifest: {path!r}")
    normal = posixpath.normpath(path)
    if normal != path or normal.startswith("..") or "/../" in f"/{normal}/":
        raise CorpusError(f"unsafe SecLists path in manifest: {path!r}")
    return path


def parse_manifest(data: object) -> Manifest:
    if not isinstance(data, dict):
        raise CorpusError("the manifest must be a JSON object")
    source = data.get("source")
    source = source if isinstance(source, dict) else {}
    commit = str(source.get("commit", ""))
    raw_base = str(source.get("raw_base", ""))
    if not _COMMIT.fullmatch(commit):
        raise CorpusError("source.commit must be a full 40-hex commit, never a branch or tag")
    if raw_base != ALLOWED_RAW_BASE:
        raise CorpusError(f"source.raw_base must be {ALLOWED_RAW_BASE}")
    entries: list[ListEntry] = []
    uses: set[str] = set()
    paths: set[str] = set()
    raw_lists = data.get("lists")
    for raw in raw_lists if isinstance(raw_lists, list) else []:
        if not isinstance(raw, dict):
            raise CorpusError("every list entry must be an object")
        entry = ListEntry(
            use=str(raw.get("use", "")),
            path=_safe_relative(str(raw.get("path", ""))),
            sha256=str(raw.get("sha256", "")),
            checks=tuple(str(check) for check in raw.get("checks", [])),
        )
        if not entry.use or entry.use in uses or entry.path in paths:
            raise CorpusError(f"duplicate or empty list entry: {entry.use!r} {entry.path!r}")
        if not _DIGEST.fullmatch(entry.sha256):
            raise CorpusError(f"{entry.path}: sha256 must be 64 lowercase hex digits")
        uses.add(entry.use)
        paths.add(entry.path)
        entries.append(entry)
    if not entries:
        raise CorpusError("the manifest pins no lists")
    return Manifest(commit=commit, raw_base=raw_base, lists=tuple(entries))


def load_manifest(path: Path | None = None) -> Manifest:
    path = path or Path(os.environ.get(MANIFEST_ENVIRONMENT) or MANIFEST)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CorpusError(f"cannot read {path}: {exc}") from exc
    return parse_manifest(data)


def default_dest(manifest: Manifest) -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "aems" / "seclists" / manifest.commit


def corpus_dir(manifest: Manifest | None = None) -> Path:
    """Directory the checks read: ``AES_SEC_003_CORPUS`` or the default cache."""
    configured = os.environ.get(ENVIRONMENT)
    if configured:
        return Path(configured)
    return default_dest(manifest or load_manifest())


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _download(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "aems-aes-sec-003/1"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as reply:  # fixed https base
        body = reply.read(MAX_FILE_BYTES + 1)
    if len(body) > MAX_FILE_BYTES:
        raise CorpusError(f"{url} exceeds {MAX_FILE_BYTES} bytes")
    return body


def fetch(manifest: Manifest, dest: Path, download: Callable[[str], bytes] = _download) -> list[str]:
    """Download and verify every pinned list; return the paths in place."""
    written: list[str] = []
    for entry in manifest.lists:
        target = dest / entry.path
        if target.is_file() and digest(target.read_bytes()) == entry.sha256:
            written.append(entry.path)
            continue
        url = f"{manifest.raw_base}/{manifest.commit}/{urllib.parse.quote(entry.path)}"
        try:
            body = download(url)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise CorpusError(f"could not download {entry.path}: {exc}") from exc
        actual = digest(body)
        if actual != entry.sha256:
            raise CorpusError(f"{entry.path}: SHA-256 {actual} does not match the pinned {entry.sha256}")
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".partial")
        partial.write_bytes(body)
        partial.replace(target)
        written.append(entry.path)
    return written


def verify(manifest: Manifest, dest: Path) -> tuple[list[str], list[str]]:
    """Return (missing, mismatched) list paths."""
    missing: list[str] = []
    mismatched: list[str] = []
    for entry in manifest.lists:
        target = dest / entry.path
        if not target.is_file():
            missing.append(entry.path)
        elif digest(target.read_bytes()) != entry.sha256:
            mismatched.append(entry.path)
    return missing, mismatched


def read_list(
    use: str,
    *,
    keep_comments: bool = False,
    dest: Path | None = None,
    manifest: Manifest | None = None,
) -> list[str]:
    """Lines of a pinned list, verified against its digest before use.

    Blank lines are dropped. Lines starting with ``#`` are dropped unless
    ``keep_comments`` is set (fuzzing lists use ``#`` as payload text).
    """
    manifest = manifest or load_manifest()
    entry = manifest.entry(use)
    target = (dest or corpus_dir(manifest)) / entry.path
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise CorpusError(f"{entry.path} is not fetched; run scripts/aes_sec_003_corpus.py fetch") from exc
    if digest(data) != entry.sha256:
        raise CorpusError(f"{entry.path} does not match its pinned SHA-256")
    lines = data.decode("utf-8", errors="replace").splitlines()
    return [
        line
        for line in lines
        if line.strip() and (keep_comments or not line.lstrip().startswith("#"))
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("fetch", "verify", "path", "pin"))
    parser.add_argument("--dest", type=Path)
    parser.add_argument("--from", dest="source", type=Path)
    parser.add_argument("--manifest", type=Path, help=f"default ${MANIFEST_ENVIRONMENT} or {MANIFEST.relative_to(AEMS_ROOT)}")
    args = parser.parse_args(argv)
    try:
        manifest = load_manifest(args.manifest)
        dest = args.dest or corpus_dir(manifest)
        if args.command == "path":
            print(dest)
            return PASS
        if args.command == "pin":
            if args.source is None:
                parser.error("pin needs --from <SecLists checkout at the pinned commit>")
            for entry in manifest.lists:
                print(f"{entry.use:24} {digest((args.source / entry.path).read_bytes())}  {entry.path}")
            return PASS
        if args.command == "fetch":
            written = fetch(manifest, dest)
            print(f"pass: {len(written)} SecLists files at {manifest.commit[:12]} verified in {dest}")
            return PASS
        missing, mismatched = verify(manifest, dest)
    except (CorpusError, OSError) as exc:
        print(f"indeterminate: {exc}", file=sys.stderr)
        return INDETERMINATE
    for path in mismatched:
        print(f"violation: {path} does not match its pinned SHA-256", file=sys.stderr)
    for path in missing:
        print(f"indeterminate: {path} is not fetched", file=sys.stderr)
    if mismatched:
        return VIOLATION
    if missing:
        return INDETERMINATE
    print(f"pass: all {len(manifest.lists)} pinned SecLists files verified in {dest}")
    return PASS


if __name__ == "__main__":
    sys.exit(main())
