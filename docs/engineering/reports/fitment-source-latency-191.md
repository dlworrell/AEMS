# Fitment Source Latency: AEMS #191

Status: pre-change baseline; post-deployment acceptance pending.
All times UTC on December 2, 2026 unless noted.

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
