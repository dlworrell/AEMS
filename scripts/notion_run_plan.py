"""Pure, report-only plan for recording completed GitHub Actions attempts in Notion.

Inputs are normalized from authoritative reads by the caller. No API access or
writes are performed here. The existing ledger is assumed complete for the
queried keys only when explicitly confirmed. A later publisher must serialize
writes and read back the same key after an ambiguous response.
"""
from __future__ import annotations

import re
from typing import Any

REPO_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
SHA = re.compile(r"[0-9a-f]{40}")
REPORTER_PATH = ".github/workflows/pipeline-board.yml"
OUTCOMES = {
    "success": "Completed",
    "failure": "Failed",
    "timed_out": "Failed",
    "startup_failure": "Failed",
    "cancelled": "Cancelled",
    "action_required": "Blocked",
    "neutral": "Partial",
    "skipped": "Partial",
    "stale": "Partial",
}


def _positive(value: Any) -> bool:
    return type(value) is int and value > 0


def _source_attempt(run: dict[str, Any], allowed: dict[str, int]) -> tuple[str, dict[str, str]] | None:
    repository = run.get("repository")
    if not isinstance(repository, dict):
        return None
    name, repo_id = repository.get("full_name"), repository.get("id")
    if (not isinstance(name, str) or not REPO_NAME.fullmatch(name)
            or not _positive(repo_id) or allowed.get(name.lower()) != repo_id):
        return None
    run_id, attempt = run.get("id"), run.get("run_attempt")
    head, conclusion, path = run.get("head_sha"), run.get("conclusion"), run.get("path")
    if (not _positive(run_id) or not _positive(attempt)
            or not isinstance(head, str) or not SHA.fullmatch(head)
            or run.get("status") != "completed"
            or not isinstance(conclusion, str) or conclusion not in OUTCOMES
            or not isinstance(path, str) or not path.startswith(".github/workflows/")):
        return None
    return path.split("@", 1)[0], {
        "Run key": f"gh-actions/{repo_id}/{run_id}/{attempt}",
        "Name": f"GitHub Actions {name} run {run_id} attempt {attempt}",
        "Outcome": OUTCOMES[conclusion],
        "Output URL": f"https://github.com/{name}/actions/runs/{run_id}/attempts/{attempt}",
        "Summary": f"Completed workflow attempt: {conclusion}.",
        "Validation": f"Tested SHA {head}; CI outcome only, not PR acceptance.",
        "Next action": "Verify the current PR head and any outstanding review or owner gate separately.",
    }


def plan_runs(statuses: list[Any], runs: list[dict[str, Any]],
              existing: list[dict[str, Any]], *, complete: bool) -> dict[str, Any]:
    """Plan creates only; historical attempts and human-owned fields are immutable.

    The caller supplies the existing pipeline board RepoStatus objects and
    authoritative workflow run attempts plus existing Notion rows flattened by
    property name. A false completeness flag (pagination, access or read error)
    prevents every create. An exact duplicate is a no-op; a conflicting or
    duplicated key is reported without selection, update or deletion.
    """
    result: dict[str, Any] = {"creates": [], "conflicts": [], "skipped": 0,
                              "complete": complete is True, "unverified_repositories": []}
    if complete is not True:
        return result
    if not all(isinstance(row, dict) and "Run key" in row
               and (row["Run key"] is None or isinstance(row["Run key"], str))
               for row in existing):
        result["complete"] = False
        return result

    allowed: dict[str, int] = {}
    excluded: set[str] = set()
    for status in statuses:
        name = status.repository
        if not isinstance(name, str) or not REPO_NAME.fullmatch(name):
            continue
        key = name.lower()
        if status.problem or not _positive(status.repository_id) or key in allowed:
            excluded.add(key)
        else:
            allowed[key] = status.repository_id
    for key in excluded:
        allowed.pop(key, None)
    result["unverified_repositories"] = sorted(excluded)

    # Retain the source workflow identity until duplicates have been compared.
    # The reporter is excluded only after determining that its key is unambiguous.
    proposals: dict[str, tuple[str, dict[str, str]]] = {}
    conflicts: set[str] = set()
    for run in runs:
        attempt = _source_attempt(run, allowed) if isinstance(run, dict) else None
        if attempt is None:
            result["skipped"] += 1
            continue
        path, props = attempt
        if path == REPORTER_PATH:
            result["skipped"] += 1
        key = props["Run key"]
        if key in proposals and proposals[key] != attempt:
            conflicts.add(key)
        else:
            proposals[key] = attempt

    by_key: dict[str, list[dict[str, Any]]] = {}
    for row in existing:
        key = row.get("Run key")
        if isinstance(key, str) and key in proposals:
            by_key.setdefault(key, []).append(row)

    for key, (path, props) in sorted(proposals.items()):
        rows = by_key.get(key, [])
        if key in conflicts:
            result["conflicts"].append({"run_key": key, "reason": "duplicate or conflicting evidence"})
        elif path == REPORTER_PATH:
            continue
        elif len(rows) > 1:
            result["conflicts"].append({"run_key": key, "reason": "duplicate or conflicting evidence"})
        elif rows:
            # Compare only immutable evidence. Never replace a person's notes,
            # assignment, next action or related Notion task/project.
            fields = ("Run key", "Outcome", "Output URL", "Summary", "Validation")
            if any(rows[0].get(field) != props[field] for field in fields):
                result["conflicts"].append({"run_key": key, "reason": "existing evidence differs"})
        else:
            result["creates"].append({"properties": props})
    return result
