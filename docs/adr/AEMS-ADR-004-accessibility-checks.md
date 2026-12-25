# AEMS-ADR-004: Accessibility Checks for HTML and PDF

Date: 2026-12-23
AI-assisted drafting: Claude; no independent review asserted (Catylist ADR-0007 §2.6).
Status: Accepted, by the owner's merge of the pull request that adds this record
Decision authority: Donovan Worrell
Owner: AEMS
Dependencies: Catylist ADR-0004 and ADR-0007; AES-ACC-001 (proposed, AES ADR-0005)

## Context

The owner asked for an accessibility test for HTML and PDF documents that
applies Section 508 in full and goes on to meet his own accessibility
principles. No repository has one that reads finished files.
`engineering-docs-toolkit` checks its own document model before output, which
cannot show what the exported file contains. A first run also showed that a
conversion can look clean only because its figures, tables and headings are
gone, so checking the output alone is not enough.

HTML can be read with the standard library. PDF structure and rendered pages
cannot, and AEMS is standard-library only.

## Decision

1. **Two scanners and a comparison.** `scripts/aes_acc_001_scan.py` reads HTML and PDF files.
   `scripts/aes_acc_001_render.py` opens HTML in Chrome for contrast, focus,
   keyboard traps, enlargement, reflow, spacing, target size and motion.
   `scripts/aes_acc_001_compare.py` compares a source with what was made from
   it, across HTML, EPUB, Word, Markdown, LaTeX and PDF, and reports anything
   lost without being declared.
2. **Three pinned dependencies,** pikepdf, pypdf and Playwright, in
   `requirements/acc001.txt`. Only the AES-ACC-001 workflows install them.
   Chrome is the copy on the runner. Without a dependency the result is
   `indeterminate`, never `pass`.
3. **Two levels and advice.** `floor` is what Section 508 requires. `catalyst`
   is the higher AES-ACC-001 bar. Either one is a violation. `comfort` is
   advice and never changes the outcome.
4. **No claim of accessibility.** Reports never call a file accessible or
   compliant, and always list what a person still has to check.
5. **Waivers expire** within a year and name an owner, a reason and a plan.
6. **Reporting first.** Governed repositories call the reusable workflow in
   report-only mode. Enforcement needs the owner's approval for each one.

## Alternatives considered

| Alternative | Reason not selected |
|---|---|
| axe-core | A strong HTML engine and a good later addition as a second opinion. It does not read PDFs and could not be fetched and tested where this was written |
| veraPDF | The reference PDF/UA checker, and worth adding for full machine coverage. It needs Java and could not be fetched and tested where this was written |
| A PDF parser written for AEMS | More code and more risk than a pinned, maintained library |
| Contrast by reading the stylesheet | Misses scripts, inheritance and transparency; only a rendered page shows the real colours |

## Consequences

- One pinned call gives any governed repository both checks.
- The PDF checks cover part of PDF/UA, not every machine-checkable condition.
- The browser check runs a repository's own scripts. It has no secrets or
  write token, and requests to any other host are blocked.
- A converter should count and declare its own losses. AEMS counts again,
  separately, so that no converter grades its own work.
- Counts do not prove order or meaning. A person still compares the two.
- Playwright, pikepdf and pypdf updates are dependency changes for review.
