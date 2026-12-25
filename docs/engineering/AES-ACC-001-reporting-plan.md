# AES-ACC-001 Reporting Plan

Status: Reporting implementation; the upstream standard is Proposed
Owner: AEMS
Decision: [AEMS-ADR-004](../adr/AEMS-ADR-004-accessibility-checks.md)
Upstream standard: `dlworrell/AES/standards/AES-ACC-001-accessible-html-and-pdf-documents.md`

## What is checked

**HTML files:** language, title, text alternatives, names of links, buttons and
form fields, frame titles, table headers, headings, main landmark, captions,
sound that starts by itself, moving text, keyboard access, focus order, blocked
zoom, timed refresh, and broken or repeated references.

**HTML in Chrome:** contrast, visible focus, keyboard traps, 200
percent zoom, doubled text size, reflow at 320 px, wider text spacing, target size, reduced motion, and
every file check again on the page as scripts leave it.

**PDF files:** tags, language, title, text alternatives for figures and
formulas, table headers, headings, tab order, links, form-field names, pages
that are only a picture, text outside the tags, fonts with no readable text,
bookmarks, and security settings that lock out assistive technology or copying.

**Conversions:** a source against each file made from it: figures and their
descriptions, tables and cells, headings, list items, equations, web links,
mathematical structure, language and words. Reads HTML, EPUB, Word (.docx),
Markdown, LaTeX and PDF.

## Levels

| Level | Meaning | Changes the outcome |
|---|---|---|
| `floor` | Fails WCAG 2.0 A or AA, which Section 508 requires, or stops assistive technology reading the file | Yes |
| `catalyst` | Meets the floor, fails the higher AES-ACC-001 bar | Yes |
| `comfort` | Makes reading harder | No |

## Outcomes

| Outcome | Exit | Meaning |
|---|---|---|
| `pass` | 0 | Every check ran and no open failure was found |
| `violation` | 1 | At least one open `floor` or `catalyst` failure |
| `indeterminate` | 2 | Nothing was found to check, a file could not be read, a dependency was missing, or the waiver file was wrong |

`pass` does not mean accessible. Every report lists what a person must check.

## Conversions

```sh
python3 scripts/aes_acc_001_compare.py /path/to/repository \
  --source source/manual.pdf --pages 1-100 output/manual.html output/manual.epub
```

- At least 95 percent of the source's words must come through when the language
  is the same. Lines repeated on many PDF pages, such as page headers, do not
  count.
- If the output is labelled as another language but more than 60 percent of its
  source's words are still there, the label is wrong. Otherwise it is taken as a
  translation and the words are not compared.
- An untagged PDF or scan cannot say what it holds. A person counts it in an
  inventory file: `{"schema": "aes.acc-001-inventory.v1", "counted_by": "Name",
  "language": "sv", "counts": {"figure": 3, "heading": 12}}`. Without counts
  for every kind the outcome is `indeterminate`.
- A converter declares what it could not carry in `OUTPUT.losses.json`:

```json
{
  "schema": "aes.acc-001-losses.v1",
  "losses": [
    {"kind": "figure", "count": 2, "where": "Pages 14 and 15", "reason": "Picture could not be extracted"}
  ]
}
```

The kinds are `figure`, `figure-description`, `table`, `table-cell`, `heading`,
`list-item`, `equation`, `math-structure` and `web-link`. Lost text and lost or wrong language
cannot be declared away.

## Standards named in each report

Every report has a "Standards checked" section. It names each standard and
edition, the WCAG criteria and PDF/UA clauses tested, how many of the WCAG
total that is, and what was not checked. A test keeps this list equal to what
the checks cite.

## Waivers

`docs/engineering/AES-ACC-001-waivers.json` in the governed repository:

```json
{
  "schema": "aes.acc-001-waivers.v1",
  "waivers": [
    {
      "path": "public/old-manual.pdf",
      "check": "table-headers",
      "owner": "Name",
      "reason": "Why it cannot be fixed now",
      "plan": "What will fix it",
      "granted": "2026-12-23",
      "expires": "2027-06-30"
    }
  ]
}
```

A waiver covers one check in one file, lasts at most 365 days, and stays in the
report. When it expires, the failure returns.

## First runs, 2026-12-23

Run by hand, not in CI:

- **Just-a-Geek-LLC `public/`** (5 pages, 1 PDF): no `floor` or `catalyst`
  failure. Comfort advice: 59 PDF links have no description, and some lines
  run past about 90 characters. The links are only advice because this PDF
  declares PDF/UA-2. In any other PDF a missing link description is a
  `catalyst` failure.
- **An older third-party PDF manual:** 402 of 425 figures have no text
  alternative and all 18 tables have no header cells. Both counts, and both
  link counts, were confirmed with a separate count of the PDF objects.

- **An OCR pilot of that manual's first 100 pages, as HTML:** all 121 figures,
  4 tables, 179 cells, 103 headings and 294 list items were lost, and Swedish
  text was labelled English. The file check alone had reported only a missing
  main heading. The pilot's own review had already noted the figures and layout.

## Known limits

- LaTeX is counted without running it. Files that pull in others, or whose own
  macros create figures, lists, tables or headings, are `indeterminate`.
- Markdown tables are read in the pipe style only.
- Equations are counted and checked for structure. Whether an equation is the
  *same* equation needs a person.
- EPUB and Word files are compared, but not yet scanned on their own.
- A conversion's counts can match while the order or meaning is wrong.

- The PDF checks cover part of PDF/UA. Use veraPDF as well before claiming it.
- Contrast is measured on the page as first shown, in its light colours. Hover,
  open menus, errors and dark mode need a person.
- Text over pictures, gradients and effects is listed for a person to judge.
- Whether a text alternative is *true* or *useful* always needs a person.

## Steps to enforcement

1. Report only, in each repository with published HTML or PDF.
2. Fix or waive every `floor` failure, then every `catalyst` failure.
3. After AES-ACC-001 is adopted, the owner approves `enforce` for that
   repository: first for new and changed files, then for all.
