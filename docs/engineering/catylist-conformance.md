# Catylist conformance check

`scripts/catylist_conformance.py` compares one repository with its entry in the
[Catylist inventory](https://github.com/dlworrell/Catylist/blob/main/inventory/repositories.json).
It is the per-repository half of [Catylist #23](https://github.com/dlworrell/Catylist/issues/23).
The other half is the scheduled [drift audit](catylist-default-branch-rulesets.md#drift-audit).
Both are read-only.

Catylist ADR-0022 defines the desired state that is checked. AEMS doesn't decide
what a repository should look like. Where an AEMS list differs from the
inventory, the inventory is used and the difference is a note in the report.

## What is checked

| Check | Conforms when |
|---|---|
| `manifest` | `aes-manifest.yaml` names this repository, has the inventory's `class` and `ownership`, points to Catylist, and gives an `inventory_revision` that is not above the inventory's. A lower revision is only a note |
| `standards` | Each standard that applies is listed as applicable, and none that doesn't apply is |
| `scopes` | The scopes match the inventory's by `id` and path, and every tracked file belongs to exactly one scope or the remainder (ADR-0004) |
| `rulesets` | The live rulesets, branch rules, merge settings and required checks match the baseline and the entry. Needs `--rulesets` |
| `signatures` | GitHub verifies every commit in the pull request. Needs a report from `scripts/pr_signatures.py` |

## Outcomes

| Outcome | Exit | Meaning |
|---|---|---|
| conforming | 0 | Everything was checked and matches |
| nonconforming | 1 | At least one definite difference |
| error | 2 | The check failed: unreadable inventory, unknown or unprotected repository, bad arguments |
| unverified | 3 | No difference found, but some evidence is missing |

Unverified is not a pass. It covers a value that Catylist left undecided, an
inventory without desired state, a private repository's rulesets, and any setting
the token can't read. Merge settings are one example: GitHub shows them only to
tokens with more access than a workflow has.

## Run it

```sh
python3 scripts/catylist_conformance.py ../P0 \
  --repository dlworrell/P0 \
  --inventory ../Catylist/inventory/repositories.json \
  --rulesets
```

`--json-output` and `--markdown-output` write the report
(`aems.catylist-conformance.v1`).

## Use it in a repository

Call `.github/workflows/catylist-conformance-distributed.yml` from a small
workflow. Pin it to a full AEMS commit and pass the same commit as `aems_ref`.
The file's header has an example. AEMS calls it on itself in
`catylist-conformance-report.yml`.

- **Mode:** `report-only` by default, which never fails on a difference.
  `enforce` fails on nonconforming. Moving a repository to `enforce` is the
  owner's decision (Catylist ADR-0007 section 2.5). An error fails in both.
- **Inventory:** read from Catylist `main`. The report records the commit.
- **Permissions:** `contents: read` and `pull-requests: read`, and no secrets.
- **Private repositories:** the report stays in that repository's own run. Its
  rulesets aren't read.
