# Distributed LOOP 30-minute scheduler

The planned root scheduler cadence is twice per hour at UTC minutes 17 and 47.
**The schedule is currently paused** while the end-to-end failure inventory and
repairs are completed. When re-enabled, each successful admission will dispatch
one bounded **single-worker bootstrap** run of
`distributed-autonomous-loop.yml` with `max_tasks=1` and
`enable_three_worker_trial=false`.

This is deliberate: the repository has not yet demonstrated the required
single-worker LOOP success. Three-worker automation must remain disabled until
one exact LOOP proves, in the same run, an approved task completed, a patch was
generated, and independent REA returned PASS. A scheduler dispatch or a
successful Actions job alone is not that proof.

## Safety behavior

- Dispatches the trusted `main` workflow only; the scheduler branch is not used
  as the execution source.
- Stops when `CONTROL_TOWER_KILL_SWITCH=true` or `.autonomous-loop.stop` exists.
- Stops when another distributed loop is queued or running, when the circuit
  breaker is open, when Global HOLD cannot be verified, or when the free-only
  billing guard cannot be satisfied.
- Dispatches exactly one worker task per cycle. It does not inspect, claim,
  replace, expire, or rewrite the three-worker signed queue.
- Does not clear HOLD, create unsigned approval, apply patches, merge, or
  deploy. Patch/deploy controls remain disabled by default.
- The scheduler concurrency group and 25-minute child-dispatch cooldown prevent
  overlapping or duplicate cycles.

## Minute budget

Before dispatch, the scheduler sums started GitHub Actions job durations visible
in this repository for the current UTC calendar month. The default ceiling is
1,800 repository-visible minutes, providing a margin below the requested
2,000-minute stop. It counts each started job with per-job whole-minute rounding
and includes in-progress jobs up to the current time. Invalid or unavailable
usage evidence blocks dispatch.

**Scope limitation:** this is a repository-local estimate, not GitHub's
account-wide billing meter. It cannot see usage in other repositories or
organizations. Configure a lower ceiling if those workflows also consume the
same account allowance. Do not interpret the estimate as an exact billing
balance.

## Activation and verification

The planned GitHub UTC cron is `17,47 * * * *`, but the schedule declaration
has been removed while the system is under preflight repair. Do not restore it
until one exact single-worker run proves task completion, patch generation,
same-run/same-SHA independent REA PASS, and durable receipt read-back. A cron
declaration alone never proves a successful cycle. Only after that evidence is
reviewed should a separate change enable the signed three-worker batch path.
The scheduler itself never merges or deploys.
