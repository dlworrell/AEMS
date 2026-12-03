# AES-SEC-003 Reporting Plan

Status: Adopted reporting implementation; the upstream standard is Adopted (Catylist ADR-0018)
Owner: AEMS
Decision: [AEMS-ADR-003](../adr/AEMS-ADR-003-seclists-reference-corpus.md)
Upstream standard: `dlworrell/AES/standards/AES-SEC-003-repository-secret-hygiene-workflow-security-and-hostile-input-verification.md`
Pilot: `dlworrell/code-noodling` ADR-0001 and pull request #322

## Purpose

This plan defines the first AEMS implementation of AES-SEC-003. It
provides shared detectors for the repository-wide parts of the standard (commit
and tree secret hygiene, and GitHub Actions workflow security). It also
publishes the pinned hostile-input corpus that governed repositories use for
their own trust-boundary tests. Nothing here blocks a merge.

AEMS owns detector mechanics, the corpus pin and report formats. AES owns the
obligations. Catylist owns the authority relationship. Hostile-input tests stay
in each governed repository's own scope `ci/` (Catylist ADR-0004), because only
that repository knows its trust boundaries.

## Components

| Component | Path | Role |
|---|---|---|
| Corpus pin | `config/aes-sec-003-seclists.json` | One SecLists commit, and the path, SHA-256 and purpose (`commit-scan` or `hostile-input`) of each list |
| Corpus tool | `scripts/aes_sec_003_corpus.py` | `fetch`, `verify`, `path` and `pin`. Refuses any digest mismatch, branch reference or foreign host |
| Commit scan | `scripts/aes_sec_003_commit_scan.py` | Scans the lines, paths and commit messages that `base..head` adds (`--base`), or every tracked file (`--tree`) |
| Workflow lint | `scripts/aes_sec_003_workflow_lint.py` | Checks `.github/workflows/*.yml` against the workflow rules |
| Composite action | `.github/actions/aes-sec-003` | Fetches the corpus, runs both checks, and writes JSON and Markdown evidence plus the job summary |
| Reusable workflow | `.github/workflows/aes-sec-003-distributed.yml` | What a governed repository calls, pinned to an AEMS commit |
| Self-report | `.github/workflows/aes-sec-003-report.yml` | Runs the synthetic detector tests and AEMS's own checks |
| Inventory | `config/aes-sec-003-repositories.json` | The adoption state of each Catylist-inventoried repository, with first-run results |

All scanners use only the Python standard library. GitHub workflows are read by
a small parser for the YAML subset they use. Anchors, aliases, tags and any
other unsupported construct make the result `indeterminate`; they never pass
silently.

## Outcomes

Each check reports exactly one outcome (Catylist ADR-0007 §2.3):

| Outcome | Exit | Meaning |
|---|---|---|
| `pass` | 0 | The check ran completely and found no open violation |
| `violation` | 1 | At least one open finding, an expired waiver, or a corpus digest mismatch |
| `indeterminate` | 2 | The check could not run completely, for example because the corpus could not be fetched, the diff base is unknown, a workflow could not be parsed, or the waiver file is malformed |

A missing corpus is `indeterminate`, never `pass`. `--report-only` and the
action's `mode: report-only` record the outcome and exit 0.

## Rules

Commit scan, violation rules: `token`, `secret-assignment`, `weak-credential`,
`sensitive-file`, `expired-waiver`. Matched values are never printed; reports
show a four-character prefix and the length (Catylist Code Law 5).

Workflow lint, violation rules: `privileged-trigger`, `unpinned-action`,
`expression-injection`, `missing-permissions`, `pipe-to-shell`. Advisory rules
are `persisted-credentials`, `pr-secrets` and `typed-input-expression`. The
last one covers a `boolean`, `choice` or `number` input expanded inside `run:`;
GitHub validates such a value, so it is reported but does not change the
outcome.

## Waivers

A governed repository records accepted commit-scan findings in
`docs/engineering/AES-SEC-003-waivers.json`:

```json
{"waivers": [{"rule": "sensitive-file", "path": "tests/fixtures/*", "detail": "",
              "owner": "dlworrell", "reason": "synthetic test key", "expires": "2027-03-31"}]}
```

`rule`, `path`, `owner`, `reason` and an ISO `expires` date are required. An
incomplete or expired waiver is itself a violation (Catylist Code Law 2). A
waiver never covers another repository or scope.

## Adopting in a governed repository

```yaml
name: AES-SEC-003 (reporting)
on:
  pull_request:
  push:
    branches: [main, dev-daily, fitment]
permissions:
  contents: read
jobs:
  aes-sec-003:
    uses: dlworrell/AEMS/.github/workflows/aes-sec-003-distributed.yml@<40-hex AEMS commit>
    with:
      aems_ref: <the same 40-hex AEMS commit>
```

Never call it from `pull_request_target` or `workflow_run`. The repository then
inventories its hostile-input boundaries and adds scope-local tests that read
the corpus through `AES_SEC_003_CORPUS`. code-noodling's
`seclists_fuzz_*.py` suites are the reference pattern.

## First run (2026-12-03, SecLists `c4a05c45d5d2`)

| Repository | Commit scan (tree) | Workflow lint |
|---|---|---|
| code-noodling | pass | pass; 8 `persisted-credentials` advisories |
| AEMS | pass | pass; 17 `typed-input-expression`, 17 `persisted-credentials` and 2 `pr-secrets` advisories |
| AES | pass | violation: `aes-sec-001-governance.yml` calls `aes-sec-001-distributed.yml@main` instead of a commit SHA |
| Catylist | pass | violation: the same `@main` reusable-workflow reference; 5 `persisted-credentials` advisories |

The parser read all 44 workflow and action files in these four repositories.
Its results matched PyYAML on 43 of them; the remaining file differs only in
the whitespace of a folded scalar that no rule reads. On code-noodling, the
findings are identical to the pilot's PyYAML-based lint.

## Ratchet

Blocking requires, in order:

1. AES adopts AES-SEC-003 (done: Catylist ADR-0018);
2. a retained reporting baseline for the repository;
3. first-run findings fixed or waived;
4. the owner approves the repository's transition (Catylist ADR-0009 decision 8);
5. the check name is added to the repository ruleset; and
6. the caller sets `mode: enforce`.

## Known limits

- These checks are regression signals, not a trust boundary: a pull request can
  edit its own workflow and waiver file (Catylist ADR-0007 §2.3).
- The commit scan reads only what a change adds. Removing a secret from the tree
  does not remove it from history; history rewriting follows AES-SEC-002.
- The workflow lint reads `.github/workflows/` only, not composite actions
  inside the repository.
- The corpus depends on `raw.githubusercontent.com`. When it is unreachable the
  result is `indeterminate`.
