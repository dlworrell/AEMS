# Fitment Source Latency: AEMS #191

Status: accepted from live runs on December 25, 2026. The baseline comes first,
the live evidence last.
Baseline times are UTC on December 2, 2026 unless noted.

[AEMS issue #191](https://github.com/dlworrell/AEMS/issues/191) records
the November 24 baseline: 10 h 1 m 31 s for Code Noodling #284 and at
least 42 m 32 s before manual dispatch for AEMS #190. The December 2
sample below separates scheduled delivery, the change gate, and the work
inside the cycle.

| Cycle | Event | Run created | Job evidence |
|---|---|---|---|
| [#795](https://github.com/dlworrell/AEMS/actions/runs/46772933042/job/143090886482) | Scheduled | Dec 1, 23:46:37 | Change gate ran; cycle step skipped |
| [#796](https://github.com/dlworrell/AEMS/actions/runs/46781886908/job/143121906030) | Scheduled | 00:47:36 | Cycle step ran; no run is observed in the inventory between #795 and #796 |
| [#797](https://github.com/dlworrell/AEMS/actions/runs/46787666247/job/143141737510) | Scheduled | 01:29:50 | Cycle opened Code Noodling #306 without posting its source check |
| [#798](https://github.com/dlworrell/AEMS/actions/runs/46790948883/job/143152945216) | Scheduled | 01:54:36 | Cycle posted the source check on original head `2372fc4` |
| [#799](https://github.com/dlworrell/AEMS/actions/runs/46794305223/job/143164442491) | Manual | 02:20:39 | Cycle posted the source check on replacement head `3016a83` |
| [#800](https://github.com/dlworrell/AEMS/actions/runs/46795575675/job/143168733500) | Scheduled | 02:30:32 | Cycle step started at 02:31:20 |

The configured schedule is :15 and :45. The Actions run inventory gives
event type and actual creation time, not the intended cron slot. The hour gap
between #795 and #796 is an unobserved interval, not proof GitHub dropped a
dispatch. Similarly, #797 and #798 were created after the nominal minute;
the inventory alone cannot assign them to exact slots. All listed job steps
except the #795 skip and the then-running #800 finished successfully.
A successful workflow with the cycle step skipped is not evidence of a check.

[Code Noodling #306](https://github.com/dlworrell/code-noodling/pull/306)
opened at 01:31:33. Ring 0 posted the source check on the original head at
01:56:43 (**25 m 10 s** after opening). A merge at 02:01:20 advanced the
head. The [new exact-head check](https://github.com/dlworrell/code-noodling/runs/143165103139)
completed at 02:22:12 (**20 m 52 s** after the head changed, **50 m 39 s**
after opening). Owner merge followed at 02:25:32. This establishes a
pre-change baseline, not proof the permanent fix is deployed.

## Acceptance after the fix reaches main

1. Wait for a naturally eligible promotion in an adopted repository. Do not
   generate a dummy production promotion or approve/merge one as part of the test.
2. Record PR number, source and base refs, PR creation time and head SHA;
   record the workflow run, event type and the cycle step's result.
3. Record the `fitment/source` check URL, checked SHA, producing app
   (`catylist-ring-0`, 5474337), and completion time. Confirm it was posted
   by the **same run** that opened the PR. Compare PR-open-to-check latency
   to the baseline above. If the head moved mid-cycle, retain both SHAs and
   verify no success was posted for an unverified subject.
4. Confirm the pipeline board identifies the current SHA and the next action.
   Keep #191 open until live evidence is recorded; local tests are not live
   certification or owner approval.

## Live evidence after the fix

The fix, [`935affa`](https://github.com/dlworrell/AEMS/commit/935affa7d9c40857b173a3755d6cdd7fd7c5eadf),
is on main. On December 25, 2026 two scheduled cycles opened promotions and
posted `fitment/source` on them in the same run. No run was started by hand and
no promotion was made for this test. Both ran AEMS main at `e9b652f`.

| Cycle (event) | Pull request | Direction | Head | Opened (UTC) | Check posted (UTC) | Wait |
|---|---|---|---|---|---|---|
| [#1906](https://github.com/dlworrell/AEMS/actions/runs/51730568936/job/159918371370) (scheduled) | [AEMS #259](https://github.com/dlworrell/AEMS/pull/259) | dev-daily → fitment | `bac3318` | 05:17:24 | [05:17:24](https://github.com/dlworrell/AEMS/runs/159918730948) | under 1 s |
| [#1911](https://github.com/dlworrell/AEMS/actions/runs/51749779500/job/159979757934) (scheduled) | [AEMS #260](https://github.com/dlworrell/AEMS/pull/260) | fitment → main | `682dcbd` | 07:47:38 | [07:47:40](https://github.com/dlworrell/AEMS/runs/159980579107) | 2 s |
| [#1911](https://github.com/dlworrell/AEMS/actions/runs/51749779500/job/159979757934) (scheduled) | [Code Noodling #362](https://github.com/dlworrell/code-noodling/pull/362) | fitment → main | `5564a4c` | 07:49:21 | [07:49:23](https://github.com/dlworrell/code-noodling/runs/159981271801) | 2 s |

Each job log names the promotion it opened and the check it posted, with the
same head. Each check comes from `catylist-ring-0` (5474337) and concluded with
success. The waits compare with 10 h 1 m 31 s and at least 42 m 32 s in
November, and 25 m 10 s on December 2.

**Schedule.** Both runs were created about one minute after their :15 and :45
slots, and both ran the cycle step.

**Board.** The [pipeline board](https://github.com/dlworrell/AEMS/issues/155)
updated at 05:23 UTC on December 26 shows the waiting promotion's head SHA and
the next action, "ready to merge; owner action". The manual fallback is in
[Fitment cycle](../fitment-cycle.md#operating-it).

**Not observed live.** No head moved while a cycle was opening its promotion, so
that refusal is covered by tests only
(`test_changed_head_is_held_then_rechecked_on_the_current_pr_head`).
