# AEMS-ADR-003: SecLists Reference Corpus and Shared AES-SEC-003 Detectors

Date: 2026-12-03
AI-assisted drafting: Claude; no independent review asserted (Catylist ADR-0007 §2.6).
Status: Accepted (AES-SEC-003 adopted through Catylist ADR-0018, 2026-12-03)
Decision authority: Donovan Worrell
Owner: AEMS
Numbering: AEMS-ADR-001 is reserved for the unpublished `aems` CLI decision
(Catylist ADR-0007) and AEMS-ADR-002 is in use, so this record takes 003.
Dependencies: Catylist ADR-0004, ADR-0007 and ADR-0009; AES-SEC-003; the
code-noodling pilot (`docs/adr/ADR-0001-seclists-security-assessment-corpus.md`,
pull request #322).

## Context

code-noodling piloted SecLists-based checks in report-only mode. The pilot
included a commit scan for secrets, weak credentials and sensitive files; a
workflow security lint; and hostile-input fuzzing of its own trust boundaries.
The first run found six real defects, all of which were fixed. The
repository-wide parts of that pilot are not specific to code-noodling. Catylist
ADR-0007 places shared automation in AEMS so that each governed repository pins
one implementation instead of copying scripts.

AEMS is standard-library only, so the pilot's PyYAML dependency cannot move
with it.

## Decision

1. **Reference corpus.** AEMS pins a subset of SecLists (MIT License) in
   `config/aes-sec-003-seclists.json`: one full commit plus the path and
   SHA-256 of each list. `scripts/aes_sec_003_corpus.py` downloads only those
   files, from `raw.githubusercontent.com` at that commit, and refuses any
   digest mismatch, branch reference or foreign host. Nothing is vendored.
   Changing the commit or a list is a dependency change made in a reviewed pull
   request that refreshes every digest.
   *Amendment (2026-12-03):* pin refreshes arrive as automated pull requests.
   A weekly job rewrites the commit and digests and publishes a signed commit;
   ring-0 opens the pull request into `dev-daily` and the owner merges it
   (Catylist ADR-0012, ADR-0013 and ADR-0016). It never adds a list on its own;
   new lists in the listed directories are suggestions for review. A daily
   unpinned canary runs the checks against SecLists' latest commit,
   report-only. It is never evidence, because an unpinned commit is not
   reproducible; only the pinned run is. See
   `docs/engineering/AES-SEC-003-reporting-plan.md`.
2. **Shared detectors.** The commit scan and the workflow lint become AEMS
   scripts that take a governed repository's checkout as an argument. The
   workflow lint reads workflows with a small parser for the subset of YAML
   that GitHub workflows use. Any construct outside that subset is
   `indeterminate`.
3. **Distribution.** Governed repositories call
   `.github/workflows/aes-sec-003-distributed.yml` pinned to an AEMS commit, or
   use `.github/actions/aes-sec-003` directly. Callers use `pull_request` and
   push triggers only, with `contents: read` and no secrets.
4. **Reporting first.** The default mode is `report-only`. Promotion follows
   the ratchet in `docs/engineering/AES-SEC-003-reporting-plan.md`. AES has
   adopted AES-SEC-003 (Catylist ADR-0018), so promotion needs the owner's
   approval for each repository.
5. **Boundary.** Hostile-input tests remain in each repository's scope `ci/`
   (Catylist ADR-0004). AEMS supplies the corpus, not the tests.

## Alternatives considered

| Alternative | Reason not selected |
|---|---|
| Keep the checks only in code-noodling | Every other repository would copy the scripts and drift; this contradicts Catylist ADR-0007 |
| Install PyYAML for the workflow lint | Breaks AEMS's standard-library-only rule; `requirements/ring0.txt` is reserved for the ring-0 enforcer |
| Vendor the SecLists subset | About 1 MB of third-party text needing licence annotation and review on every update |
| Adopt gitleaks or trufflehog | Worth evaluating later as a pinned tool; neither covers workflow security or the hostile-input corpus |

## Consequences

- Each governed repository can adopt AES-SEC-003 reporting with one pinned
  workflow call.
- AEMS gains a network dependency on `raw.githubusercontent.com` during checks.
  When it is unreachable, the outcome is `indeterminate`.
- The first run already reports one workflow-pinning violation each in AES and
  Catylist; their owners need to fix or waive those.
- Recovery: delete the `aes-sec-003` workflows, action, scripts, configs and
  tests. Nothing else in AEMS depends on them.
