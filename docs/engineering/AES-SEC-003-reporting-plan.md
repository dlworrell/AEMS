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
| Pin refresh and canary | `scripts/aes_sec_003_corpus_refresh.py` | `refresh` proposes a new pin; `canary` previews the latest SecLists commit (unpinned, not evidence); `canary-issue` keeps the canary issue current |
| Refresh workflow | `.github/workflows/aes-sec-003-corpus-refresh.yml` | Daily canary job and weekly refresh job (see below) |
| Signed publisher | `.github/scripts/publish_signed_pr.py` | Publishes the refresh as one GitHub-signed commit on `automation/aes-sec-003-corpus-refresh`; copied unchanged from `dlworrell/atarix` at `486a6ed67167` |

All scanners use only the Python standard library. GitHub workflows are read by
a small parser for the YAML subset they use. Anchors, aliases, tags and any
other unsupported construct make the result `indeterminate`; they never pass
silently.

## Outcomes

Each check reports exactly one outcome (Catylist ADR-0007 §2.3):

| Outcome | Exit | Meaning |
|---|---|---|
| `pass` | 0 | The check ran completely and found no open violation |
| `violation` | 1 | At least one open finding or an expired waiver; for `aes_sec_003_corpus.py verify` only, a cached list whose digest does not match the pin |
| `indeterminate` | 2 | The check could not run completely, for example because the corpus could not be fetched or a downloaded or read list does not match its pinned digest, the diff base is unknown, a workflow could not be parsed, or the waiver file is malformed |

A missing corpus is `indeterminate`, never `pass`. `--report-only` and the
action's `mode: report-only` record the outcome and exit 0.

A corpus digest mismatch is reported where it is found:

- `aes_sec_003_corpus.py verify` checks an existing cache and returns
  `violation` (1) for a list whose digest differs from the pin, and
  `indeterminate` (2) for a list that is not fetched.
- `aes_sec_003_corpus.py fetch`, the command the composite action runs,
  refuses a download whose digest differs and returns `indeterminate` (2): the
  corpus is unusable, which is not a finding about the governed repository.
- A check that reads a list (`corpus.read_list`) refuses one that does not
  match its pin, so the commit scan cannot run and reports `indeterminate`.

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

## Keeping the pin current

A pin change is a dependency change (AEMS-ADR-003), so it always arrives as a
reviewed pull request. Two mechanisms run in
`.github/workflows/aes-sec-003-corpus-refresh.yml`. Neither one fetches
unpinned SecLists data for an evidence run.

### Pin refresh (weekly, or on dispatch with `refresh`)

`scripts/aes_sec_003_corpus_refresh.py refresh --write`:

1. resolves SecLists' latest default-branch commit with `git ls-remote` and
   fetches the old and new trees only (`--depth=1 --filter=blob:none`; no
   GitHub API, no blobs);
2. downloads every listed file at the new commit from
   `raw.githubusercontent.com`, checks the bytes against the Git blob id in the
   new tree, and computes the SHA-256;
3. reports each list as `unchanged`, `changed` (lines added and removed,
   compared as a multiset because wordlists are sets) or `deleted or moved
   upstream`, with the new path when the same blob or file name exists
   elsewhere;
4. lists **new candidate lists**: files added or modified since the pin in the
   same directories as the listed files. They are suggestions only; choosing a
   list is a review decision and the script never adds one;
5. runs the corpus-dependent checks against both corpora: the corpus digest
   check, the tracked-tree commit scan of the AEMS checkout, a readability check
   of every `hostile-input` list, and `tests.test_aes_sec_003` (run with
   `AES_SEC_003_CORPUS` and `AES_SEC_003_MANIFEST` pointing at each corpus). It
   records pass, violation or indeterminate for each, plus findings only one
   corpus produces; and
6. rewrites only `source.commit`, `source.committed` and each `sha256` in the
   manifest, leaving every other byte as it was. The result is parsed back and
   compared with the expected data before it is written.

| Status | Exit | What the workflow does |
|---|---|---|
| `unchanged` | 0 | Nothing: SecLists' default branch is at the pin |
| `no-relevant-change` | 0 | Nothing: only unlisted files changed and every listed digest is the same |
| `changed` | 0 | Re-verifies the rewritten manifest (`fetch`, unit tests), then publishes |
| `blocked` | 1 | Publishes the report only (the manifest is not rewritten) and fails the job: a listed file was deleted or moved upstream |
| `indeterminate` | 2 | Fails the job; nothing is published |

Publishing uses the signed publisher with `--pr-opener ring-0`: the workflow's
`GITHUB_TOKEN` (`contents: write` only) creates one GitHub-signed commit on
`automation/aes-sec-003-corpus-refresh`, based on `dev-daily`. ring-0 opens the
pull request into `dev-daily` (Catylist ADR-0012 and ADR-0013) because the
branch is listed under `automation_publishing` in `config/ring0.json`; its
`body_path` makes ring-0 append the generated report
(`docs/engineering/reports/aes-sec-003-corpus-refresh.md`) to the pull request
body and keep it current when a later run republishes the branch. The report
holds the old and new commit, the per-file summary, the candidate lists, the
check comparison, the canary run that tested the same commit, and the governing
decisions. ring-0 never merges it; the owner merges it directly or through an
omnibus (Catylist ADR-0016 and ADR-0017's automation class).

### Unpinned canary (daily, report-only): not evidence

`scripts/aes_sec_003_corpus_refresh.py canary` runs the same assessment and
checks against SecLists' latest commit and never writes the manifest. It always
exits 0, never runs on pull requests, and is never a required check. Its job
summary and uploaded artifact (`aes-sec-003-unpinned-canary-not-evidence-*`)
record the latest commit, each file's digest and status against the pin, and
the findings the latest corpus adds or clears. Downloads are still checked
against the Git tree and their SHA-256 is recorded, so the report names exactly
which bytes were tested.

**The canary is not evidence.** AES-SEC-003 evidence must be reproducible, and
an unpinned default-branch commit can move or be rewritten. Only the pinned run
is evidence; the canary is an early warning that lets reviewers see a bump's
effect before the pin moves.

When the latest corpus adds a violation the pinned corpus does not, the canary
opens one issue labelled `aes-sec-003-canary` (or updates it), with the
redacted findings; matched values are never printed. It comments and closes the
issue when the findings clear. An issue, not a pull request annotation, was
chosen because it needs only `issues: write` in the canary job, exists whether
or not a refresh pull request is open, and matches how AEMS automation already
reports findings (ring-0 and the fitment cycle file issues). The weekly refresh
reuses the commit the canary resolved in the same run and cites that run.

### Reusing the refresh downstream

The script reads AEMS's JSON manifest and the TOML layout of code-noodling's
`scripts/ci/seclists.toml` (same keys), and rewrites either without
reformatting. A repository with its own pin can run it from an AEMS checkout
pinned to a commit:

```sh
python3 aems/scripts/aes_sec_003_corpus_refresh.py refresh --write \
  --manifest scripts/ci/seclists.toml --scan-root . \
  --test-command "<the repository's hostile-input test command>" \
  --report build/seclists-refresh.md --json build/seclists-refresh.json
```

It then publishes the manifest and report with its own signed publisher and an
`automation_publishing` entry in `config/ring0.json`. Follow-up work, not done
here: a reusable `workflow_call` version of the refresh job, and canary test
runs for repositories whose tests read their own manifest (`AES_SEC_003_MANIFEST`
applies only to tests that use `scripts/aes_sec_003_corpus.py`; after `--write`
the candidate pin is on disk, so refresh test runs are already correct).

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
  result is `indeterminate`. The refresh and canary also need `git` access to
  `github.com`.
- The scheduled refresh and canary start only once the workflow reaches the
  default branch, and the ring-0 `body_path` support takes effect when the
  sweep's executor is released to `main`.
