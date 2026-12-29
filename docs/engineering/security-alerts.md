# Security alerts

GitHub shows code scanning, Dependabot and secret scanning alerts only in each repository's
Security tab, to people with access. No issue, board line or release check mentioned them, so
they could wait there without anyone deciding on them.

`.github/workflows/security-alerts.yml` runs `scripts/security_alerts.py` twice a day. For each
repository in `config/fitment.json` it keeps one issue, labelled `security-alerts` and assigned to
the owner, open for as long as an alert is open. The [pipeline board](pipeline-board.md) lists
those issues under **Needs you**. This follows Catylist ADR-0009, which asks for a recorded
decision on every finding.

## What it does not say

These repositories and their workflow logs are public. The issue, the log and the board never say
which kind of alert is open, how many there are, or what they are about. That is in the Security
tab. If an open alert is observed, the log reports incomplete coverage without naming
any alert kind, so the open kind cannot be inferred from that result. When no open alert
is observed, the log can name the kinds that have no results or can't be read. An unreadable
kind still fails the run; it is not evidence of a clear result.

## Results

| Result | Meaning |
|---|---|
| issue opened, reopened, closed or unchanged | Everything readable was checked |
| no results from | The feature is off, or it has never run. This is not a clean result |
| could not read | The App has no access. The run fails, and an open issue stays open |

## Limits

- It doesn't stop a release. Making alerts a required check is a separate decision for the owner
  (ADR-0009, point 8).
- It sees alerts on the default branch, so a fix counts when it reaches that branch.
- It doesn't turn scanning on. It also can't dismiss alerts, which only the owner does.
- It covers public repositories where the App is installed.

## Setup

The owner gives the `catylist-ring-0` App **read-only** access to **Code scanning alerts**,
**Dependabot alerts** and **Secret scanning alerts**, then accepts the change on the installation.
Until then the workflow fails when it creates its token. The other workflows ask for their own
permissions and are not affected.

Preview without writing: run the workflow by hand and leave `dry_run` on. To pause it, disable the
workflow in the Actions tab. To undo it, revert the change and close the issues.
