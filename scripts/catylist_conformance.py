#!/usr/bin/env python3
"""Compare one repository with its Catylist inventory entry (Catylist ADR-0022, issue 23).

Read-only. It checks the AES-003 manifest and scopes in a checkout against the
entry's desired state and, when asked, the live rulesets and a pull request's
commit signatures. The inventory is the authority: a value it leaves undecided
is reported as unverified, never guessed and never counted as conforming.

Outcomes and exit status: conforming 0, nonconforming 1, error 2, unverified 3
(nothing is wrong, but some evidence is missing). Standard library only.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aems.structured import StructuredDataError, load_structured  # noqa: E402
from aems_scope_coverage import coverage  # noqa: E402
import catylist_rulesets as cr  # noqa: E402
import ruleset_drift_audit as audit  # noqa: E402

SCHEMA = "aems.catylist-conformance.v1"
EXIT_CODES = {"conforming": 0, "nonconforming": 1, "error": 2, "unverified": 3}
MANIFEST = "aes-manifest.yaml"
BRANCHES = ("dev-daily", "fitment", "main")
GITHUB_ACTIONS, RING_0 = "github-actions", "catylist-ring-0"


@dataclasses.dataclass
class Result:
    repository: str
    revision: int | None = None
    findings: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    unverified: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    notes: list[tuple[str, str]] = dataclasses.field(default_factory=list)

    @property
    def outcome(self) -> str:
        return "nonconforming" if self.findings else "unverified" if self.unverified else "conforming"


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _is_revision(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def find_entry(inventory: Any, repository: str) -> dict[str, Any]:
    for entry in cr.validate_inventory(inventory):
        if entry["full_name"].lower() == repository.lower():
            return entry
    raise ValueError(f"{repository} is not in the Catylist inventory")


def expected_standards(inventory: dict[str, Any], desired: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """{standard: (applicability, reason)}; an entry's own value overrides the baseline."""
    result = {str(name): ("applicable", "") for name in _mapping(inventory.get("baseline")).get("standards") or []}
    for item in desired.get("standards") or []:
        result[str(item["id"])] = (str(item.get("applicability")), str(item.get("reason") or ""))
    return result


def declared_standards(manifest: dict[str, Any]) -> dict[str, str]:
    """Repository-level applicability from ``standards.applicable`` and the named blocks."""
    standards = _mapping(manifest.get("standards"))
    result: dict[str, str] = {}

    def declare(name: str, applicability: str) -> None:
        # The answer must not depend on the order of the keys in the manifest.
        if result.setdefault(name, applicability) != applicability:
            result[name] = "contradictory"

    for key, value in standards.items():
        if key == "applicable":
            for item in value if isinstance(value, list) else []:
                name = item.get("id") if isinstance(item, dict) else item
                if name:
                    declare(str(name), "applicable")
        elif isinstance(value, dict) and value.get("id"):
            declare(str(value["id"]), str(value.get("applicability") or "applicable"))
    return result


def check_manifest(manifest: Any, entry: dict[str, Any], inventory: dict[str, Any], result: Result) -> None:
    if not isinstance(manifest, dict):
        result.findings.append(("manifest", f"{MANIFEST} is not a mapping"))
        return
    repository = _mapping(manifest.get("repository"))
    governance = _mapping(manifest.get("governance"))
    name = repository.get("full_name")
    if str(name or "").lower() != entry["full_name"].lower():
        result.findings.append(("manifest", f"repository.full_name is {name!r}, expected {entry['full_name']!r}"))
    for key in ("class", "ownership"):
        declared, expected = repository.get(key), entry.get(key)
        if expected is None:
            result.unverified.append(("manifest", f"the inventory gives no {key}"))
        elif declared is None:
            result.findings.append(("manifest", f"repository.{key} is missing; the inventory says {expected!r}"))
        elif declared != expected:
            result.findings.append(("manifest", f"repository.{key} is {declared!r}; the inventory says {expected!r}"))
    authority = governance.get("authority_repository")
    if authority != cr.CATYLIST_REPOSITORY:
        result.findings.append(("manifest", f"governance.authority_repository is {authority!r}, "
                                            f"expected {cr.CATYLIST_REPOSITORY!r}"))
    declared = governance.get("inventory_revision")
    if declared is None:
        result.findings.append(("manifest", "governance.inventory_revision is missing"))
    elif not _is_revision(declared):
        result.findings.append(("manifest", "governance.inventory_revision must be a whole number above zero"))
    elif result.revision is None:
        result.unverified.append(("manifest", "the inventory has no revision to compare with"))
    elif declared > result.revision:
        result.findings.append(("manifest", f"governance.inventory_revision is {declared}, "
                                            f"but the inventory is at {result.revision}"))
    elif declared < result.revision:
        result.notes.append(("manifest", f"last checked at inventory revision {declared}; "
                                         f"it is now at {result.revision}"))


def check_standards(manifest: dict[str, Any], expected: dict[str, tuple[str, str]], result: Result) -> None:
    declared = declared_standards(manifest)
    for name in sorted(expected):
        want, reason = expected[name]
        have = declared.get(name)
        if want == "undecided":
            result.unverified.append(("standards", f"{name} is undecided in the inventory: {reason}"))
        elif want == "applicable" and have != "applicable":
            result.findings.append(("standards", f"{name} applies, but the manifest "
                                                 + ("does not list it" if have is None else f"says {have}")))
        elif want == "not-applicable" and have not in (None, "not-applicable"):
            result.findings.append(("standards", f"{name} does not apply, but the manifest says {have}"))
    for name in sorted(set(declared) - set(expected)):
        result.notes.append(("standards", f"{name} is in the manifest, but the inventory does not mention it"))


def check_scopes(root: Path, manifest: dict[str, Any], desired: dict[str, Any], tracked: list[str],
                 result: Result) -> None:
    try:
        coverage(root, manifest, tracked)
    except ValueError as error:
        result.findings.append(("scopes", f"scope coverage does not hold: {error}"))
    expected = desired.get("scopes")
    if expected is None:
        reason = _mapping(desired.get("unresolved")).get("scopes") or "no reason given"
        result.unverified.append(("scopes", f"scopes are not settled in the inventory: {reason}"))
        return
    scopes = manifest.get("scopes") or []
    if not isinstance(scopes, list):
        return  # already a coverage finding
    want = {(str(s["id"]), str(s["path"]).rstrip("/")) for s in expected}
    have = {(str(s.get("id")), str(s.get("path") or "").rstrip("/")) for s in scopes if isinstance(s, dict)}
    for scope, path in sorted(want - have):
        result.findings.append(("scopes", f"the inventory lists scope {scope} at {path}/, the manifest does not"))
    for scope, path in sorted(have - want):
        result.findings.append(("scopes", f"the manifest lists scope {scope} at {path}/, the inventory does not"))


def expected_checks(inventory: dict[str, Any], desired: dict[str, Any],
                    apps: dict[str, int]) -> dict[str, set[tuple[str, int]]] | None:
    """{branch: {(context, App ID)}} from the inventory, or None while it is not settled."""
    own = desired.get("required_checks")
    adopted = desired.get("integration_branches")
    if not isinstance(own, dict) or not isinstance(adopted, bool):
        return None
    ring0 = _mapping(_mapping(inventory.get("baseline")).get("integration_checks")) if adopted else {}
    return {branch: {(str(c), apps[GITHUB_ACTIONS]) for c in own.get(branch) or []}
            | {(str(c), apps[RING_0]) for c in ring0.get(branch) or []} for branch in BRANCHES}


def _rulesets(checks: dict[str, set[tuple[str, int]]]) -> list[dict[str, Any]]:
    """The shape that ``cr.load_required_checks`` returns, which the drift audit reads."""
    return [{"name": cr.REQUIRED_CHECKS_PREFIX + branch, "rules": [{"parameters": {"required_status_checks": [
        {"context": context, "integration_id": app} for context, app in sorted(pairs)]}}]}
        for branch, pairs in sorted(checks.items()) if pairs]


def check_rulesets(gh: Any, entry: dict[str, Any], inventory: dict[str, Any], desired: dict[str, Any],
                   result: Result, *, fitment: Path, required: Path) -> None:
    name = entry["full_name"]
    configured = cr.load_required_checks(required)
    adopted_config = name.lower() in cr.load_adopted(fitment)
    apps = json.loads(required.read_text(encoding="utf-8"))["apps"]
    checks = expected_checks(inventory, desired, apps)
    if checks is None:
        reason = _mapping(desired.get("unresolved")).get("required_checks") or "no desired state recorded"
        result.unverified.append(("rulesets", "required checks are not settled in the inventory, so the AEMS "
                                              f"list was used instead: {reason}"))
        rulesets = configured.get(name.lower(), [])
    else:
        rulesets = _rulesets(checks)

        def pairs(items: list[dict[str, Any]]) -> dict[str, set[Any]]:
            return {r["name"]: audit._check_pairs(r["rules"][0]["parameters"]["required_status_checks"])
                    for r in items}
        if pairs(rulesets) != pairs(configured.get(name.lower(), [])):
            result.notes.append(("rulesets", "AEMS config/required-checks.json differs from the inventory; "
                                             "the inventory was used"))
    adopted = desired.get("integration_branches")
    if not isinstance(adopted, bool):
        adopted = adopted_config
    elif adopted != adopted_config:
        result.notes.append(("rulesets", "AEMS config/fitment.json differs from the inventory; "
                                         "the inventory was used"))
    live = audit.audit_repository(gh, name, adopted=adopted, required={name.lower(): rulesets})
    if live.visibility == audit.EXCLUDED:
        result.unverified.append(("rulesets", "the repository is not public, so its rulesets were not read"))
    source = "config/required-checks.json"
    label = source if checks is None else "the inventory"
    result.findings += [("rulesets", text.replace(source, label)) for text in live.drift]
    result.unverified += [("rulesets", text) for text in live.unverified]


def check_signatures(path: Path, result: Result) -> None:
    """Fold in a report from scripts/pr_signatures.py. A missing or unknown report is not a pass."""
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        outcome, details = report["outcome"], report["diagnostics"]
    except (OSError, ValueError, KeyError, TypeError):
        outcome, details = "indeterminate", ["the signature report is missing or unreadable"]
    if outcome == "violation":
        result.findings += [("signatures", str(text)) for text in details or ["a commit is not verified"]]
    elif outcome != "pass":
        result.unverified += [("signatures", str(text)) for text in details or ["the check was indeterminate"]]


def assess(root: Path, repository: str, inventory: dict[str, Any], tracked: list[str], *, gh: Any = None,
           signatures: Path | None = None, fitment: Path = audit.DEFAULT_FITMENT,
           required: Path = audit.DEFAULT_REQUIRED) -> Result:
    entry = find_entry(inventory, repository)
    revision = inventory.get("revision")
    result = Result(entry["full_name"], revision if _is_revision(revision) else None)
    if entry["default_branch_policy"] != cr.POLICY_PROTECTED:
        raise ValueError(f"{entry['full_name']} is not a protected repository, so it has no desired state")
    desired = entry.get("desired_state")
    if not isinstance(desired, dict):
        result.unverified.append(("inventory", "the inventory records no desired state for this repository"))
        desired = {}
    path = root / MANIFEST
    if path.is_symlink() or not path.is_file():
        result.findings.append(("manifest", f"{MANIFEST} is missing"))
    else:
        try:
            manifest = load_structured(path)
        except (StructuredDataError, UnicodeDecodeError) as error:
            result.findings.append(("manifest", f"{MANIFEST} cannot be read: {error}"))
        else:
            check_manifest(manifest, entry, inventory, result)
            if isinstance(manifest, dict):
                check_standards(manifest, expected_standards(inventory, desired), result)
                check_scopes(root, manifest, desired, tracked, result)
    if gh is not None:
        check_rulesets(gh, entry, inventory, desired, result, fitment=fitment, required=required)
    if signatures is not None:
        check_signatures(signatures, result)
    return result


def as_json(result: Result, inventory_commit: str | None) -> str:
    def items(values: list[tuple[str, str]]) -> list[dict[str, str]]:
        return [{"check": check, "message": message} for check, message in sorted(values)]
    return json.dumps({"schema": SCHEMA, "repository": result.repository, "outcome": result.outcome,
                       "inventory_revision": result.revision, "inventory_commit": inventory_commit,
                       "findings": items(result.findings), "unverified": items(result.unverified),
                       "notes": items(result.notes)}, indent=2, sort_keys=True) + "\n"


def as_markdown(result: Result, inventory_commit: str | None) -> str:
    lines = ["# Catylist conformance", "", f"- Repository: `{result.repository}`", f"- Outcome: **{result.outcome}**",
             f"- Inventory: revision {result.revision or 'none'}, commit `{inventory_commit or 'not recorded'}`", ""]
    for title, values in (("Does not conform", result.findings), ("Not verified", result.unverified),
                          ("Notes", result.notes)):
        if values:
            lines += [f"## {title}", ""] + [f"- {check}: {message}" for check, message in sorted(values)] + [""]
    lines += ["Not verified means that evidence is missing, which is not a pass."]
    return "\n".join(lines) + "\n"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None, *, gh: Any = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", default=".", type=Path, help="checkout of the repository to check")
    parser.add_argument("--repository", required=True, help="its owner/name")
    parser.add_argument("--inventory", required=True, type=Path, help="Catylist inventory/repositories.json")
    parser.add_argument("--inventory-commit", help="the Catylist commit the inventory came from, for the report")
    parser.add_argument("--rulesets", action="store_true",
                        help="also read the live rulesets (GITHUB_TOKEN; read-only)")
    parser.add_argument("--signatures", type=Path, help="report from scripts/pr_signatures.py to include")
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--markdown-output", type=Path)
    args = parser.parse_args(argv)
    try:
        inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
        tracked = subprocess.run(["git", "-C", str(args.root), "ls-files", "-z"], check=True,
                                 capture_output=True, text=True).stdout.split("\0")
        if args.rulesets and gh is None:
            gh = audit.GitHubClient(os.environ.get("GITHUB_TOKEN"), agent="aems-catylist-conformance")
        result = assess(args.root, args.repository, inventory, [p for p in tracked if p],
                        gh=gh if args.rulesets else None, signatures=args.signatures)
        markdown = as_markdown(result, args.inventory_commit)
        if args.json_output:
            _write(args.json_output, as_json(result, args.inventory_commit))
        if args.markdown_output:
            _write(args.markdown_output, markdown)
    except (cr.PlanError, OSError, ValueError, KeyError, TypeError, AttributeError,
            subprocess.CalledProcessError) as error:
        print(f"error: {type(error).__name__}: {error}", file=sys.stderr)
        return EXIT_CODES["error"]
    print(markdown, end="")
    return EXIT_CODES[result.outcome]


if __name__ == "__main__":
    sys.exit(main())
