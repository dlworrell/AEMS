# Project Zero assessment

`scripts/aems_project_zero.py` finds how far a repository has come through the
AES-002 lifecycle. It reads the repository and its AES-003 manifest, and writes a
report. It changes nothing in the repository except its own output folder.

AES owns the rules:
[AES-002](https://github.com/dlworrell/AES/blob/main/docs/standards/AES-002-project-zero-standard.md) for the lifecycle
and [AES-003](https://github.com/dlworrell/AES/blob/main/docs/standards/AES-003-manifest-fields.md)
for the manifest fields. This page says how AEMS applies them.

```sh
python3 scripts/aems_project_zero.py /path/to/repository \
  --output build/aems/project-zero
```

## States

`UNINITIALIZED`, `INVENTORY`, `METADATA`, `CLASSIFICATION`, `VALIDATION`,
`AUTOMATION`, `CERTIFICATION`, `ENGINEERING_READY`, in that order.

Each finding belongs to one state. The repository is in the first state that has
a finding, so an early gap holds it back even when later states are clean.

## Manifest version

AEMS reads manifests with major version 1, such as `1`, `1.0` or `1.0.0`.

| `manifest_version` | Result |
|---|---|
| Major version 1 | The manifest is read |
| Missing | A `METADATA` finding. `schema_version` is accepted in its place |
| Any other major version, or not a version number | Refused with `AES-003:manifest-version`. Nothing else in the manifest is read, and the repository stays `UNINITIALIZED` |

To clear a refusal, use a version 1 manifest, or an AEMS revision that supports
the declared version.

## Accepted deferrals

A deferral records that the owner knows about a gap and has a plan for it. A
complete one clears the findings with the same requirement, so that they no
longer hold the repository back:

```yaml
project_zero:
  accepted_deferrals:
    - id: DEF-001
      requirement: AES-003:repository-role
      rationale: The purpose is undecided.
      owner: example
      intended_resolution: Decide it by March.
```

- All five fields are needed, and each `id` is used once. An incomplete or
  repeated entry clears nothing and is itself a `CERTIFICATION` finding.
- `requirement` must be exactly the finding's requirement, as the JSON report
  gives it.

| State of the finding | Can be deferred |
|---|---|
| `INVENTORY`, `METADATA`, `CLASSIFICATION`, `AUTOMATION` | Yes |
| `UNINITIALIZED` | No. Without a readable manifest there is nowhere to record a deferral |
| `VALIDATION` | No. It is a mistake in the manifest, so correct it |
| `CERTIFICATION`, `ENGINEERING_READY` | No. They are the owner's decision |

## Declared state

`project_zero.state` may not be later than the evidence supports. If it is, the
report has a high finding, `AES-002:declared-state`, in the state that blocks.
Declare that state until its blockers are resolved. An earlier declared state is
allowed.

## Report

The JSON report lists the cleared findings under `deferred`. The list is empty
when nothing is deferred:

```json
"deferred": [
  {
    "deferral": "DEF-001",
    "finding": "AEMS-P0-METADATA-REPOSITORY-ROLE",
    "requirement": "AES-003:repository-role",
    "state": "METADATA"
  }
]
```

The Markdown report shows the same list under `## Accepted deferrals`, and leaves
the section out when it is empty. A deferred finding is not in `findings` or in
the next actions.
