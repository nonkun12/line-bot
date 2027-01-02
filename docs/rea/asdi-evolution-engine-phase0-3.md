# ASDI Evolution Engine — Phase 0–3 Implementation Plan

Date: 2027-01-02  
Status: implementation proposal; runtime remains disconnected.

## Objective
ASDI improves AI capability: discover a measurable limitation, propose a falsifiable hypothesis, plan one bounded experiment, build an isolated candidate, independently evaluate it, and preserve evidence for the next cycle.

## Phase 0 — repository and authority audit
Inspected main revision: `578efeb550c99c9391bd2c4319bb3499347a96fc`. The preliminary inventory identified 44 related workflow paths and 136 related Python paths. The semantic audit inspected primary loop, recurring scheduler, continuation, post-run, recovery, REA, ORCA, Goal state and Recovery state surfaces. The complete 136-module call graph, all state writers, capability issuance/consumption, branch protection and repository-variable audit remain open. Phase 0 is PARTIAL, not complete.

Confirmed constraints: v2 30-minute scheduler is frozen; v3 is the recurring scheduler candidate; main loop has multiple event entry paths; independent REA is a separate read-only trust boundary; Goal SQLite, ORCA queues, Recovery JSON and autonomous-loop-state are distinct stores; no dual-write or destructive migration; `AUTO_APPLY_PATCH=false` and `AUTO_DEPLOY=false`; owner-review is not execution approval.

## Phase 1 — baseline and contract core
Added pure Python contracts for immutable baseline, hypothesis, one-attempt plan, capability evaluation and deterministic evidence decision. The gate returns PASS/FAIL/HOLD only; it cannot authorize, merge, deploy or mutate a stable model. Identity, benchmark, evaluator independence, held-out results, safety and resource metrics are checked.

## Phase 2 — research and planning contracts
A hypothesis requires observed limitation, proposed mechanism, falsification condition, positive minimum gain and explicit scope allowlist. A plan binds hypothesis and baseline, benchmark versions, held-out suite, one-attempt limit, budget and timeout. LLM-based research is not invoked until contracts pass and a separately authorized task exists.

## Phase 3 — isolated single experiment
This PR provides synthetic fixture tests only. It does NOT claim a real model/agent experiment or measured capability gain. A real experiment requires one execution-approved task, isolated candidate, immutable baseline, fixed and held-out suites, independent evaluator, REA and evidence readback. No automatic promotion is enabled.

## Acceptance
- Pure tests run without network, model inference or repository mutation.
- Mismatched identities, missing evidence, non-independent evaluator, benchmark mismatch, regression, safety violations and resource regression fail closed.
- Exactly one attempt per initial experiment.
- No workflow dispatch, scheduler activation, task execution, state migration, approval grant, merge or deploy introduced here.

## Remaining work
1. Complete Phase 0 call graph and state-writer audit.
2. Run CI and independent REA on the contract-only PR.
3. Select an execution-approved single task and record reproducible baseline.
4. Obtain exact experiment approval required by repository policy.
5. Execute one isolated candidate experiment and evaluate independently.
