# Pipeline board

Catylist ADR-0013 moves every change through four places:

1. a topic pull request into `dev-daily`;
2. a promotion pull request from `dev-daily` into `fitment`;
3. a release-candidate pull request from `fitment` into the default branch;
4. a release.

The pipeline board shows where each change is in that sequence, in one place.

## Where to look

The board is the open AEMS issue titled **Pipeline board**, labelled `pipeline-board`. Pin it once from the issue page (**Pin issue**) so it stays at the top of AEMS's issue list, including in the GitHub mobile app.

## What it shows

- **Needs you.** Promotion and release-candidate pull requests, with their current head SHA,
  exact-SHA Ring 0 check state, fitment review evidence where available, and the
  next action. A check with the same name from another app is not counted.
  GitHub's merge state determines whether to route the owner to hosted checks,
  review requirements, or merging after Ring 0 passes. An
  [advisory review that could not run](omnibus-merge.md#advisory-reviews) does not
  count against a pull request. Also listed:
  - repositories whose `fitment` branch is ahead of the default branch but which have no release candidate open yet;
  - repositories with [security alerts waiting for a decision](security-alerts.md);
  - pull requests that target the default branch directly, skipping the flow. Examples are Dependabot security updates and bot-opened pull requests. Route these through `dev-daily`, or close them.
- **Stages.** One row per repository in `config/fitment.json`, with:
  - open topic pull requests;
  - commits waiting to move `dev-daily → fitment`;
  - commits waiting to move `fitment → main`;
  - the latest release.
- **In flight.** Each recent topic pull request that has not reached the default branch yet, with the pull request that carried it. For example: `#137 → in promotion #138 → awaiting RC`.
- **Landed.** Recent changes that reached the default branch, collapsed under each repository. Each shows its full chain, for example `#59 → in promotion #60 → in RC #63 → released v0.1.2`.

"Recent" means topic pull requests merged into `dev-daily` in the last 14 days, up to 10 per repository.

## How it works

`.github/workflows/pipeline-board.yml` runs `scripts/pipeline_board.py` at :20 and :50, five minutes after each fitment cycle. It can also be started manually.

- **Reading.** The workflow reads every repository with a catylist-ring-0 App token that has read-only `checks`, `contents`, and `pull-requests` permissions.
- **Writing.** It edits only the AEMS board issue, using the workflow's own `issues: write` token.
- **No noise.** When nothing but the timestamp would change, the issue is not edited.

The board collects current state for all configured repositories before the
optional recent-history pass. Current reads have a six-minute budget from the
start of collection. History uses the remainder of an eight-minute total read
budget, leaving time for publication. Collection requests use a ten-second
socket timeout. The workflow log identifies the repository and phase being read and
distinguishes publication errors from reads. It does not retry a failed write.

A change counts as having reached a branch when its merge commit is an ancestor of that branch. Its carrier is the first merged promotion or release-candidate pull request whose merge commit contains it. The carrier is detail only: a change with no matching carrier (a squash-merged promotion, a direct push, or a carrier older than the 50 most recently updated closed pull requests) still shows at the stage its ancestry proves, marked "carrier unknown".

To run it locally (read-only):

```sh
RING0_APP_TOKEN=… python3 scripts/pipeline_board.py --dry-run
```

## Limits

- The board reports state; it never merges, approves, retries, or changes settings.
- If a repository's current state cannot be read, or it lacks `dev-daily` or
  `fitment`, the board warns instead of calling it up to date. If current
  collection runs out of time, or no repository's current state can be verified,
  a normal publishing run leaves the existing issue unchanged and fails visibly.
- If recent ancestry cannot be checked, the board marks that repository's
  history incomplete and retains separately verified current gate and branch
  information. It does not report unverified changes as absent or as earlier stages.
- The release column shows the latest GitHub release. A change counts as released only when the latest release's tag contains it.
