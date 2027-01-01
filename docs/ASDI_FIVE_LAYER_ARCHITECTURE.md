# ASDI Five-Layer Architecture

Status: proposal; documentation-only; no runtime behavior changes.

## Objective

Move ASDI from repetition-oriented autonomous loops to an evidence-driven research and self-improvement system. The system must demonstrate measurable capability gains rather than treating successful workflow execution or more loop iterations as progress.

## Non-negotiable constraints

- Free-only operation; no paid API, compute, or model fallback.
- GitHub-hosted execution; no always-on Mac dependency.
- Fail closed when approval, evidence, budget, or recovery state is missing.
- Task-scoped signed approvals; preserve REA evidence and rollback.
- No autonomous merge, deployment, secret access, or scope expansion.
- Existing v2 remains frozen. Do not reactivate frozen workflows as part of this proposal.

## Five layers

### 1. Research AI

Inputs: current capability evaluations, failure records, repository state, and explicitly allowed research sources.

Responsibilities:
- Identify a small number of testable improvement hypotheses.
- Attach evidence, expected effect, cost ceiling, and falsification criteria to each hypothesis.
- Avoid proposing changes without a measurable evaluation.

Output: versioned research proposal with hypothesis ID and evaluation plan.

### 2. Builder AI

Responsibilities:
- Convert one approved hypothesis into a narrowly scoped task.
- Use OpenCode as the coding/control interface where available.
- Restrict each task to an explicit allowlist of paths and commands.
- Produce a patch and reproducible test evidence; never merge or deploy.

Output: candidate patch, task manifest, test report, and provenance.

### 3. Evaluation AI

Responsibilities:
- Run deterministic regression tests and a fixed capability benchmark suite.
- Compare candidate results against a recorded baseline.
- Report pass/fail, score delta, variance, resource use, and regressions.
- Reject self-reported success; use independently reproducible measurements.

Output: signed or otherwise integrity-checked evaluation record.

Success requires:
- All required safety/regression tests pass.
- At least one predeclared target metric improves beyond its threshold.
- No protected metric regresses beyond its tolerance.
- The result is reproducible within the declared variance.

### 4. Recovery AI

Responsibilities:
- Detect timeout, invalid output, test regression, resource exhaustion, stale state, and partial writes.
- Stop dispatch on uncertainty; preserve logs and artifacts.
- Restore the last known-good state or isolate the failed candidate.
- Classify root cause and create a bounded retry only when policy permits.

Output: recovery record linking incident, evidence, rollback, and prevention action.

### 5. Orchestrator AI

Responsibilities:
- Schedule up to three isolated experimental lanes only after single-lane reliability is demonstrated.
- Give each lane a distinct hypothesis or approach; avoid duplicate work.
- Enforce independent workspaces, task IDs, resource ceilings, and artifact provenance.
- Compare results using the same evaluator and select only evidence-backed candidates.
- Request explicit human approval before merge or deployment.

Output: experiment ledger, lane contribution report, selected candidate, and recovery status.

## Operating model

Research -> scoped admission -> build -> evaluate -> recover if needed -> compare -> human review.

The loop may continue only when:
1. The prior run has a terminal, auditable result.
2. The next task has a non-empty, validated scope.
3. The free-only budget guard passes.
4. Approval is valid, unexpired, task-bound, and not replayed.
5. Recovery state is clear.

A NO_CHANGE, skipped, blocked, or unmeasured run is not a capability improvement.

## Three-lane rollout gates

Do not enable three parallel lanes immediately.

1. **Stage A — single-lane evidence:** one lane completes repeated end-to-end cycles with clean admission, reproducible evaluation, and recovery drills.
2. **Stage B — isolated parallel canary:** two then three lanes run independent, non-overlapping tasks; verify actual overlap, isolation, budget enforcement, and deterministic artifact attribution.
3. **Stage C — controlled integration:** evaluator ranks candidates; integration remains a separate approval-gated operation.

Parallel HTTP requests alone do not prove model-level parallel reasoning. Report the exact concurrency layer measured.

## Initial implementation sequence

1. Fix and verify the current signed-admission Environment secret wiring; do not weaken approval.
2. Inventory existing evaluators, task catalog, REA artifacts, recovery mechanisms, and scheduler workflows.
3. Define a baseline capability benchmark and machine-readable evaluation record.
4. Add the experiment ledger and hypothesis/task/evaluation linkage.
5. Add recovery-state reporting and failure-injection tests.
6. Prove single-lane operation before implementing isolated three-lane orchestration.

## First acceptance milestone

A single approved, bounded task must produce:
- task identity and approval provenance;
- patch limited to allowed paths;
- passing regression tests;
- baseline-versus-candidate capability measurements;
- REA evidence and reproducible artifacts;
- explicit recovery status;
- no merge or deployment.

Only after this milestone should parallel execution be expanded.
