#!/usr/bin/env python3
"""Turn security alerts that wait in GitHub's Security tab into one issue per repository.

Code scanning, Dependabot and secret scanning alerts are visible only in each repository's
Security tab. This script checks every repository of ``config/fitment.json`` and keeps one issue
labelled ``security-alerts`` open in each repository where an alert is open. It closes the issue
when no alert is open. The pipeline board lists the open ones.

The repositories, and the logs of this workflow, are public. The issue and the output therefore
never say which kind of alert is open, how many there are, or what they are about.

Standard library only. Exit codes: 0 every repository was checked, 1 something could not be
read or written, 2 unusable configuration or GitHub error before the first repository.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pipeline_board import DEFAULT_CONFIG, SECURITY_LABEL, BoardError, load_repositories  # noqa: E402
from ring0_sweep import Client, GitHubClient, GitHubError, skip_reason  # noqa: E402

KINDS = {"code scanning": "code-scanning", "Dependabot": "dependabot", "secret scanning": "secret-scanning"}
OPEN, CLEAR, OFF, UNREADABLE = "open", "clear", "off", "unreadable"
MARKER = "<!-- aems:security-alerts -->"
TITLE = "Security alerts are waiting for a decision"


def alert_state(gh: Client, repository: str, kind: str) -> str:
    """Whether one kind of alert is open, clear, switched off, or not readable by this token."""
    try:
        # hide_secret keeps the value of a leaked secret out of the response.
        secret = "&hide_secret=true" if kind == "secret-scanning" else ""
        return OPEN if gh.get(f"/repos/{repository}/{kind}/alerts?state=open&per_page=1{secret}") else CLEAR
    except GitHubError as exc:
        # The repository is in the installation, so 404 means that this feature has no results.
        if exc.status == 404 or (exc.status == 403 and any(
                words in str(exc).lower() for words in ("disabled", "not enabled", "must be enabled"))):
            return OFF
        return UNREADABLE


def issue_body(repository: str) -> str:
    return "\n".join([
        f"GitHub's [Security tab](https://github.com/{repository}/security) holds at least one open alert "
        "for this repository. Details stay there, because this issue is public.", "",
        "For each alert, do one of these:", "",
        "1. Fix it on a branch from `dev-daily`. The alert closes when the fix reaches the default branch.",
        "2. If the code should stay as it is, record why in the repository's waiver or triage document, "
        "with a plan and a review date. The owner then dismisses the alert with that reason.", "",
        "Automation can't dismiss alerts. This issue closes by itself when no alert is open, and it opens "
        "again if it is closed earlier.", "",
        "Kept up to date by the AEMS security-alerts workflow (docs/engineering/security-alerts.md).", "",
        MARKER])


def sync_issue(gh: Client, repository: str, waiting: bool, dry_run: bool) -> str:
    """Open, reopen or close the repository's issue. Returns what was done."""
    issues = gh.get_all(f"/repos/{repository}/issues?state=all&labels={SECURITY_LABEL}&per_page=100", limit=100)
    issue = next((i for i in issues if MARKER in (i.get("body") or "") and "pull_request" not in i), None)
    is_open = issue is not None and issue.get("state") == "open"
    if waiting == is_open:
        return "unchanged"
    action = ("reopened" if issue else "opened") if waiting else "closed"
    if dry_run:
        return f"would be {action}"
    if issue:
        change = {"state": "open"} if waiting else {"state": "closed", "state_reason": "completed"}
        gh.patch(f"/repos/{repository}/issues/{issue['number']}", change)
        return action
    try:
        gh.get(f"/repos/{repository}/labels/{SECURITY_LABEL}")
    except GitHubError as exc:
        if exc.status != 404:
            raise
        gh.post(f"/repos/{repository}/labels", {"name": SECURITY_LABEL, "color": "b60205"})
    gh.post(f"/repos/{repository}/issues", {
        "title": TITLE, "body": issue_body(repository), "labels": [SECURITY_LABEL],
        "assignees": [repository.split("/")[0]]})
    return action


def check(gh: Client, repository: str, dry_run: bool) -> tuple[str, bool]:
    """Check one repository. Returns a line for the public log, and whether all of it was read."""
    states = {name: alert_state(gh, repository, kind) for name, kind in KINDS.items()}
    unreadable = [name for name, state in states.items() if state == UNREADABLE]
    waiting = OPEN in states.values()
    if waiting or not unreadable:
        result = f"issue {sync_issue(gh, repository, waiting, dry_run)}"
    else:
        result = "issue left as it is"
    # When an alert is open, naming other kinds can identify it by elimination.
    if off := [name for name, state in states.items() if state == OFF]:
        result += ("; no results from one or more alert kinds" if waiting
                   else f"; no results from: {', '.join(off)}")
    if unreadable:
        result += ("; could not read one or more alert kinds" if waiting
                   else f"; could not read: {', '.join(unreadable)}")
    return result, not unreadable


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--dry-run", action="store_true", help="report without opening or closing issues")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, *, client: Client | None = None) -> int:
    args = parse_args(argv)
    gh = client or GitHubClient(os.environ.get("RING0_APP_TOKEN"), agent="aems-security-alerts")
    try:
        repositories = load_repositories(args.config)
        installed = {r["full_name"]: bool(r.get("private"))
                     for r in gh.get_all("/installation/repositories?per_page=100")}
    except (BoardError, GitHubError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    complete = True
    for repository in repositories:
        if reason := skip_reason(repository, installed):
            print(f"- {repository}: skipped, {reason}")
            continue
        try:
            line, read = check(gh, repository, args.dry_run)
        except (GitHubError, OSError) as exc:
            line, read = f"failed ({type(exc).__name__} {getattr(exc, 'status', '')})".replace(" )", ")"), False
        print(f"- {repository}: {line}")
        complete = complete and read
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main())
