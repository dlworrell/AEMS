#!/usr/bin/env python3
"""AES-SEC-003 static security checks for GitHub Actions workflows.

Each finding is a ``violation`` or an ``advisory``; advisories are reported and
never change the outcome. Rules:

    privileged-trigger      pull_request_target or workflow_run          violation
    unpinned-action         remote ``uses:`` not pinned to a 40-hex SHA  violation
    expression-injection    untrusted ``${{ }}`` context inside ``run:`` violation
    missing-permissions     no top-level ``permissions`` / write-all     violation
    pipe-to-shell           ``curl | sh`` style remote execution         violation
    persisted-credentials   checkout keeps the token in .git/config      advisory
    typed-input-expression  a ``boolean``/``choice``/``number`` input
                            inside ``run:``; GitHub validates its value  advisory
    pr-secrets              a job reachable from pull_request reads a
                            repository secret                            advisory

Authorities: Catylist ADR-0004 rule 4, ADR-0007 §2.3, ADR-0009 decision 9.
This is a source regression check, not a trust boundary: a pull request can
edit both a workflow and the copy of this script it runs.

AEMS stays standard-library only, so workflows are read by a small parser for
the YAML subset GitHub workflows use. Anchors, aliases, tags and other
constructs it does not understand make the file ``indeterminate``; they never
pass silently. Exit codes: 0 pass, 1 violation, 2 indeterminate;
``--report-only`` always exits 0.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import sys
from typing import Any


STANDARD = "AES-SEC-003"
PINNED = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
UNTRUSTED = re.compile(
    r"\$\{\{[^}]*\b(?:github\.event\.(?!repository\.name\b|pull_request\.(?:base|head)\.sha\b|before\b|after\b|number\b)"
    r"[A-Za-z0-9_.\[\]'\"*-]+|github\.head_ref|inputs\.[A-Za-z0-9_-]+|github\.event_path)[^}]*\}\}"
)
PIPE_TO_SHELL = re.compile(r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b")
SECRET_REF = re.compile(r"\$\{\{[^}]*\bsecrets\.(?!GITHUB_TOKEN\b)[A-Za-z0-9_]+")
INPUT_NAME = re.compile(r"\b(?:github\.event\.)?inputs\.([A-Za-z0-9_-]+)")
TYPED_INPUTS = {"boolean", "choice", "number"}
NOT_PR = re.compile(
    r"github\.event_name\s*(?:!=\s*'pull_request'|==\s*'(?:push|schedule|workflow_dispatch)')"
)


class WorkflowParseError(ValueError):
    """The file uses YAML this reader does not understand."""


# ---- minimal workflow YAML reader -----------------------------------------------------------

_KEY = re.compile(
    r"""^(?P<key>"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s"'#&*!|>\[\]{}-][^:]*?|-[^\s:][^:]*?)"""
    r"""\s*:(?:[ \t]+(?P<value>.*?))?\s*$"""
)


def _strip_comment(text: str) -> str:
    quote = ""
    for index, char in enumerate(text):
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'" and (index == 0 or text[index - 1] in " \t:[{,-"):
            quote = char
        elif char == "#" and (index == 0 or text[index - 1] in " \t"):
            return text[:index].rstrip()
    return text.rstrip()


def _split_flow(text: str) -> list[str]:
    parts, depth, quote, current = [], 0, "", ""
    for char in text:
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(current.strip())
            current = ""
            continue
        current += char
    if current.strip():
        parts.append(current.strip())
    return parts


def _scalar(text: str, number: int) -> Any:
    text = text.strip()
    if not text:
        return None
    if text[0] in "&*!":
        raise WorkflowParseError(f"line {number}: YAML anchors, aliases and tags are not supported")
    if text[0] == '"':
        if len(text) < 2 or text[-1] != '"':
            raise WorkflowParseError(f"line {number}: unterminated double-quoted string")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text[1:-1]
    if text[0] == "'":
        if len(text) < 2 or text[-1] != "'":
            raise WorkflowParseError(f"line {number}: unterminated single-quoted string")
        return text[1:-1].replace("''", "'")
    if text[0] == "[":
        if text[-1] != "]":
            raise WorkflowParseError(f"line {number}: multi-line flow sequences are not supported")
        return [_scalar(part, number) for part in _split_flow(text[1:-1])]
    if text[0] == "{":
        if text[-1] != "}":
            raise WorkflowParseError(f"line {number}: multi-line flow mappings are not supported")
        mapping = {}
        for part in _split_flow(text[1:-1]):
            match = _KEY.match(part)
            if not match:
                raise WorkflowParseError(f"line {number}: unsupported flow mapping entry {part!r}")
            mapping[_scalar(match["key"], number)] = _scalar(match["value"] or "", number)
        return mapping
    lowered = text.lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    if lowered in ("null", "~"):
        return None
    return text


class _Reader:
    def __init__(self, text: str) -> None:
        self.lines: list[tuple[int, str, int]] = []
        for number, raw in enumerate(text.splitlines(), start=1):
            if "\t" in raw[: len(raw) - len(raw.lstrip())]:
                raise WorkflowParseError(f"line {number}: tab indentation")
            self.lines.append((len(raw) - len(raw.lstrip(" ")), raw.rstrip(), number))

    def _content(self, index: int) -> str:
        return self.lines[index][1].lstrip(" ")

    def _indent(self, index: int) -> int:
        return self.lines[index][0]

    def _next(self, index: int) -> int:
        while index < len(self.lines):
            content = self._content(index)
            if content and not content.startswith("#") and content not in ("---", "..."):
                return index
            index += 1
        return index

    @staticmethod
    def _is_item(content: str) -> bool:
        return content == "-" or content.startswith("- ")

    def parse(self) -> Any:
        index = self._next(0)
        if index >= len(self.lines):
            return None
        value, index = self._block(index, self._indent(index))
        index = self._next(index)
        if index < len(self.lines):
            raise WorkflowParseError(f"line {self.lines[index][2]}: unexpected content after the document")
        return value

    def _block(self, index: int, indent: int) -> tuple[Any, int]:
        if self._is_item(self._content(index)):
            return self._sequence(index, indent)
        return self._mapping(index, indent)

    def _mapping(self, index: int, indent: int) -> tuple[dict, int]:
        result: dict[Any, Any] = {}
        while True:
            index = self._next(index)
            if index >= len(self.lines) or self._indent(index) < indent:
                return result, index
            number = self.lines[index][2]
            if self._indent(index) > indent:
                raise WorkflowParseError(f"line {number}: unexpected indentation")
            text = _strip_comment(self._content(index))
            if self._is_item(text):
                return result, index
            match = _KEY.match(text)
            if not match:
                raise WorkflowParseError(f"line {number}: expected `key: value`")
            key = _scalar(match["key"], number)
            result[key], index = self._value(match["value"], index + 1, indent, number)

    def _sequence(self, index: int, indent: int) -> tuple[list, int]:
        result: list[Any] = []
        while True:
            index = self._next(index)
            if index >= len(self.lines) or self._indent(index) < indent:
                return result, index
            content = self._content(index)
            number = self.lines[index][2]
            if self._indent(index) > indent:
                raise WorkflowParseError(f"line {number}: unexpected indentation")
            if not self._is_item(content):
                return result, index
            rest = content[1:].lstrip(" ")
            if not rest:
                value, index = self._value(None, index + 1, indent, number)
            elif _KEY.match(_strip_comment(rest)) and rest[0] not in "\"'[{":
                column = indent + len(content) - len(rest)
                self.lines[index] = (column, " " * column + rest, number)
                value, index = self._mapping(index, column)
            else:
                value, index = self._value(rest, index + 1, indent, number)
            result.append(value)

    def _value(self, value: str | None, index: int, indent: int, number: int) -> tuple[Any, int]:
        if not value:
            following = self._next(index)
            if following < len(self.lines):
                deeper = self._indent(following) > indent
                same_level_list = self._indent(following) == indent and self._is_item(self._content(following))
                if deeper or same_level_list:
                    return self._block(following, self._indent(following))
            return None, index
        if value[0] in "|>":
            if not re.fullmatch(r"[|>][+-]?[1-9]?|[|>][1-9][+-]", _strip_comment(value)):
                raise WorkflowParseError(f"line {number}: unsupported block scalar header {value!r}")
            body: list[tuple[int, str]] = []
            while index < len(self.lines):
                raw_indent, raw, _ = self.lines[index]
                if raw.strip() and raw_indent <= indent:
                    break
                body.append((raw_indent, raw))
                index += 1
            while body and not body[-1][1].strip():
                body.pop()
            margin = min((i for i, raw in body if raw.strip()), default=0)
            joiner = "\n" if value[0] == "|" else " "
            return joiner.join(raw[margin:] for _, raw in body), index
        parts = [_strip_comment(value)]
        while True:
            following = self._next(index)
            if following >= len(self.lines) or self._indent(following) <= indent:
                break
            parts.append(_strip_comment(self._content(following)))
            index = following + 1
        return _scalar(" ".join(parts), number), index


def load_workflow(text: str) -> Any:
    return _Reader(text).parse()


# ---- rules ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    severity: str
    rule: str
    where: str
    detail: str


def _triggers(document: dict) -> set[str]:
    on = document.get("on", document.get(True, {}))
    if isinstance(on, str):
        return {on}
    if isinstance(on, list):
        return {str(item) for item in on}
    if isinstance(on, dict):
        return {str(key) for key in on}
    return set()


def _typed_inputs(document: dict) -> set[str]:
    """Inputs whose every definition has a type GitHub validates."""
    on = document.get("on", document.get(True, {}))
    types: dict[str, set[str]] = {}
    if isinstance(on, dict):
        for trigger in ("workflow_dispatch", "workflow_call"):
            config = on.get(trigger)
            inputs = config.get("inputs") if isinstance(config, dict) else None
            for name, spec in (inputs.items() if isinstance(inputs, dict) else []):
                kind = spec.get("type", "string") if isinstance(spec, dict) else "string"
                types.setdefault(str(name), set()).add(str(kind))
    return {name for name, kinds in types.items() if kinds <= TYPED_INPUTS}


def _only_typed_inputs(expression: str, typed: set[str]) -> bool:
    """True when the expression's only untrusted references are typed inputs."""
    names = INPUT_NAME.findall(expression)
    stripped = INPUT_NAME.sub("", expression)
    return bool(names) and all(name in typed for name in names) and not UNTRUSTED.search(stripped)


def _pr_reachable(job: dict, triggers: set[str]) -> bool:
    return "pull_request" in triggers and not NOT_PR.search(str(job.get("if", "")))


def lint_text(text: str, name: str) -> list[Finding]:
    try:
        document = load_workflow(text)
    except WorkflowParseError as exc:
        return [Finding("indeterminate", "parse", name, f"cannot read workflow: {exc}")]
    if not isinstance(document, dict) or not isinstance(document.get("jobs"), dict):
        return [Finding("indeterminate", "parse", name, "workflow has no jobs mapping")]
    findings: list[Finding] = []
    triggers = _triggers(document)
    typed = _typed_inputs(document)
    for trigger in sorted(triggers & {"pull_request_target", "workflow_run"}):
        findings.append(Finding(
            "violation", "privileged-trigger", name,
            f"`{trigger}` runs with secrets and a write token next to untrusted input (Catylist ADR-0004 rule 4)",
        ))
    if "permissions" not in document:
        findings.append(Finding(
            "violation", "missing-permissions", name, "no top-level `permissions`; the token defaults to the repository setting",
        ))
    elif document["permissions"] == "write-all":
        findings.append(Finding("violation", "missing-permissions", name, "`permissions: write-all` grants every scope"))
    for job_name, job in document["jobs"].items():
        if not isinstance(job, dict):
            continue
        where = f"{name}:{job_name}"
        if job.get("permissions") == "write-all":
            findings.append(Finding("violation", "missing-permissions", where, "`permissions: write-all` grants every scope"))
        uses = job.get("uses")
        if isinstance(uses, str) and not uses.startswith("./") and not PINNED.match(uses):
            findings.append(Finding(
                "violation", "unpinned-action", where, f"reusable workflow `{uses}` is not pinned to a commit SHA",
            ))
        if _pr_reachable(job, triggers) and SECRET_REF.search(json.dumps(job)):
            findings.append(Finding(
                "advisory", "pr-secrets", where, "job reachable from `pull_request` references a repository secret",
            ))
        steps = job.get("steps")
        for index, step in enumerate(steps if isinstance(steps, list) else [], start=1):
            if not isinstance(step, dict):
                continue
            label = f"{where} step {index}" + (f" ({step['name']})" if step.get("name") else "")
            action = step.get("uses")
            if isinstance(action, str):
                if not action.startswith(("./", "docker://")) and not PINNED.match(action):
                    findings.append(Finding(
                        "violation", "unpinned-action", label, f"`{action}` is not pinned to a 40-hex commit SHA",
                    ))
                if action.startswith("actions/checkout@"):
                    options = step.get("with") if isinstance(step.get("with"), dict) else {}
                    if options.get("persist-credentials") is not False:
                        findings.append(Finding(
                            "advisory", "persisted-credentials", label,
                            "checkout leaves the job token in .git/config; set `persist-credentials: false` unless the job pushes",
                        ))
            script = step.get("run")
            if isinstance(script, str):
                for match in UNTRUSTED.finditer(script):
                    if _only_typed_inputs(match.group(0), typed):
                        findings.append(Finding(
                            "advisory", "typed-input-expression", label,
                            f"`{match.group(0)}` is a validated typed input; `env:` is still preferred",
                        ))
                        continue
                    findings.append(Finding(
                        "violation", "expression-injection", label,
                        f"`{match.group(0)}` is expanded into the shell script; pass it through `env:` instead",
                    ))
                if PIPE_TO_SHELL.search(script):
                    findings.append(Finding(
                        "violation", "pipe-to-shell", label, "downloads and executes a remote script without a digest check",
                    ))
    return findings


def lint_repository(root: Path) -> tuple[str, int, list[Finding]]:
    directory = root / ".github" / "workflows"
    paths = sorted(p for p in directory.glob("*.y*ml") if p.is_file()) if directory.is_dir() else []
    findings: list[Finding] = []
    for path in paths:
        name = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            findings.append(Finding("indeterminate", "parse", name, f"cannot read workflow: {exc}"))
            continue
        findings += lint_text(text, name)
    if any(f.severity == "indeterminate" for f in findings):
        outcome = "indeterminate"
    elif any(f.severity == "violation" for f in findings):
        outcome = "violation"
    else:
        outcome = "pass"
    return outcome, len(paths), findings


def render(outcome: str, count: int, findings: list[Finding], repo_name: str, output_format: str) -> str:
    if output_format == "json":
        return json.dumps({
            "standard": STANDARD,
            "check": "workflow-lint",
            "repository": repo_name,
            "outcome": outcome,
            "workflows": count,
            "findings": [asdict(f) for f in findings],
        }, indent=2, sort_keys=True) + "\n"
    if output_format == "github":
        lines = [
            f"::warning title={STANDARD} {f.rule}::{f.where}: {f.detail}"
            for f in findings
            if f.severity != "advisory"
        ]
        return "\n".join(lines) + ("\n" if lines else "")
    lines = [f"### {STANDARD} workflow lint: {outcome}", "", f"Repository: `{repo_name}`", f"{count} workflow(s) checked.", ""]
    if findings:
        lines += ["| Severity | Rule | Where | Detail |", "|---|---|---|---|"]
        lines += [f"| {f.severity} | {f.rule} | `{f.where}` | {f.detail} |" for f in findings]
    else:
        lines.append("No findings.")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", type=Path, help="governed repository checkout")
    parser.add_argument("--repo-name", default="")
    parser.add_argument("--format", choices=("markdown", "json", "github"), default="markdown")
    parser.add_argument("--report-only", action="store_true", help="always exit 0 (Catylist ADR-0007 §2.5)")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    outcome, count, findings = lint_repository(root)
    sys.stdout.write(render(outcome, count, findings, args.repo_name or root.name, args.format))
    if args.report_only:
        return 0
    return {"pass": 0, "violation": 1}.get(outcome, 2)


if __name__ == "__main__":
    sys.exit(main())
