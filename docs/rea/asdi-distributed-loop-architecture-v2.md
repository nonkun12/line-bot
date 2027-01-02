# ASDI Distributed Loop Architecture v2 — Unified Control Plane

Status: Draft RFC for architectural review. Design-only; no runtime activation, approval change, merge, deployment, or task resume is authorized by this document.

Date: 2027-01-02
Base revision: 578efeb550c99c9391bd2c4319bb3499347a96fc
Supersedes as the target architecture (does not delete): distributed-loop-recovery-ai-redesign-v1.md

## 0. Executive decision

Replace the current collection of partially overlapping loop, queue, recovery, scheduler, and state workflows with one versioned protocol and one canonical orchestrator.

The problem is no longer best addressed by adding another adapter or another special case. The repository contains multiple execution families (Distributed Loop, ORCA, Free Deterministic Loop, Goal Autopilot, Chain continuation), separate recovery entrypoints, separate scheduler generations, and several state representations. The main Distributed Autonomous Development Loop workflow is very large (approximately 209 KB at this revision), and the bounded auto-recovery workflow is approximately 80 KB. This makes it difficult to prove that all paths enforce the same lifecycle and authority rules.

The v2 architecture therefore changes the unit of design from "a workflow that runs tasks" to "a protocol transaction whose stages are independently evidenced and reconciled."

The canonical path is:

  Goal -> TaskSpec -> Admission -> Lease -> Worker -> Candidate -> Independent REA
       -> Durable Commit Receipt -> Readback -> Decision -> (Complete | Owner Review | Recovery)

All other workflows become thin triggers, CI/REA verifiers, notifications, or temporary compatibility adapters. They must not implement their own task-selection, approval, retry, or recovery semantics.

## 1. Problems confirmed in the current repository

The current main branch contains, among others:

- distributed-autonomous-loop.yml and continuous-distributed-loop.yml;
- distributed-loop-auto-recovery.yml and distributed-loop-retry-after-recovery.yml;
- multiple 30-minute scheduler generations, including a frozen v2 workflow and separate v3/scheduler paths;
- ORCA queue, lease, three-worker, recovery, replay, and REA finalization modules;
- Free Deterministic Loop and minimal autonomous loop entrypoints;
- Goal Autopilot, Recovery AI, Control Tower adapters, and separate REA handoff/finalization paths;
- a large mutable JSON state file and additional task catalogs/queue artifacts.

These components may each have valid local tests, but the repository-level risk is semantic duplication: different entrypoints can disagree about eligibility, queue emptiness, task completion, review state, recovery budget, or which evidence authorizes a transition.

Concrete recent failure modes already demonstrate the consequences:

1. Empty eligible catalog was reported as a blocked run after zero tasks executed. This was not a worker task failure.
2. Recovery workflow completion was confused with recovery success.
3. OWNER review evidence and execution/resume authority were coupled in one path.
4. A repair candidate SHA, test receipt, REA receipt, durable state update, and task re-admission are separate operations with multiple opportunities for identity drift.
5. Reporting failure can obscure an otherwise classifiable execution outcome.
6. Multiple scheduler and continuation workflows create competing dispatch ownership.

The v2 design treats these as protocol defects, not isolated workflow defects.

## 2. Non-negotiable invariants

1. GitHub is the source of truth. The design uses GitHub Actions, repository contents, workflow artifacts, and a dedicated durable state branch only. No paid service, paid model, external cloud runtime, or local Mac dependency.
2. Free-tier exhaustion is a clean stop. No billing fallback or alternate paid provider.
3. Preserve all existing history, branches, workflow runs, artifacts, databases, and state. Migration is additive; no bulk deletion or destructive rewrite.
4. No deployment authority is introduced. AUTO_DEPLOY remains false.
5. No patch application authority is introduced by an RFC or by a successful test. AUTO_APPLY_PATCH remains false unless separately and explicitly authorized by a future policy.
6. Execution, repair, resume, merge, and deploy are distinct capabilities. No workflow may infer one from another.
7. REA is independent of the worker and recovery planner. It verifies the exact candidate SHA and exact task scope.
8. HOLD is sticky. It can be cleared only by a separately authenticated, exact, permitted transition. Global HOLD and task HOLD remain independent.
9. Every transition is idempotent or rejects a replay. Every mutating transition is compare-and-swap (CAS) against the exact prior state revision.
10. No cross-task substitution. A failed task can only be recovered/resumed as the same task identity, never replaced with a "similar" catalog task.
11. No unbounded retry. Every execution, repair, and resume consumes a separately scoped one-shot capability and bounded budget.
12. Unknown, incomplete, stale, contradictory, or unreadable evidence results in HOLD, not inference.
13. A workflow conclusion is not a task outcome. A task outcome is not a REA outcome. A REA outcome is not a durable commit. These are separate typed records.
14. A candidate or proposed task is never executable merely because it exists in a catalog or queue.

## 3. New architecture: one protocol, one state authority

### 3.1 Canonical components

A. Protocol Core (pure Python, no GitHub API, no LLM, no filesystem side effects)
- Validates schemas and identity.
- Defines allowed states and transitions.
- Evaluates capabilities.
- Produces deterministic transition plans.
- Has complete transition-table and property-based tests.

B. GitHub State Store (the only mutable lifecycle authority)
- Stores an append-only event journal plus a derived snapshot.
- Every event includes schema_version, event_id, idempotency_key, task_id, task_spec_sha256, run_id, run_attempt, base_sha, actor, prior_state_sha, resulting_state_sha, timestamp, and evidence_manifest_sha256.
- Commit uses an expected parent SHA. A conflict is surfaced as STATE_CONFLICT; it is never silently rebased or retried with changed content.
- The snapshot is rebuildable from the journal. A verifier independently rebuilds it and compares the digest.
- No second queue, Recovery AI file, or Goal Autopilot file may independently decide task status. Existing files become read-only projections during migration.

C. Task Registry (immutable definitions, not a queue)
- Each TaskSpec has stable task_id, version, canonical spec digest, allowed paths, task kind, test command, resource budget, owner approval policy, and expiry.
- Registry status is descriptive only. A task is not executable until Admission validates a separate exact capability.
- "No eligible task" is an IDLE result, not a task failure and not a reason to invent a replacement.

D. Admission and Lease Service (deterministic)
- Admission checks exact TaskSpec digest, base SHA, execution capability, budget, global/task HOLD, expiry, and idempotency key.
- Successful admission writes a one-shot lease to the State Store and verifies readback before a worker starts.
- Lease includes task_id, task_spec_sha256, base_sha, run_id, run_attempt, worker_id, allowed_paths, expires_at, nonce_digest, and attempt number.
- A lease is consumed once. Expiry/recovery is an explicit event, not an implicit side effect of claiming another task.

E. Worker Adapter (replaceable, initially one worker)
- Worker receives only a lease and immutable TaskSpec.
- Worker cannot select tasks, mint capabilities, clear HOLD, modify the registry, or update lifecycle state.
- Worker outputs a candidate bundle: diff, changed-path list, candidate SHA, task result, test evidence, and content digests.
- Candidate must match the lease's exact paths and base SHA. No candidate means no REA dispatch.

F. Independent REA Verifier
- Runs from trusted main workflow code, separate from worker-produced code.
- Verifies exact candidate SHA, diff digest, path allowlist, task identity, tests, and policy.
- Emits a signed/attested receipt with PASS or HOLD, finding count, risk, verifier version, and exact identity.
- REA cannot authorize execution, resume, merge, or deploy.

G. Recovery Planner and Executor (two separate roles)
- Planner classifies immutable evidence and selects a pre-reviewed repair recipe or returns HOLD.
- Executor can perform only a deterministic recipe with a separate repair capability bound to the exact failure fingerprint, source run attempt, allowed paths, max_attempts=1, and expiry.
- No generic LLM-generated patching. Gemma 4 E2B may assist diagnosis or rank pre-existing recipes, but cannot create authority or alter the verifier's decision.
- A repair candidate goes through the same candidate validation and independent REA pipeline as a worker candidate.

H. Reconciler
- Consumes receipts, performs CAS state transition, then performs an independent fresh readback.
- Only after readback may it emit a terminal outcome.
- Reporting and notification are downstream projections; reporting failure cannot rewrite task success/failure.

I. Thin GitHub workflow facade
- One canonical workflow invokes the protocol stages.
- Other workflows are triggers or compatibility wrappers and pass a request ID; they do not implement lifecycle policy.
- Exactly one dispatch owner is enabled at a time. Legacy schedulers are frozen, not deleted, until migration is proven.

## 4. Canonical state machine

Task lifecycle:

  PROPOSED
    -> REVIEW_REQUIRED
    -> APPROVED
    -> ADMITTED
    -> RUNNING
    -> CANDIDATE_READY
    -> REA_PENDING
    -> REA_PASS
    -> COMMIT_PENDING
    -> COMMITTED_VERIFIED
    -> COMPLETED

Alternative terminal/holding outcomes:

  PROPOSED -> REJECTED
  REVIEW_REQUIRED -> REJECTED
  ADMITTED -> LEASE_EXPIRED
  RUNNING -> EXECUTION_FAILED
  CANDIDATE_READY -> CANDIDATE_REJECTED
  REA_PENDING -> REA_HOLD
  any state with invalid/missing/mismatched evidence -> HOLD
  no eligible task -> IDLE (run-level outcome; not a task transition)
  report failure -> REPORTING_DEGRADED (run metadata only)

Recovery is a separate incident lifecycle attached to the exact task attempt:

  INCIDENT_CAPTURED
    -> CLASSIFIED
    -> RECIPE_SELECTED
    -> REPAIR_AUTHORIZED
    -> REPAIR_EXECUTED
    -> REPAIR_CANDIDATE_READY
    -> REPAIR_REA_PENDING
    -> REPAIR_REA_PASS
    -> REPAIR_COMMITTED_VERIFIED
    -> RESUME_REVIEW_REQUIRED
    -> RESUME_AUTHORIZED
    -> ADMITTED (same task identity, new attempt)

Any failed recovery stage ends in RECOVERY_HOLD. There is no transition from RECOVERY_HOLD to ADMITTED without a new explicit resume capability.

OWNER review has its own state and never implies execution approval:
  NOT_REVIEWED -> OWNER_REVIEWED -> EVIDENCE_VERIFIED
It may coexist with task HOLD. It does not create a Goal Autopilot record or lease.

## 5. Capabilities and authority separation

Execution capability:
- exact task_id and TaskSpec digest;
- exact base SHA and allowed paths;
- one-shot nonce digest and expiry;
- maximum execution attempt;
- issuer and signature.

Repair capability:
- exact task_id, source run ID/attempt, failure fingerprint, source evidence digest;
- exact recipe ID and recipe version;
- allowed paths and max attempts (one);
- expiry and signature.

Resume capability:
- exact same task_id and TaskSpec digest;
- exact repaired candidate SHA;
- exact independent REA receipt digest;
- exact durable readback receipt digest;
- explicit owner authorization and one-shot nonce;
- bounded resume attempt.

Merge capability is separately evaluated by repository protection and required CI/REA checks. Deploy capability is out of scope and remains false.

Capabilities are verified by deterministic code. A model, workflow, catalog row, comment parser, or successful CI job cannot mint missing capabilities.

## 6. Evidence contract

Every stage emits a versioned immutable receipt. Minimum common identity:

- protocol_version;
- task_id and task_spec_sha256;
- run_id and run_attempt;
- base_sha and candidate_sha (where applicable);
- approval_id / capability_id (where applicable);
- state_revision_before and state_revision_after;
- evidence_manifest_sha256;
- producer identity and tool version;
- outcome enum and reason codes.

The evidence manifest lists every artifact by relative path, byte size, SHA-256, media type, and producer stage. Paths are normalized, unique, repository-relative, and allowlisted. Receipts must not contain secrets, raw tokens, or unbounded log output.

Required proof for a successful single-task LOOP:
1. exact approved task admitted and lease read back;
2. worker executed and completed the exact task;
3. candidate SHA and diff generated;
4. independent REA PASS for that exact candidate SHA;
5. State Store CAS commit succeeded;
6. fresh independent reader reconstructed state and matched the commit receipt;
7. task terminal state is COMPLETED or an explicitly defined verified pending-review state (never infer completion);
8. no authority beyond the approved capability was used.

A workflow marked success without all required receipts is not a successful LOOP.

## 7. Failure semantics and observability

Run-level outcomes:
- SUCCESS
- IDLE_NO_ELIGIBLE_TASK
- BLOCKED_POLICY
- BLOCKED_EVIDENCE
- FAILED_EXECUTION
- FAILED_REA
- FAILED_STATE_COMMIT
- FAILED_STATE_READBACK
- RECOVERY_HOLD
- REPORTING_DEGRADED

Task-level outcomes:
- NOT_STARTED
- RUNNING
- EXECUTION_FAILED
- CANDIDATE_READY
- REA_PASS
- REA_HOLD
- COMMITTED
- COMPLETED
- HELD

These types must never be collapsed into a single workflow conclusion. Metrics and summaries are derived from receipts:
- eligible tasks / total candidates;
- tasks started / tasks completed;
- candidate SHA count;
- REA pass / hold / not-run;
- recovery attempts and recipe IDs;
- state commit/readback status;
- elapsed time per stage;
- duplicate dispatch and lease expiry counts.

Every run produces a machine-readable final receipt even when reporting/notification fails, provided the evidence store remains writable. If evidence cannot be persisted, the run is explicitly unverified and cannot be counted as success.

## 8. Migration strategy (additive, reversible, no big-bang rewrite)

Phase 0 — Inventory and freeze
- Produce a complete map of every workflow, entrypoint, queue, state file, approval verifier, recovery adapter, REA handoff, scheduler, and mutating GitHub permission.
- Classify each as canonical candidate, read-only projection, compatibility wrapper, or legacy path.
- Freeze new feature work on legacy paths. Do not delete or disable safety checks.
- Confirm only one dispatch owner can be enabled.

Phase 1 — Protocol Core
- Implement pure schemas, state transitions, capability validation, evidence manifest validation, and deterministic outcome aggregation.
- Add exhaustive transition tests, malformed-input tests, replay/idempotency tests, and property tests.
- No workflow integration and no state migration yet.

Phase 2 — State Store v2
- Add append-only journal and rebuildable snapshot on the existing autonomous-loop-state branch.
- Implement CAS commits, idempotency keys, journal replay, conflict handling, independent rebuild/readback.
- Dual-read old state and new state in read-only shadow mode. Do not dual-write until reconciliation tests pass.
- Preserve old state files as historical projections.

Phase 3 — Single canonical workflow, one worker
- Add one v2 orchestrator behind manual dispatch only.
- Use one exact task, exact owner execution capability, one worker, no auto-continue, no scheduler, no three-worker.
- Keep AUTO_APPLY_PATCH=false and AUTO_DEPLOY=false.
- Verify the full single-task proof contract. No task may be substituted if the queue is empty.

Phase 4 — Recovery transaction
- Fault-inject each stage: admission, lease, worker start, candidate generation, REA, state commit, readback, and reporting.
- Validate one pre-approved deterministic recipe at a time.
- Require separate repair and resume capabilities.
- Demonstrate that every injected fault either recovers the same task with complete evidence or ends in a precise HOLD.

Phase 5 — Controlled recurring execution
- Only after Phase 3 and 4 pass, consider a 30-minute scheduler.
- One scheduler owner, one active run, no overlapping dispatch, explicit free-budget stop, kill switch and global HOLD checks.
- The scheduler may run one task only; IDLE is normal and does not generate substitute tasks.

Phase 6 — Three workers
- Only after repeated single-worker success and recovery proof.
- Workers share the same TaskSpec/lease/candidate protocol; each gets a unique lease and isolated worktree.
- REA verifies each candidate independently and a separate batch finalizer reconciles all receipts.
- No worker may inherit another worker's capability or state.

At every phase, failure returns to the previous verified phase. No migration step deletes old code or historical data.

## 9. Cutover and retirement policy

Do not immediately delete the existing ORCA, Goal Autopilot, Free Deterministic Loop, Chain continuation, or legacy scheduler code. During migration:
- canonical v2 is the only path allowed to mutate task lifecycle state once cutover is explicitly approved;
- legacy workflows are read-only or disabled by a reversible guard;
- adapters may translate legacy inputs into v2 requests but cannot maintain independent state;
- old state formats remain readable for audit;
- retirement requires zero active references, a migration report, and owner approval.

A workflow inventory must include triggers, concurrency group, permissions, state files, artifacts, dispatch targets, and write operations. Any path not inventoried remains frozen and non-authoritative.

## 10. Acceptance gates

Architecture acceptance:
- one authoritative state model and no competing lifecycle writers;
- one canonical orchestrator and one dispatch owner;
- all capabilities cryptographically/structurally bound to exact identities;
- typed outcomes and immutable evidence manifests;
- state journal replay equals snapshot;
- independent readback proves exact committed state;
- no paid service or deploy path.

Single-worker acceptance:
- at least one exact owner-approved task completes end-to-end;
- candidate SHA generated;
- independent REA PASS on same SHA;
- CAS state commit and independent readback match;
- no task substitution and no unauthorized capability use.

Recovery acceptance:
- injected failures at every stage produce either a verified same-task recovery or an actionable HOLD;
- no cross-task retry;
- repair attempt count and resume attempt count are bounded and evidenced.

Recurring/parallel acceptance:
- 30-minute schedule only after the above;
- three workers only after recurring single-worker and recovery evidence are stable;
- no overlapping runs or shared mutable worktree.

## 11. Immediate next deliverables

1. Workflow and state-authority inventory with a graph of every writer and dispatcher.
2. A conflict matrix showing which existing paths can select, admit, execute, repair, resume, complete, merge, or deploy.
3. Protocol Core v2 schema and transition table.
4. State Store v2 journal/CAS/readback design.
5. A migration matrix mapping current files/workflows to canonical core, adapter, projection, or frozen legacy.
6. A minimal Phase 1 implementation PR only after this RFC and inventory are reviewed.

## 12. Explicit non-authorizations

This RFC does not:
- change execution_approved on any catalog task;
- clear task or global HOLD;
- create or consume an execution, repair, or resume capability;
- run or re-run the current target task;
- enable a scheduler, auto-continuation, or three-worker execution;
- merge code, deploy, change billing, or call paid services;
- delete or rewrite historical workflows, branches, state, artifacts, or databases.

The existing target task review-coverage-gap-d899162953 remains execution-unapproved until a distinct valid owner execution capability exists. OWNER review of its prior repair evidence must not be interpreted as permission to execute it.
