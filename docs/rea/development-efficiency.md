# ASDI development efficiency

This document defines the first development-efficiency contract for the distributed loop.
It is a planning and validation convention; it does **not** authorize task dispatch,
worker execution, patch application, retry, merge, or deployment.

## Operating roles

- **Explorer**: inspect the problem, identify dependencies and risks, and propose bounded tasks. Does not edit implementation files.
- **Builder**: implement one assigned task within its declared file scope.
- **Verifier**: independently inspect the diff and run the declared tests. Does not rely on the Builder's assertion of success.
- **Integrator**: resolve cross-task integration and verify the combined result.

These are logical responsibilities. They must not be represented as three independent workers until distinct GitHub Actions runs and their evidence are verified.

## Task contract

Every implementation task should be represented by an object validated against
`scripts/schemas/asdi-task-contract.schema.json`. Required fields define:

- a stable task ID and goal;
- one role and explicit file scope;
- prerequisite task IDs;
- objective acceptance criteria and test commands;
- a risk class; and
- a stable deduplication key.

A task is not ready when a dependency is incomplete, its scope overlaps an active task,
or its acceptance criteria cannot be tested. Unknown dependencies and dependency cycles
must fail closed.

## Parallelization and duplicate prevention

1. Build a dependency graph before assigning work.
2. Run tasks in parallel only when their file scopes do not conflict and all dependencies are satisfied.
3. Treat matching deduplication keys as the same logical work item unless an explicit superseding revision is recorded.
4. If two tasks require the same file, serialize them or split the work into non-overlapping edits followed by integration.
5. Never infer completion from task admission, queue status, or worker startup alone.

## Failure knowledge reuse

A reusable failure record should include:

- normalized failure signature and affected component;
- first observed commit and failing test;
- root-cause statement with supporting evidence;
- regression test that prevents recurrence;
- fixing commit and verification result; and
- links to the relevant CI run and review finding.

A match is a candidate hint, not proof that a new failure has the same cause. Reuse requires checking the current code and reproducing or otherwise validating the failure.

## Staged verification

- After a bounded edit: run syntax/static checks and the narrowest relevant tests.
- Before integration: run all tests for the affected subsystem and inspect the diff.
- Before a PR review request: run the repository CI suite and map each changed behavior to evidence.
- Before merge: require current-HEAD CI, independent review, and explicit authorization. A pass on an older commit is not evidence for a newer head.

## Development-efficiency telemetry

Record events with a stable task ID and commit/run identity. Recommended measurements:

| Metric | Definition |
| --- | --- |
| Lead time | task completion timestamp minus ready timestamp |
| Queue wait | task start timestamp minus ready timestamp |
| CI wait | CI completion timestamp minus CI start timestamp |
| Rework rate | tasks requiring a corrective implementation pass / completed tasks |
| Duplicate-work rate | tasks discarded or repeated due to duplicate scope / all tasks |
| Review iterations | substantive review cycles per integrated change |
| Regression recurrence | previously catalogued root causes observed again |
| Evidence coverage | changed behaviors with linked tests or verification evidence / all changed behaviors |

Do not publish target values as measured results. Establish a baseline first, then set targets from observed data.

## Current implementation boundary

The legacy single-runner ThreadPoolExecutor path is intentionally blocked from claiming
leases as three independent workers. Keep that block until separate child workflow runs,
real run identities, per-task manifests, and independently verifiable worker receipts
are implemented and tested. This document and schema do not remove that guard.
