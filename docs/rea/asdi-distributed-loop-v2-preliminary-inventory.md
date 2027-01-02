# ASDI Distributed Loop v2 — Preliminary Repository Inventory

Status: preliminary, path-based inventory; not yet a semantic writer/permission audit.
Revision inspected: main at 578efeb550c99c9391bd2c4319bb3499347a96fc.
Related design: asdi-distributed-loop-architecture-v2.md

## 1. Scope and method

This inventory was generated from the recursive Git tree of the inspected main revision. It identifies workflow paths whose names indicate loop, recovery, REA, ORCA, autonomous execution, task registration, or creator/critic responsibilities. A path match is not proof that a workflow is enabled or that it writes state. The next audit must inspect triggers, permissions, concurrency, checkout refs, artifacts, API writes, dispatches, and state paths.

The tree contains **44 matching workflow files** and **136 matching Python module paths** under core/ and scripts/ when selected by loop/recovery/REA/ORCA/autopilot/goal naming. The large count is evidence of a broad subsystem surface, not proof that every module is active.

## 2. Matching workflow inventory (44)

### Main loop, continuation, watchdog, scheduler
- .github/workflows/autonomous-development-watchdog.yml
- .github/workflows/continuous-distributed-loop.yml
- .github/workflows/distributed-autonomous-loop.yml
- .github/workflows/distributed-loop-30m-scheduler-v2.yml
- .github/workflows/distributed-loop-monitor.yml
- .github/workflows/distributed-loop-postrun.yml
- .github/workflows/distributed-loop-safe-continuation.yml
- .github/workflows/distributed-loop-stage1-observation.yml
- .github/workflows/distributed-loop-v3-30m-scheduler.yml
- .github/workflows/experimental-continuous-loop.yml
- .github/workflows/nightly-autonomous-worker.yml
- .github/workflows/loop30-minimal.yml

### Recovery and retry
- .github/workflows/distributed-loop-auto-recovery.yml
- .github/workflows/distributed-loop-retry-after-recovery.yml
- .github/workflows/post-repair-loop-rerun.yml
- .github/workflows/recovery-ai-r1-approved-hold-clear.yml
- .github/workflows/recovery-ai-resume-review.yml
- .github/workflows/rea-manual-recovery-approval.yml
- .github/workflows/rea-recovery-cycle.yml

### ORCA / worker / lease / budget
- .github/workflows/orca-isolated-three-worker-loop.yml
- .github/workflows/orca-isolated-worker.yml
- .github/workflows/orca-local-budget-attestation.yml
- .github/workflows/orca-local-ollama-budget-proof.yml
- .github/workflows/orca-multi-lease-signed-admission.yml
- .github/workflows/orca-one-worker-canary.yml
- .github/workflows/orca-phase1-read-only-observation.yml
- .github/workflows/orca-recovery-atomic-three-worker-retry.yml
- .github/workflows/orca-recovery-signed-retry-admission.yml
- .github/workflows/orca-signed-approval-admission.yml
- .github/workflows/orca-status-tests.yml
- .github/workflows/orca-three-worker-goal-runtime.yml
- .github/workflows/orca-worker-readiness-gate.yml

### REA and evidence handoff
- .github/workflows/rea-independent-verification.yml
- .github/workflows/rea-verification-handoff.yml

### Free/minimal/experimental loop variants
- .github/workflows/free-deterministic-loop.yml
- .github/workflows/gemma4-minimal-single-task-loop.yml
- .github/workflows/gemma4-single-task-loop-launcher.yml
- .github/workflows/isolated-test-loop.yml
- .github/workflows/loop-v3-bounded-safety-test.yml
- .github/workflows/mini-loop-experiment.yml

### Discovery, registration, creator/critic, shared safety
- .github/workflows/creator-critic-github.yml
- .github/workflows/register-approved-autonomous-task.yml
- .github/workflows/register-autonomous-task.yml
- .github/workflows/shared-emergency-stop-readonly-diagnostic.yml

## 3. Key Python subsystem families observed

The path scan identified 136 matching Python modules. Important families include:

- Protocol/state: core/distributed_loop_contract.py, core/distributed_loop_state_machine.py, core/loop_failure_codes.py.
- Main execution/continuation: scripts/run_minimal_autonomous_loop.py, scripts/run_local_autonomous_loop.py, scripts/distributed_loop_chain.py, scripts/should_continue_distributed_loop.py.
- Queue/admission: scripts/pending_queue.py (if present, confirm exact path), scripts/orca_queue_engine.py, scripts/orca_queue_runtime.py, scripts/orca_queue_admit.py, scripts/distributed_loop_execution_approval.py.
- Recovery: scripts/recovery_ai.py, scripts/recovery_ai_loop_adapter.py, scripts/run_distributed_loop_recovery.py, scripts/loop_repair_authorization.py, scripts/loop_repair_executor.py, scripts/orca_multi_lease_recovery.py.
- REA: core/rea_independent_verification.py, scripts/rea_artifact_runtime.py, scripts/rea_artifact_runtime_finalize.py, scripts/rea_handoff_evidence.py, scripts/rea_completion_reconciliation.py.
- Goal and Control Tower: scripts/goal_autopilot.py, scripts/goal_state_store.py, scripts/control_tower_loop_adapter.py.
- Three-worker: scripts/orca_three_worker_trial.py, scripts/orca_three_worker_rea_finalizer.py, scripts/orca_multi_lease_runtime.py.

This list is illustrative, not exhaustive. Exact path existence and call relationships must be verified before any migration mapping is approved.

## 4. State and registry surfaces requiring writer audit

Observed state/registry-related paths include:

- .autonomous-loop/free-deterministic-queue.json
- .github/autonomous-loop-task-catalog.json
- .github/autonomous-loop-tasks.json
- core/distributed_loop_state_machine.py
- core/pending_queue.py
- scripts/goal_state_store.py
- scripts/orca_github_queue_store.py
- scripts/orca_github_recovery_replay_store.py
- scripts/orca_multi_lease_store.py
- scripts/recovery_rag_state.py
- scripts/creator_critic_state.py
- scripts/rea_success_examples_state.py
- scripts/self_improvement_state.py
- docs/rea/recovery-retry-replay-state-cas.md
- docs/rea/signed-recovery-retry-admission.md
- docs/rea/signed-retry-ledger-lifecycle.md

The inventory does not assume these are all writable or all authoritative. For each path, the semantic audit must record:
1. every reader and writer;
2. branch/ref and GitHub API permission;
3. update semantics (append, replace, CAS, merge);
4. schema/version and migration behavior;
5. idempotency and replay protection;
6. whether a fresh independent reader verifies the resulting state.

## 5. Immediate audit matrix to complete

| Surface | Required evidence | Current inventory status |
|---|---|---|
| Workflow triggers | event types, branch filters, dispatch callers | Path list only |
| Concurrency | group, cancel policy, overlap prevention | Not yet audited |
| Permissions | Actions/contents/PR/issues writes and token scope | Not yet audited |
| State writers | exact files/branches/API endpoints changed | Candidate paths identified |
| Task selectors | catalogs, queues, refill, fallback behavior | Candidate paths identified |
| Capability issuers | signing keys, owner identity, nonce, expiry | Not yet audited |
| Worker execution | sandbox, task identity, allowed paths, output contract | Not yet audited |
| REA | trusted source revision, SHA binding, independent receipt | Candidate workflows identified |
| Recovery | failure taxonomy, recipes, retry budget, HOLD transitions | Candidate paths identified |
| Scheduler | enabled triggers and dispatch ownership | Multiple generations identified |
| Merge/deploy | all paths that can merge or deploy | Not yet audited |

## 6. Design implication

The next deliverable is not another worker or another recovery workflow. It is a semantic authority graph. Every workflow and Python adapter must be assigned exactly one role:
- canonical protocol implementation;
- read-only projection;
- thin trigger/adapter;
- independent verifier;
- frozen legacy path.

Any component that independently selects tasks, changes task state, grants authority, retries, or resumes outside the canonical protocol is a competing authority and must be migrated or fenced before cutover.

No workflow, branch, state file, artifact, or historical record is deleted by this inventory.
