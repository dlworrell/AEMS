#!/usr/bin/env python3
"""Pipeline board: where every change stands in the Catylist ADR-0013 flow.

Reads the repositories in config/fitment.json and reports, for each one, what
is waiting at every stage of topic -> dev-daily -> fitment -> main -> release,
and which pull requests carried each recent change ("#137 in promotion #138 in
release candidate #140"). The report is written as the body of one pinned AEMS
issue so the owner can see it at a glance; it never merges, approves or
changes any repository.

Standard library only. Exit codes: 0 report produced (and published unless
--dry-run), 2 unusable configuration or GitHub error.
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import os
import re
from pathlib import Path
import sys
import time
from typing import Any, Protocol

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ring0_sweep import (  # noqa: E402
    FULL_NAME_PATTERN, Client, GitHubClient, GitHubError, commit_check_runs, only_unrun_advisory_statuses)

DAILY = "dev-daily"
FITMENT = "fitment"
CONFIG_SCHEMA = "aems.fitment-config.v1"
DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "config" / "fitment.json"
BOARD_TITLE = "Pipeline board"
BOARD_LABEL = "pipeline-board"
SECURITY_LABEL = "security-alerts"  # issues kept by security_alerts.py
STAMP_PREFIX = "_Updated "
RECENT_DAYS = 14
MAX_RECENT = 10
# The Actions job has 10 minutes including setup. Give current state priority
# and leave time for the issue lookup and publication after collecting history.
CURRENT_BUDGET_SECONDS = 6 * 60
HISTORY_BUDGET_SECONDS = 8 * 60
REQUEST_TIMEOUT_SECONDS = 10
RING0_APP_ID = 5474337
PASSING_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})
COMMIT_SHA = re.compile(r"[0-9a-f]{40}")


class BoardError(RuntimeError):
    pass


class Reader(Protocol):
    def get(self, path: str) -> Any: ...
    def get_all(self, path: str, limit: int = 1000) -> list[Any]: ...


class ReadBudgetExpired(BoardError):
    pass


@dataclasses.dataclass(frozen=True)
class BoundedReader:
    reader: Reader
    deadline: float

    def check(self) -> None:
        if time.monotonic() >= self.deadline:
            raise ReadBudgetExpired("read budget exhausted")

    def get(self, path: str) -> Any:
        self.check()
        item = self.reader.get(path)
        self.check()
        return item

    def get_all(self, path: str, limit: int = 1000) -> list[Any]:
        self.check()
        items = self.reader.get_all(path, limit=limit)
        self.check()
        return items


def _problem(exc: Exception) -> str:
    return " ".join(str(exc).split()).replace("|", r"\|")[:120]


@dataclasses.dataclass(frozen=True)
class Change:
    """A merged topic pull request and how far it has travelled."""

    number: int
    title: str
    stage: str          # dev-daily, fitment, main or released
    promotion: int | None
    candidate: int | None
    release: str | None


@dataclasses.dataclass
class RepoStatus:
    repository: str
    default: str
    waiting_promotion: int = 0      # commits on dev-daily not yet on fitment
    waiting_candidate: int = 0      # commits on fitment not yet on main
    open_topic: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    open_promotion: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    open_candidate: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    stray: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    changes: list[Change] = dataclasses.field(default_factory=list)
    release: str | None = None
    problem: str | None = None
    fitment_gate: str | None = None
    history_problem: str | None = None
    security_issue: int | None = None  # open issue kept by security_alerts.py
    repository_id: int | None = None  # immutable ID for evidence-ledger reconciliation


def load_repositories(path: Path) -> list[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    repos = data.get("repositories") if isinstance(data, dict) else None
    if not isinstance(data, dict) or data.get("schema") != CONFIG_SCHEMA or not isinstance(repos, list):
        raise BoardError(f"{path}: not an {CONFIG_SCHEMA} file")
    seen: set[str] = set()
    for repo in repos:
        if not isinstance(repo, str) or not FULL_NAME_PATTERN.match(repo) or repo.lower() in seen:
            raise BoardError(f"{path}: bad or duplicate repository {repo!r}")
        seen.add(repo.lower())
    return list(repos)


def _contains(gh: Reader, repo: str, sha: str, ref: str) -> bool:
    """True when commit ``sha`` is reachable from ``ref``.

    A failed compare is not "not contained". The caller marks that report section unverified
    rather than claiming that a change is absent or at an earlier stage.
    """
    status = gh.get(f"/repos/{repo}/compare/{sha}...{ref}").get("status")
    return status in ("ahead", "identical")


def _ahead(gh: Reader, repo: str, base: str, head: str) -> int:
    """Commits on ``head`` not on ``base``; a failing compare raises (see ``_contains``)."""
    return int(gh.get(f"/repos/{repo}/compare/{base}...{head}").get("ahead_by", 0))


def _merged(gh: Reader, repo: str, base: str, head: str | None = None) -> list[dict[str, Any]]:
    """Merged pull requests into ``base`` (optionally from ``head``), oldest merge first."""
    pulls = gh.get_all(f"/repos/{repo}/pulls?state=closed&base={base}&sort=updated&direction=desc&per_page=50",
                       limit=50)
    merged = [p for p in pulls if p.get("merged_at") and p.get("merge_commit_sha")
              and (head is None or p.get("head", {}).get("ref") == head)]
    return sorted(merged, key=lambda p: p["merged_at"])


def _carrier(gh: Reader, repo: str, sha: str, carriers: list[dict[str, Any]]) -> int | None:
    """The first merged carrier pull request whose merge commit contains ``sha``."""
    for pull in carriers:
        if _contains(gh, repo, sha, pull["merge_commit_sha"]):
            return pull["number"]
    return None


def _ring0_check(gh: Reader, repo: str, sha: str, name: str) -> dict[str, Any] | None:
    """Use only the required producer's latest result on this exact commit."""
    query = "fitment%2Fsource" if name == "fitment/source" else name
    response = gh.get(f"/repos/{repo}/commits/{sha}/check-runs?check_name={query}&filter=all&per_page=100")
    runs = [run for run in response.get("check_runs", []) if run.get("name") == name
            and run.get("head_sha") == sha and (run.get("app") or {}).get("id") == RING0_APP_ID]
    return max(runs, key=lambda run: run["id"], default=None)


def _gate_reason(repo: str, run: dict[str, Any] | None) -> str:
    if not run or run.get("status") != "completed":
        return "waiting on Ring 0 `fitment`; inspect the Fitment Cycle"
    summary = (run.get("output") or {}).get("summary") or ""
    if run.get("conclusion") == "success":
        reason = "Ring 0 fitment review passed; waiting for the release-candidate PR to open"
    else:
        blockers = []
        if "- Tests:" in summary:
            blockers.append("hosted checks")
        if "- Review:" in summary:
            blockers.append("review unavailable")
        if "- Open blocker or major fitment issues:" in summary:
            blockers.append("open reviewer findings")
        reason = "fitment held: " + (", ".join(blockers) or "inspect the Ring 0 gate")
    return f"{reason} ([last fitment gate](https://github.com/{repo}/runs/{run['id']}))"


def _promotion_status(gh: Reader, repo: str, detail: dict[str, Any], *, candidate: bool) -> str:
    sha = (detail.get("head") or {}).get("sha") or ""
    if not isinstance(sha, str) or not COMMIT_SHA.fullmatch(sha):
        return "cannot verify the candidate SHA; refresh GitHub"
    prefix = f"[`{sha[:12]}`](https://github.com/{repo}/commit/{sha}): "
    source = _ring0_check(gh, repo, sha, "fitment/source")
    if not source or source.get("status") != "completed":
        return prefix + "waiting on Ring 0 `fitment/source`; inspect the Fitment Cycle"
    if source.get("conclusion") != "success":
        return prefix + f"Ring 0 [`fitment/source`](https://github.com/{repo}/runs/{source['id']}) did not pass"
    review = ""
    if candidate:
        gate = _ring0_check(gh, repo, sha, "fitment")
        if not gate or gate.get("status") != "completed" or gate.get("conclusion") != "success":
            return prefix + _gate_reason(repo, gate)
        review = f" ([fitment review](https://github.com/{repo}/runs/{gate['id']}))"
    if detail.get("draft"):
        return prefix + "draft; the owner must mark it ready"
    state = detail.get("mergeable_state")
    if state == "clean":
        return prefix + "ready to merge; owner action" + review
    if state == "unstable" and only_unrun_advisory_statuses(gh, repo, sha) and all(
            run.get("status") == "completed" and run.get("conclusion") in PASSING_CONCLUSIONS
            for run in commit_check_runs(gh, repo, sha)):
        return prefix + "ready to merge; owner action (the advisory Capy review could not run)" + review
    if state == "dirty":
        return prefix + "merge conflict; resolve it before promotion"
    if state == "behind":
        return prefix + "behind the base branch; inspect GitHub’s update requirement"
    return prefix + "Ring 0 gates passed; inspect hosted checks, reviews, or other GitHub merge requirements" + review


def inspect_current(gh: Reader, repo: str) -> RepoStatus:
    meta = gh.get(f"/repos/{repo}")
    status = RepoStatus(repository=repo, default=meta["default_branch"], repository_id=meta.get("id"))
    main = status.default
    try:
        gh.get(f"/repos/{repo}/branches/{DAILY}")
        fitment_branch = gh.get(f"/repos/{repo}/branches/{FITMENT}")
    except GitHubError as exc:
        if exc.status != 404:
            raise
        status.problem = "dev-daily or fitment branch missing"
        return status
    status.waiting_promotion = _ahead(gh, repo, FITMENT, DAILY)
    status.waiting_candidate = _ahead(gh, repo, main, FITMENT)

    for pull in sorted(gh.get_all(f"/repos/{repo}/pulls?state=open&per_page=100", limit=100),
                       key=lambda p: p["number"]):
        base, head = pull["base"]["ref"], pull["head"]["ref"]
        entry = {"number": pull["number"], "title": pull["title"], "url": pull["html_url"],
                 "author": pull.get("user", {}).get("login", ""), "draft": bool(pull.get("draft"))}
        if base == FITMENT and head == DAILY:
            status.open_promotion.append(entry)
        elif base == main and head == FITMENT:
            status.open_candidate.append(entry)
        elif base == DAILY:
            status.open_topic.append(entry)
        elif base == main:
            status.stray.append(entry)  # skips the flow; the fitment/source check blocks it
    for entry in status.open_promotion + status.open_candidate:
        detail = gh.get(f"/repos/{repo}/pulls/{entry['number']}")
        entry["gate_status"] = _promotion_status(gh, repo, detail, candidate=entry in status.open_candidate)
    if status.waiting_candidate and not status.open_candidate:
        head = (fitment_branch.get("commit") or {}).get("sha") or ""
        if COMMIT_SHA.fullmatch(head):
            status.fitment_gate = (f"[`{head[:12]}`](https://github.com/{repo}/commit/{head}): "
                                   + _gate_reason(repo, _ring0_check(gh, repo, head, "fitment")))

    alerts = gh.get_all(f"/repos/{repo}/issues?state=open&labels={SECURITY_LABEL}&per_page=10", limit=10)
    status.security_issue = next((i["number"] for i in alerts if "pull_request" not in i), None)

    releases = gh.get_all(f"/repos/{repo}/releases?per_page=1", limit=1)
    status.release = releases[0]["tag_name"] if releases else None
    return status


def collect_history(gh: Reader, status: RepoStatus, now: dt.datetime) -> list[Change]:
    repo, main = status.repository, status.default
    since = now - dt.timedelta(days=RECENT_DAYS)
    topics = [p for p in _merged(gh, repo, DAILY)
              if p.get("head", {}).get("ref") != FITMENT
              and dt.datetime.fromisoformat(p["merged_at"].replace("Z", "+00:00")) >= since]
    topics = topics[-MAX_RECENT:]
    promotions = _merged(gh, repo, FITMENT, DAILY) if topics else []
    candidates = _merged(gh, repo, main, FITMENT) if topics else []
    changes = []
    for pull in topics:
        # The stage comes from ancestry alone; the carrier pull request is optional detail, because a
        # squash merge, a direct push or a carrier outside the scanned window has none to show.
        sha = pull["merge_commit_sha"]
        on_fitment = _contains(gh, repo, sha, FITMENT)
        on_main = on_fitment and _contains(gh, repo, sha, main)
        released = on_main and bool(status.release) and _contains(gh, repo, sha, status.release)
        promotion = _carrier(gh, repo, sha, promotions) if on_fitment else None
        candidate = _carrier(gh, repo, sha, candidates) if on_main else None
        stage = ("released" if released else "main" if on_main else
                 "fitment" if on_fitment else "dev-daily")
        changes.append(Change(pull["number"], pull["title"], stage, promotion, candidate,
                              status.release if released else None))
    return changes


def inspect(gh: Reader, repo: str, now: dt.datetime) -> RepoStatus:
    """Inspect one repository, including history, without a board-wide budget."""
    status = inspect_current(gh, repo)
    if not status.problem:
        status.changes = collect_history(gh, status, now)
    return status


def _link(repo: str, number: int) -> str:
    return f"[#{number}](https://github.com/{repo}/pull/{number})"


def _chain(repo: str, change: Change) -> str:
    parts = [_link(repo, change.number)]
    if change.stage == "dev-daily":
        return " → ".join(parts + ["awaiting promotion"])
    parts.append(f"in promotion {_link(repo, change.promotion)}" if change.promotion
                 else "on fitment (carrier unknown)")
    if change.stage == "fitment":
        return " → ".join(parts + ["awaiting RC"])
    parts.append(f"in RC {_link(repo, change.candidate)}" if change.candidate else "on main (carrier unknown)")
    parts.append(f"released {change.release}" if change.release else "not in a release yet")
    return " → ".join(parts)


STAGE_MARK = {"dev-daily": "🟡 dev-daily", "fitment": "🟠 fitment", "main": "🟢 main", "released": "✅ released"}


def render(statuses: list[RepoStatus], now: dt.datetime) -> str:
    lines = ["# Pipeline board", "",
             f"{STAMP_PREFIX}{now.strftime('%Y-%m-%d %H:%M')} UTC by the AEMS pipeline-board workflow "
             "(Catylist ADR-0013). Read-only: it never merges or approves._", ""]
    needs = []
    for s in statuses:
        for pr in s.open_promotion:
            needs.append(f"- **{s.repository}** promotion {_link(s.repository, pr['number'])} "
                         f"(dev-daily → fitment): {pr['gate_status']}")
        for pr in s.open_candidate:
            needs.append(f"- **{s.repository}** release candidate {_link(s.repository, pr['number'])} "
                         f"(fitment → {s.default}): {pr['gate_status']}")
        for pr in s.stray:
            needs.append(f"- **{s.repository}** {_link(s.repository, pr['number'])} targets main directly "
                         f"({pr['author']}); route it through dev-daily or close it")
        if s.security_issue:
            needs.append(f"- **{s.repository}** has security alerts waiting for a decision: "
                         f"[#{s.security_issue}](https://github.com/{s.repository}/issues/{s.security_issue})")
        if s.waiting_candidate and not s.open_candidate and not s.problem:
            detail = s.fitment_gate or "the fitment cycle opens a release candidate once fitment passes"
            needs.append(f"- **{s.repository}**: {s.waiting_candidate} commit(s) on fitment are not on "
                         f"{s.default} yet; {detail}")
    unavailable = [s.repository for s in statuses if s.problem]
    lines += ["## Needs you", ""]
    if unavailable:
        lines += ["Current status could not be verified for: " + ", ".join(unavailable) + ".", ""]
    if needs:
        lines += needs
    else:
        lines += ["No owner actions verified in the available results." if unavailable
                  else "Nothing to merge right now."]
    lines.append("")

    lines += ["## Stages", "",
              "| Repository | Topic PRs open | dev-daily → fitment | fitment → main | Last release |",
              "|---|---|---|---|---|"]
    for s in statuses:
        if s.problem:
            lines.append(f"| {s.repository} | ⚠️ {s.problem} | | | |")
            continue
        topic = ", ".join(_link(s.repository, p["number"]) for p in s.open_topic) or "—"
        promo = (f"{s.waiting_promotion} commit(s)" + (
            f" in {_link(s.repository, s.open_promotion[0]['number'])}" if s.open_promotion else "")
        ) if s.waiting_promotion else "up to date"
        cand = (f"{s.waiting_candidate} commit(s)" + (
            f" in {_link(s.repository, s.open_candidate[0]['number'])}" if s.open_candidate else "")
        ) if s.waiting_candidate else "up to date"
        lines.append(f"| {s.repository} | {topic} | {promo} | {cand} | {s.release or '—'} |")
    lines.append("")

    missing_history = [s for s in statuses if s.history_problem or s.problem]
    flight = [(s, c) for s in statuses for c in reversed(s.changes) if c.stage in ("dev-daily", "fitment")]
    lines += ["## In flight", ""]
    if missing_history:
        lines += ["Recent history incomplete (current status is listed above):", ""]
        lines += [f"- {s.repository}: {s.history_problem or 'current status unavailable'}"
                  for s in missing_history]
        lines.append("")
    empty_flight = ("No in-flight changes verified in the available history." if missing_history
                    else "Nothing between dev-daily and main.")
    lines += [f"- {STAGE_MARK[c.stage]}: **{s.repository}** {_chain(s.repository, c)}: {c.title}"
              for s, c in flight] or [empty_flight]
    lines.append("")

    landed = [s for s in statuses if any(c.stage in ("main", "released") for c in s.changes)]
    lines += [f"## Landed in the last {RECENT_DAYS} days", ""]
    if not landed:
        lines += ["No landed changes verified in the available history." if missing_history
                  else "Nothing reached main recently.", ""]
    for s in landed:
        done = [c for c in reversed(s.changes) if c.stage in ("main", "released")]
        lines += [f"<details><summary><b>{s.repository}</b>: {len(done)} change(s)</summary>", ""]
        lines += [f"- {STAGE_MARK[c.stage]}: {_chain(s.repository, c)}: {c.title}" for c in done]
        lines += ["", "</details>", ""]
    return "\n".join(lines).rstrip() + "\n"


def _without_stamp(body: str) -> str:
    return "\n".join(line for line in (body or "").splitlines() if not line.startswith(STAMP_PREFIX))


def publish(gh: Client, repo: str, body: str) -> str:
    """Create or update the board issue. Returns created, updated or unchanged."""
    issues = gh.get_all(f"/repos/{repo}/issues?state=open&labels={BOARD_LABEL}&per_page=10", limit=10)
    board = next((i for i in issues if i.get("title") == BOARD_TITLE and "pull_request" not in i), None)
    if board is None:
        gh.post(f"/repos/{repo}/issues", {"title": BOARD_TITLE, "body": body, "labels": [BOARD_LABEL]})
        return "created"
    if _without_stamp(board.get("body") or "") == _without_stamp(body):
        return "unchanged"
    gh.patch(f"/repos/{repo}/issues/{board['number']}", {"body": body})
    return "updated"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--board-repository", default="dlworrell/AEMS")
    parser.add_argument("--dry-run", action="store_true", help="print the board instead of publishing it")
    parser.add_argument("--notion-plan-input", type=Path,
                        help="with --dry-run, emit a report-only Notion run plan from local JSON evidence")
    args = parser.parse_args(argv)
    if args.notion_plan_input is not None and not args.dry_run:
        parser.error("--notion-plan-input requires --dry-run")
    return args


def _notion_plan_input(path: Path) -> dict[str, Any]:
    # Bound the offline evidence file before decoding it; never log its contents.
    limit = 4 * 1024 * 1024
    with path.open("rb") as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise BoardError("Notion evidence input exceeds 4 MiB")
    data = json.loads(raw)
    if (not isinstance(data, dict) or type(data.get("complete")) is not bool
            or not isinstance(data.get("runs"), list) or not isinstance(data.get("existing"), list)):
        raise BoardError("Notion evidence requires complete (boolean), runs and existing (lists)")
    return data


def main(argv: list[str] | None = None, *, reader: Reader | None = None, writer: Client | None = None,
         now: dt.datetime | None = None) -> int:
    args = parse_args(argv)
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        repos = load_repositories(args.config)
        notion_input = (_notion_plan_input(args.notion_plan_input)
                        if args.notion_plan_input is not None else None)
        reader = reader or GitHubClient(os.environ.get("RING0_APP_TOKEN") or os.environ.get("GITHUB_TOKEN"),
                                        agent="aems-pipeline-board", timeout=REQUEST_TIMEOUT_SECONDS)
        started = time.monotonic()
        current = BoundedReader(reader, started + CURRENT_BUDGET_SECONDS)
        history = BoundedReader(reader, started + HISTORY_BUDGET_SECONDS)
        statuses = []
        for repo in repos:
            print(f"board: current status for {repo}", file=sys.stderr, flush=True)
            try:
                statuses.append(inspect_current(current, repo))
            except ReadBudgetExpired:
                raise BoardError(f"current status budget exhausted at {repo}; board not updated") from None
            except (GitHubError, OSError) as exc:
                statuses.append(RepoStatus(repository=repo, default="?", problem=f"unreadable ({_problem(exc)})"))
        for status in statuses:
            if status.problem:
                continue
            try:
                history.check()
                print(f"board: recent history for {status.repository}", file=sys.stderr, flush=True)
                status.changes = collect_history(history, status, now)
            except ReadBudgetExpired:
                status.history_problem = "read budget exhausted"
            except (GitHubError, OSError) as exc:
                status.history_problem = f"unreadable ({_problem(exc)})"
        if notion_input is not None:
            from notion_run_plan import plan_runs
            plan = plan_runs(statuses, notion_input["runs"], notion_input["existing"],
                             complete=notion_input["complete"])
            print(json.dumps(plan, indent=2, sort_keys=True))
            return 2 if not plan["complete"] or plan["conflicts"] else 0
        body = render(statuses, now)
        if args.dry_run:
            print(body)
            return 0
        if statuses and all(status.problem for status in statuses):
            raise BoardError("no current repository status could be verified; board not updated")
        writer = writer or GitHubClient(os.environ.get("BOARD_TOKEN") or os.environ.get("GITHUB_TOKEN"),
                                        agent="aems-pipeline-board")
        print("board: publishing", file=sys.stderr, flush=True)
        try:
            print(f"board {publish(writer, args.board_repository, body)}")
        except (GitHubError, OSError, ValueError) as exc:
            raise BoardError(f"publish board: {_problem(exc)}") from None
        return 0
    except (BoardError, GitHubError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
