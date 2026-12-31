# Distributed LOOP 30-minute scheduler

The root scheduler checks twice per hour at UTC minutes 17 and 47. Each
successful admission dispatches one bounded run of
`distributed-autonomous-loop.yml` with exactly three task IDs
(`max_tasks=3`); it never falls back to one worker.

## Safety behavior

- Dispatches the trusted `main` workflow only; the scheduler branch is not used
  as the execution source.
- Stops when `CONTROL_TOWER_KILL_SWITCH=true` or `.autonomous-loop.stop` exists.
- Stops when another distributed loop is queued or running, when the circuit
  breaker is open, when Global HOLD cannot be verified, or when the free-only
  billing guard cannot be satisfied.
- Requires exactly one unique, unexpired, Ed25519-verified three-task batch
  whose task approvals are bound to the exact current `main` SHA.
- Dispatches with `max_tasks=3` and the selected task IDs only after that
  signature and current-SHA gate passes. Missing, stale, invalid, or ambiguous
  approvals block the cycle; there is no single-worker fallback.
- The protected `orca-admission` environment workflow can sign and atomically
  admit the three allowlisted trial tasks for its exact triggering `main` SHA.
  Its configured environment reviewers and signing-key controls remain in
  force. The scheduler does not mint or rewrite approvals.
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

The configured GitHub UTC cron is `17,47 * * * *`. GitHub may delay scheduled
events under load. A cron declaration proves configuration, not that a
scheduled cycle actually ran. Verify a `schedule`-event Actions run and its
three-worker evidence before claiming runtime execution. A workflow file on a
pull-request branch is not active until merged to the default branch. The
scheduler itself never merges or deploys.
