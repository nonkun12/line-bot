# ASDI Evolution Engine — Capability Improvement Contract v1

## Objective
ASDI exists to improve AI capability, not merely automate tasks or recover failures. A cycle discovers a measurable limitation, formulates a falsifiable hypothesis, plans a bounded experiment, builds an isolated candidate, independently evaluates it, applies safety/regression gates, and retains evidence for the next cycle.

## Improvement levels
- L1 Agent: planning, memory, tool selection, multi-step execution; prove with fixed and held-out task suites.
- L2 System: orchestration, evaluation, recovery, scheduling, collaboration; prove with end-to-end reliability, latency, resource and regression metrics.
- L3 Model: model weights or model-level inference behavior; prove with immutable model artifact identity and reproducible model evaluation. Prompt/routing changes alone are not L3.

## Immutable records
CapabilityBaseline binds subject/model/code/prompt/tool/runtime digests, benchmark identity/version, per-case and aggregate results, resource metrics and evaluator identity. ImprovementHypothesis binds limitation, evidence, mechanism, expected delta, falsification condition, regressions and scope. ExperimentPlan binds baseline/hypothesis, control/candidate, fixed and held-out suites, one-attempt limit, budget, timeout, scope, stop conditions and approvals. CandidateVersion binds exact code/model/config digests and build/test receipts. CapabilityEvaluation binds exact identities, evaluator, per-case results, primary/held-out metrics, safety/resource metrics and PASS/FAIL/HOLD. PromotionReceipt binds candidate/evaluation digest, policy, owner approval, canary, previous version and rollback target.

## Evaluation rules
1. Declare primary metric and minimum practical improvement before execution.
2. Compare baseline and candidate under the same versioned protocol.
3. Separate development, fixed regression and hidden held-out suites.
4. Builder cannot modify benchmark cases, scoring code or thresholds.
5. Require primary metric gain, bounded held-out regression, zero safety violations, acceptable resources and complete identity-bound receipts.
6. Missing, stale, contradictory or non-reproducible evidence is HOLD.
7. Passing evidence is not promotion authority.

## Role separation
Research proposes; Design plans; Builder builds; Evaluator independently measures; Recovery performs only bounded authorized repair; Orchestrator sequences; Owner Gate grants sensitive capabilities. Different model names alone do not establish independence: permissions, trusted checkout, credentials and artifact provenance must also be separated.

## RSI evidence
One self-modification is not RSI. Demonstrate repeated cycles where each independently verified version becomes the next baseline and initiates the next cycle, with reproducible held-out gains. Track validated gain per experiment, hypothesis hit rate, resources per gain, regression/rollback rate and self-diagnosis quality. Commit count and workflow success are not RSI metrics.

## Safety
No self-issued execution, repair, resume, merge, deploy or promotion capabilities. HOLD is sticky. Preserve historical state and adapters. No scheduler activation or multi-worker rollout before single-worker acceptance. Free-only and no-cloud-fallback constraints remain in force.
