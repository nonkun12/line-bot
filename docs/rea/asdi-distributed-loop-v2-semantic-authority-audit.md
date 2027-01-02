# ASDI Distributed Loop v2 — Semantic Authority Audit (Phase 0, preliminary)

Date: 2027-01-02
Inspected revision: main `578efeb550c99c9391bd2c4319bb3499347a96fc`
Related RFC: `asdi-distributed-loop-architecture-v2.md`
Status: preliminary semantic audit; not a cutover authorization.

## 1. Scope and confidence

The preliminary path inventory identifies 44 workflow files and 136 Python module paths related to loop, recovery, REA, ORCA, goals, and autonomous execution. All 44 matching workflow files were fetched from the inspected main revision and scanned for triggers, permissions, concurrency, dispatch calls, and state surfaces.

The following central workflows and stores received deeper content inspection:
- `.github/workflows/distributed-autonomous-loop.yml`
- `.github/workflows/continuous-distributed-loop.yml`
- `.github/workflows/distributed-loop-auto-recovery.yml`
- `.github/workflows/distributed-loop-retry-after-recovery.yml`
- `.github/workflows/rea-independent-verification.yml`
- `.github/workflows/distributed-loop-v3-30m-scheduler.yml`
- `.github/workflows/distributed-loop-30m-scheduler-v2.yml`
- `.github/workflows/distributed-loop-postrun.yml`
- `.github/workflows/distributed-loop-safe-continuation.yml`
- `.github/workflows/post-repair-loop-rerun.yml`
- `.github/workflows/rea-recovery-cycle.yml`
- `.github/workflows/recovery-ai-r1-approved-hold-clear.yml`
- `scripts/goal_state_store.py`
- `scripts/orca_github_queue_store.py`
- `scripts/orca_github_multi_lease_store.py`
- `scripts/recovery_ai.py`

This is not yet a line-by-line call-graph audit of all 136 Python modules. A workflow being enabled does not mean every job is eligible to run. A path/permission scan is not proof of runtime execution or of a security defect. The findings below distinguish observed facts from migration risks.

## 2. Workflow authority findings

| Component | Observed trigger / authority | Current classification |
|---|---|---|
| Distributed Autonomous Development Loop | Active; `issue_comment` and `workflow_dispatch`; root permissions include actions/contents/pull-requests/issues write; long-lived execution concurrency group | Primary execution candidate, but currently also contains discovery, admission, ORCA and Goal runtime integration |
| Loop v3 30-minute Scheduler | Active; cron at UTC minutes 17 and 47 plus manual dispatch; actions write; dispatches the main loop | Current recurring root dispatcher candidate |
| Loop v2 30-minute Scheduler | Explicitly frozen; only `workflow_call`; impossible `github.run_id == '0'` job guard | Historical compatibility; not a live root scheduler |
| Continuous Distributed Loop | Active workflow_run continuation; dispatch guarded by `CHAINED_LOOP_ENABLED == 'true'`; variable is checked at runtime | Dormant-by-default continuation candidate |
| Safe Continuation | Active workflow_run workflow; job guard `run_attempt < 0` | Effectively disabled by an impossible guard; preserve as frozen legacy |
| Post-Run Verification | Active workflow_run handler; actions and issues write; contains a fallback dispatch to bounded auto-recovery | Recovery handoff / reporting path; requires reconciliation with the canonical recovery owner |
| Post-Repair LOOP Rerun | Active on merged PR close or labeled event; actions write; can dispatch the main loop and recovery | Separate post-merge dispatch path |
| REA Recovery Cycle | Active on recovery PR close and trusted issue comment; actions write; can dispatch scheduler v3 | Separate approval-to-dispatch path; must be represented in the canonical dispatch graph |
| Bounded Auto-Recovery | Active on workflow_dispatch, issue_comment, and selected push; writes the autonomous-loop-state branch, repair branch and PR; contains an exact atomic three-worker retry handoff | Recovery implementation candidate, but currently mixes review and recovery orchestration |
| Independent REA | Read-only permissions for actions, contents and pull requests; checks exact candidate identity; workflow_run path uses trusted workflow code and does not execute PR code | Independent verifier candidate; preserve as a separate trust boundary |
| ORCA signed admission / multi-lease / worker workflows | Multiple independently dispatchable workflows; ORCA queue and multi-lease state are stored separately on `orca-state` | Parallel execution family; not yet subordinate to one canonical lifecycle authority |
| Registration workflows | Separate task-registration paths; write branches/PRs and interact with autonomous state | Task registry/admission boundary requiring consolidation |

### Key interpretation

There is one active recurring scheduler candidate (v3), not two: v2 is explicitly frozen. However, there are several additional paths that can initiate or continue execution/recovery after workflow completion, PR merge, or trusted comments. They are not all enabled for every event, but they create multiple policy owners that must be reconciled before enabling a new orchestrator.

The main Loop workflow does not declare a schedule trigger in its inspected `on` block; the v3 scheduler dispatches it. Its job condition contains a schedule branch, but that branch is not reachable through this workflow's own declared triggers.

The main Loop workflow is a large multi-responsibility workflow (3,724 lines at the inspected revision). It includes task discovery/refill, policy admission, Gemma 4 E2B inference setup, Goal runtime and ORCA adapters, task execution, REA handoff/finalization and evidence handling. It also exposes an opt-in three-worker dispatch input. `AUTO_APPLY_PATCH=false` and `AUTO_DEPLOY=false` are explicitly set in its environment; these remain non-negotiable constraints.

## 3. State authority findings

| State surface | Observed implementation | Consistency model | Migration classification |
|---|---|---|---|
| `autonomous-loop-state/.autonomous-loop-state.json` | Shared durable document read by main Loop; Recovery workflows update it through Git worktrees and branch pushes | Git branch commit/readback; writer paths are not yet unified under one event protocol | Canonical migration source candidate; preserve in place |
| `orca-state/state/queue.json` | `GitHubQueueStateStore`; reads branch ref and document; checks expected ref SHA and sequential revision before Contents API update | GitHub SHA/revision CAS | Legacy queue adapter / projection candidate |
| `orca-state/state/multi-lease-queue.json` | Separate `GitHubMultiLeaseStateStore`; independent schema and contents API commits | Separate GitHub ref/document identity and revision | Legacy lease adapter / projection candidate |
| Goal Autopilot SQLite | `GoalStateStore` uses SQLite transactions, `BEGIN IMMEDIATE`, revision checks and CAS | Transactional local database revision | Runtime-local state candidate; persistence and cross-run authority need audit |
| Recovery AI state | `RecoveryStore` JSON with atomic temp-file replacement and `os.replace`; includes failure fingerprints, bounded retries, HOLD and resume-review barriers | Atomic local file write; workflow separately copies selected state into durable Git branch | Runtime-local controller / projection candidate |
| Task catalogs | Git-managed catalog/task JSON files | Versioned by repository commits | Immutable TaskSpec registry candidate, not a runtime queue |
| RAG / REA example SQLite | Main workflow configures these under runner temporary paths | Run-local cache | Advisory cache only; never canonical lifecycle authority |

### State conflict / duplication risks

1. The main Loop reads the autonomous-loop-state branch and also consumes ORCA queue and multi-lease state through separate adapters.
2. Recovery has its own local JSON state and later copies selected records into the durable autonomous-loop-state document.
3. Goal Autopilot maintains a separate SQLite state model and has its own claim/result lifecycle.
4. ORCA single queue and multi-lease queue are distinct persisted state documents.
5. Task catalogs, runtime queues, recovery state, goal state, and evidence artifacts are separate representations with different schemas and commit semantics.

These stores may serve different purposes; this audit does not label every one a duplicate writer. The protocol migration must define one authoritative task lifecycle and explicitly classify the others as immutable definitions, leases, evidence, derived projections, or caches.

## 4. Recovery / review boundary

The Recovery AI implementation has bounded categories and retry limits, including a maximum of one repair attempt per failure fingerprint. It preserves HOLD and post-repair review barriers in its state model.

The inspected recovery workflow has separate owner-review and bounded-recovery jobs. Its review path writes the durable recovery state and checks Goal Autopilot readback. The separate PR #2787 is intended to correct the review-only / execution-authority boundary, but at this audit point it is still open and unmerged; its observed Pytest, independent REA, and AI Code Review checks failed. Therefore no correction from #2787 is treated as deployed.

The current target task `review-coverage-gap-d899162953` remains execution-unapproved. No audit finding grants it execution, repair, resume, merge, or deploy authority.

## 5. Independent verification boundary

The inspected REA workflow has read-only repository permissions and checks candidate SHA identity. For `workflow_run`, it validates the upstream event/repository/commit metadata and does not execute untrusted PR code in that privileged event. This is a useful trust boundary to retain.

The migration must ensure every REA receipt binds the exact TaskSpec digest, base SHA, candidate SHA, run ID/attempt, evidence manifest digest and verifier version. REA must remain unable to mint execution, repair, resume, merge or deploy capabilities.

## 6. Preliminary authority graph

```text
30m Scheduler v3 -----> Main Distributed Loop <----- issue_comment / manual dispatch
                              |     |     |
                              |     |     +----> Goal Autopilot / SQLite
                              |     +----------> ORCA queue + multi-lease
                              +----------------> Candidate / tests / REA handoff
                                                   |
                         +-------------------------+------------------+
                         |                         |                  |
                    Post-Run                  Post-Repair         REA Recovery
                    fallback                  LOOP rerun           Cycle
                         |                         |                  |
                         +--------------------> Recovery / Scheduler / Loop

Independent REA verifier: separate read-only verification path
Durable autonomous-loop-state: shared document touched by recovery/review paths
```

This graph is intentionally high-level. The remaining Phase 0 task is to map exact callers and state mutations for each Python adapter and each dispatch step.

## 7. Required migration decisions

1. Designate exactly one canonical dispatcher/orchestrator for new v2 execution. Do not enable it until its CI, REA and owner authorization are complete.
2. Keep v3 scheduler disabled for v2 execution until Phase 3 single-worker acceptance is proven; preserve its existing configuration and history.
3. Convert all other dispatchers into explicit request adapters or frozen legacy paths. Do not delete them during migration.
4. Define one TaskSpec registry and one lifecycle authority. Keep worker leases, approval capabilities, recovery incidents, and evidence as separate typed aggregates, not competing task status stores.
5. Treat Goal SQLite, ORCA queue files and Recovery JSON as legacy adapters/projections until their readers/writers are inventoried and reconciled. Do not dual-write yet.
6. Implement a pure protocol core and transition tests before connecting any workflow or mutating durable state.
7. Preserve the independent REA trust boundary and bind every verdict to the exact candidate SHA and evidence manifest.
8. Keep execution, repair, resume, merge and deploy as distinct capabilities. Keep AUTO_APPLY_PATCH and AUTO_DEPLOY false.
9. Preserve all historical branches, files, workflow runs, artifacts and databases. Migration must be additive and reversible.

## 8. Phase 0 completion checklist

- [x] Fetch and scan all 44 workflow paths identified by the preliminary path inventory.
- [x] Identify primary Loop, recurring scheduler, continuation, post-run, recovery, REA and ORCA workflow families.
- [x] Inspect representative state stores and their transaction/CAS behavior.
- [ ] Inspect every workflow's full trigger, job-level permission, concurrency, and dispatch conditions.
- [ ] Complete call graph for all 136 matching Python module paths.
- [ ] Identify every writer to autonomous-loop-state, ORCA queue and multi-lease state.
- [ ] Identify every path that can create or consume execution, repair, resume, merge or deploy capability.
- [ ] Verify current repository variables and branch protection/rulesets using read-only evidence.
- [ ] Obtain independent architecture review and approve the canonical dispatch ownership map.

No workflow was disabled, no state was changed, no task was executed, and no merge or deployment was performed during this audit.
