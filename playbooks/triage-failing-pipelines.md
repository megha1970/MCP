---
name: triage-failing-pipelines
description: Use when someone asks what is broken, failing, late or slow in their data pipelines.
---
1. Call `pipeline_health` with no filter. It is sorted worst first.
2. If nothing is `failing` or `degraded`, say so and stop. Mention any `unknown`
   pipelines separately: unknown means no run data, not healthy.
3. For each failing or degraded pipeline (at most 3), call `pipeline_runs` with a limit of 5.
   - Several failures in a row: a persistent problem. Suggest checking the upstream source.
   - One failure after a run of successes: likely transient. Suggest watching the next run.
   - Late but no failures: the scheduler or the upstream trigger is stuck, not the job.
4. Answer with a short table: pipeline, verdict, what the runs show, suggested next step.
5. State the org the answer is for (from `_rbac.org_id`).
