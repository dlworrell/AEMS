# AEMS

Adaptive Engineering Management System (AEMS)

> Engineering is evidence, not opinion.

AEMS is the engineering-management and enforcement layer in the Catalyst
authority chain:

```text
Catylist -> AES -> AEMS -> governed repositories
```

Catylist defines program governance and repository relationships. AES defines
engineering obligations and required evidence. AEMS turns those upstream rules
into inventories, scans, reports, evidence artifacts, and ratcheted gates. It
does not originate normative engineering requirements or replace
project-owned architecture.

## What exists today

AEMS currently provides:

- a deterministic AES-002 Project Zero lifecycle engine backed by an AES-003
  repository manifest;
- Git-index-first repository and documentation inventories;
- typed, cycle-checked issue dependency graphs and explicit, idempotent
  GitHub issue application;
- a lightweight artifact/traceability contract with semantic validation;
- local and aggregate AES-DEV-001 evidence scanners;
- local and aggregate AES-SEC-001 adoption and banned-API scanners, native
  control profiles, opt-in build presets, and explicit fuzz smoke support;
- AES-BLD-001 CMake/CTest/Clang/LLVM 18 and independent GCC/GNU
  build-parity validation,
  reference C library/application fixtures, reusable CI, and evidence schema;
- AES-SEC-002 applicability and detector reporting with positive and negative
  synthetic fixtures;
- AES-SEC-003 reporting: a pinned, digest-verified SecLists reference
  corpus, a commit and tracked-tree scan for secrets, weak credentials and
  sensitive files, and a GitHub Actions workflow security lint, distributed as
  a reusable workflow;
- AES-ACC-001 reporting: Section 508 and higher-bar accessibility checks for
  HTML and PDF files, distributed as a reusable workflow;
- role- and ownership-aware repository inventories for both standards;
- GitHub Actions workflows for local and ecosystem reporting;
- JSON and Markdown reports;
- durable compliance-evidence envelope packaging;
- a manually dispatched, dry-run-first applier for the Catylist ADR-0006
  default-branch and release-tag rulesets, with drift reports;
- a manually dispatched, dry-run-first merged-branch cleanup for the Catalyst
  repositories, with JSON and Markdown reports; and
- development/security profiles, enforcement plans, waiver tracking, and
  retained ecosystem baselines.

`dlworrell/MayaUSD2017Bridge` is enrolled as project-owned for AES-SEC-001
native controls. Its AES-SEC-002 applicability remains
`not-yet-classified` until a covered persisted boundary exists and can be
assessed from repository evidence.

See [scoped AES-SEC-001 scans](docs/engineering/AES-SEC-001-scope-scans.md) for
manifest coverage, scope-local evidence, and history-preserving ledger migration.

## Quick start

Scan one checkout for development evidence:

```sh
python3 scripts/aes_dev_001_scan.py /path/to/repository \
  --repo-name owner/repository \
  --format markdown
```

Scan one checkout for secure C/C++ adoption:

```sh
python3 scripts/aes_sec_001_scan.py /path/to/repository \
  --repo-name owner/repository \
  --strict \
  --include-dangerous-primitives \
  --format markdown
```

Assess a repository through Project Zero:

```sh
python3 scripts/aems_project_zero.py /path/to/repository \
  --output build/aems/project-zero
```

[Project Zero assessment](docs/engineering/project-zero.md) explains the states,
the supported manifest version, accepted deferrals and the report.

Generate a deterministic inventory:

```sh
python3 scripts/aems_repository_inventory.py /path/to/repository \
  --format json \
  --output build/aems/repository-inventory.json
```

Validate and render a structured issue graph:

```sh
python3 scripts/aems_issue_graph.py issue-graph.json \
  --format markdown \
  --output build/aems/issue-graph.md
```

Discover native controls or run explicitly configured checks:

```sh
python3 scripts/aes_sec_001_native.py /path/to/repository \
  --profile c17-library \
  --format markdown

python3 scripts/aes_sec_001_native.py /path/to/repository \
  --run-controls \
  --smoke \
  --target-config .aems/aes-sec-001-native.json
```

Validate an AES-BLD-001 repository profile and declared build parity:

```sh
python3 scripts/aes_bld_001.py structure /path/to/repository \
  --profile .aems/aes-bld-001.json \
  --require-tools \
  --strict \
  --format markdown
```

Compare two empty-prefix staged installations:

```sh
python3 scripts/aes_bld_001.py parity \
  /tmp/cmake-stage/usr \
  /tmp/autotools-stage/usr \
  --profile /path/to/repository/.aems/aes-bld-001.json \
  --strict \
  --format markdown
```

Downstream repositories adopt the independent eight-path build matrix by
copying `templates/workflows/aes-bld-001-governance.yml` and adapting
`templates/native/aes-bld-001.example.json`. The workflow deliberately starts
the CMake, GNU, analysis, sanitizer, install-parity, and distribution jobs
independently so one failure does not silently skip the other evidence paths.

Adopt the distributed fast governance control by copying
`templates/native/.clang-tidy` to the repository root and
`templates/workflows/aes-sec-001-governance.yml` to `.github/workflows/`.
The caller uses AEMS's centrally maintained reusable workflow and emits
review-required primitives with their repository-owned dispositions. New,
unresolved, source-drifted, or stale review findings block by default, while
the adopted banned-API gate remains immediate.

Build the non-blocking AES-SEC-002 applicability report:

```sh
python3 scripts/aes_sec_002_aggregate.py \
  --format markdown \
  --output build/aems/aes-sec-002.md
```

Run the AES-SEC-003 checks against one checkout (report-only):

```sh
python3 scripts/aes_sec_003_corpus.py fetch
python3 scripts/aes_sec_003_commit_scan.py /path/to/repository --tree --format markdown
python3 scripts/aes_sec_003_workflow_lint.py /path/to/repository --format markdown
```

Check the accessibility of a repository's HTML and PDF files. The second command
opens the pages in Chrome (`pip install -r requirements/acc001.txt` first):

```sh
python3 scripts/aes_acc_001_scan.py /path/to/repository public
python3 scripts/aes_acc_001_render.py /path/to/repository --site public
```

Check that a conversion lost nothing silently:

```sh
python3 scripts/aes_acc_001_compare.py /path/to/repository --source manual.pdf out.html out.epub
```

Preview a SecLists pin refresh without changing anything (add `--write` to
rewrite the manifest):

```sh
python3 scripts/aes_sec_003_corpus_refresh.py refresh --scan-root .
```

Run the project-owned repository inventories:

```sh
python3 scripts/aes_dev_001_aggregate.py --format markdown
python3 scripts/aes_sec_001_aggregate.py --strict --format markdown
```

Aggregate scans check out listed repositories and therefore require suitable
GitHub access. External references and third-party mirrors are inventoried but
are not scanned by default.

## Repository map

- `aems/`: dependency-free Project Zero, inventory, issue-graph, and
  constrained structured-data modules;
- `aes-manifest.yaml`: AEMS AES-003 identity, classification, lifecycle, and
  automation declaration;
- `schemas/` and `examples/traceability/`: artifact graph contract and
  validated example;
- `config/aes-dev-001-repositories.json`: development-discipline inventory and
  documentation-authority declarations;
- `config/aes-sec-001-repositories.json`: secure-C/C++ adoption inventory and
  native profile assignments;
- `config/aes-sec-002-repositories.json`: reporting-mode applicability and
  rationale;
- `config/aes-sec-003-repositories.json` and `config/aes-sec-003-seclists.json`:
  AES-SEC-003 adoption inventory and the pinned SecLists reference corpus;
- `config/aes-bld-001-repositories.json`: active-native, planned-native,
  reference, and third-party build-parity rollout inventory;
- `scripts/aems_project_zero.py`: AES-002 lifecycle assessment and evidence;
- `scripts/aems_repository_inventory.py`: deterministic repository inventory;
- `scripts/aems_issue_graph.py`: typed dependency reporting and optional
  explicit GitHub issue application;
- `scripts/catylist_conformance.py`: compares one repository with its Catylist
  inventory entry ([guide](docs/engineering/catylist-conformance.md));
- `scripts/aes_dev_001_scan.py`: single-checkout development evidence scanner;
- `scripts/aes_dev_001_aggregate.py`: ecosystem development report runner;
- `scripts/aes_sec_001_scan.py`: single-checkout native-code security scanner;
- `scripts/aes_sec_001_aggregate.py`: ecosystem security report runner;
- `scripts/aes_sec_001_native.py`: native control discovery and explicit
  control/fuzz execution;
- `scripts/aes_bld_001.py`: AES-BLD-001 structure, evidence, waiver, install,
  package-content, and public-symbol parity validation;
- `.clang-tidy`, `.github/actions/aes-sec-001/`, and
  `.github/workflows/aes-sec-001-distributed.yml`: the distributed
  Clang-Tidy and fast banned-API governance control;
- `scripts/aes_sec_002_scan.py` and `scripts/aes_sec_002_aggregate.py`:
  non-blocking applicability and detector reports;
- `scripts/aes_sec_003_corpus.py`, `scripts/aes_sec_003_commit_scan.py`,
  `scripts/aes_sec_003_workflow_lint.py`, `.github/actions/aes-sec-003/` and
  `.github/workflows/aes-sec-003-distributed.yml`: AES-SEC-003 corpus,
  commit scan, workflow lint and distributed reporting;
- `scripts/aes_sec_003_corpus_refresh.py` and
  `.github/workflows/aes-sec-003-corpus-refresh.yml`: the weekly SecLists pin
  refresh, published as a signed commit through
  `.github/scripts/publish_signed_pr.py` for ring-0 to open as a pull request
  into `dev-daily`, and the daily report-only canary (unpinned, not evidence);
- `templates/`: opt-in native build and workflow presets;
- `scripts/package_compliance_evidence.py`: stable JSON evidence-envelope
  packager;
- `scripts/catylist_rulesets.py` and
  `.github/workflows/apply-catylist-rulesets.yml`: Catylist ADR-0006 ruleset
  drift reporting and application;
- `scripts/cleanup_merged_branches.py` and
  `.github/workflows/cleanup-merged-branches.yml`: one-time and occasional
  merged-branch cleanup;
- `.github/workflows/`: pull-request, push, and manually dispatched scans;
- `docs/engineering/reports/`: retained baselines and adoption evidence.

## Enforcement model and limits

The current enforcement plans are initial ratchets:

1. detect;
2. report;
3. baseline existing gaps;
4. require evidence for new work; and
5. block stable, high-signal violations deliberately.

Scanner and graph output is evidence about repository state and relationships;
it is not proof of architectural correctness, engineering closure, product
readiness, or runtime security. AEMS implements a deliberately small typed
graph, not a general project-management database. AEMS has not adopted
Catylist's CAT-CON-001 closure schema, and it must not report schema
conformance as proof of closure.

## Authoritative documents

- [AEMS project charter](docs/AEMS-001-project-charter.md) — adopted
- [Standards execution model](docs/architecture/standards-execution-model.md) —
  adopted
- [Artifact and traceability model](docs/architecture/artifact-and-traceability-model.md)
  — adopted implementation contract
- [AES-DEV-001 enforcement plan](docs/engineering/AES-DEV-001-enforcement-plan.md)
  — clean reporting ratchet
- [AES-SEC-001 enforcement plan](docs/engineering/AES-SEC-001-enforcement-plan.md)
  — implemented blocking review-disposition ratchet
- [AES-SEC-002 reporting plan](docs/engineering/AES-SEC-002-reporting-plan.md)
  — reporting only
- [AES-SEC-003 reporting plan](docs/engineering/AES-SEC-003-reporting-plan.md)
  — reporting only ([AEMS-ADR-003](docs/adr/AEMS-ADR-003-seclists-reference-corpus.md), Accepted)
- [AES-ACC-001 reporting plan](docs/engineering/AES-ACC-001-reporting-plan.md)
  — reporting only ([AEMS-ADR-004](docs/adr/AEMS-ADR-004-accessibility-checks.md))
- [AES CodeQL implementation](docs/engineering/AES-CodeQL.md)
  — proposed source-pinned query packs, synthetic tests, and reporting-only evidence
- [AES-BLD-001 enforcement plan](docs/engineering/AES-BLD-001-enforcement-plan.md)
  — initial reference gate
- [Catylist default-branch rulesets](docs/engineering/catylist-default-branch-rulesets.md)
  — manual, approval-gated, dry run by default
- [Merged-branch cleanup](docs/engineering/merged-branch-cleanup.md)
  — manual, approval-gated, dry run by default
- [Compliance evidence schema](docs/engineering/compliance-evidence-schema.md)
- [Development profile](docs/engineering/AES-DEV-001-development-principles.md)
- [Secure C/C++ profile](docs/engineering/SECURE-C-CXX.md)
- [Waiver log](docs/engineering/AES-SEC-001-waivers.md)

## License

See [LICENSE](LICENSE).


## Architecture decision proposals

See the [ADR proposal index](docs/adr/README.md) for the proposed AEMS-ADR-002 CodeQL evidence addendum and its source lineage. These review records do not change current reporting or gate behavior.
