# Distributed Loop / Recovery AI Redesign v1

Status: RFC — design only; not an execution or merge authorization.
Base revision: `ea752066fb9e8dbc2a09260c6e4fea9172a16f0e`.
Scope: prove one single-worker task end-to-end before enabling recurring or multi-worker execution.

## 1. Why the current design is not sufficient

The 2027-01-02 run `53294982028` is a concrete counterexample:

- The runtime queue was empty and refill reported `EXHAUSTED`, `eligible_catalog_count=0`, `selected_task_id=null`.
- The final report classified the run `BLOCKED` with `catalog_exhausted_mixed:held=59,review=2`; no task ran, no candidate SHA was produced, and independent REA was `NOT_RUN`.
- The policy admission artifact said `human_review_required_for_new_candidate` for a different newly proposed task. That is not authorization to resume the user's exact held task.
- Recovery AI completed successfully as a workflow but returned `BLOCKED` in `READ_ONLY` mode; repair, HOLD clear, resume and merge/deploy were all false.
- The reporting/classification path also failed at the job level despite having enough evidence to write a final BLOCKED report. A reporting defect must not be confused with a task failure or hidden by a generic workflow conclusion.

Therefore, “workflow success”, “task success”, “Recovery AI success”, “REA pass”, and “durable resume” must be separate typed outcomes. The present pipeline conflates some of these concerns and has multiple overlapping sources of task eligibility and authority.

## 2. Design objective and non-goals

**Objective:** one exact, owner-approved task moves through admission → isolated execution → candidate verification → independent REA → durable receipt/readback → explicit next-state decision. If any step fails, Recovery AI classifies the exact failure, proposes or performs only a pre-authorized bounded repair, proves the repair, and either safely resumes that same task once or leaves an actionable HOLD.

**Non-goals for v1:** three-worker execution, automatic merge, deploy, automatic global-HOLD clearing, broad LLM-authored repair patches, cross-task retries, or treating a generated review candidate as approved work.

GitHub remains the source of truth. No paid model/cloud fallback and no dependency on a local Mac. The existing Gemma 4 E2B LiteRT-LM lane may be used for bounded planning, but policy and verification remain deterministic and model-independent.

## 3. One authoritative state machine

Every run has one immutable `run_id + run_attempt + base_sha + task_id + task_spec_sha256 + approval_id` identity. All artifacts, state writes, repair attempts and REA receipts must carry this identity.

Allowed transitions:

1. `DISCOVERED` — candidate exists; never executable.
2. `REVIEW_REQUIRED` — exact candidate spec and allowed paths await owner review.
3. `APPROVED` — owner approval is verified against exact task ID, spec digest, paths, and one-shot nonce.
4. `ADMITTED` — durable lease/receipt is written and read back; only this transition grants one execution.
5. `RUNNING` — isolated worker has the exact lease and task identity.
6. `CANDIDATE_READY` — worker produced a diff and candidate SHA; changed paths and diff digest match the task allowlist.
7. `REA_PENDING` → `REA_PASS` or `REA_HOLD` — independent verifier checks the exact candidate SHA, not a branch name or a different commit.
8. `COMMITTED_FOR_REVIEW` — durable state records the exact successful receipt; a fresh reader verifies it from the persistent branch.
9. `COMPLETED` — task is terminal for this approval. Merge remains a separate human/required-gate operation.
10. Any invalid/missing/mismatched evidence → `HOLD`; no implicit transition out of HOLD.

A queue-empty run is `IDLE_NO_ELIGIBLE_TASK`, not a failed task. A run that only generates proposals is `PROPOSALS_WAITING_FOR_REVIEW`. Neither state may fabricate a task result, increment task failure counters, or invoke repair for a task that did not run.

## 4. Separate three authorities

Keep three independent signed capabilities; do not infer one from another:

- **Execution capability:** exact task ID + spec digest + allowed paths + base SHA + one-shot nonce + expiry.
- **Repair capability:** exact source run/attempt/task/failure fingerprint + one repair recipe ID + allowed paths + max attempts=1 + expiry.
- **Resume capability:** exact repaired candidate SHA + REA receipt + durable readback receipt + explicit owner approval to resume the same task.

None grants merge or deploy. No workflow may mint its own missing capability. A new catalog proposal or a similar task ID cannot inherit an approval. Global HOLD and task-local HOLD are separate gates; clearing one never clears the other.

## 5. Failure taxonomy and Recovery AI contract

Recovery AI consumes a versioned, immutable evidence bundle and emits one structured decision. It must not infer missing facts from log prose.

| Failure class | Example | Permitted action |
|---|---|---|
| `NO_ELIGIBLE_TASK` | empty queue; 59 held, 2 review-only | report IDLE; prepare review-only proposal; no task retry |
| `ADMISSION_DENIED` | no exact owner approval | HOLD / request exact review |
| `WORKER_PRE_EXECUTION_BLOCK` | sandbox unavailable before task starts | environment diagnostic; repair only with exact repair capability |
| `WORKER_TASK_FAILURE` | timeout or deterministic patch planner failure | one recipe-bound repair attempt if explicitly authorized |
| `CANDIDATE_INVALID` | paths/SHA/diff/format mismatch | reject candidate; no REA or publication |
| `REA_HOLD` | independent verifier rejects candidate | preserve evidence; no resume |
| `STATE_WRITE_FAILURE` | persistent store write failed | do not report completion; reconcile by idempotency key |
| `STATE_READBACK_MISMATCH` | read-after-write differs | HOLD; never retry task automatically |
| `REPORTING_FAILURE` | final summary/Sheets/notification failed | preserve execution outcome; mark reporting degraded separately |
| `UNKNOWN` | unclassified error | HOLD; no automated patch |

Recovery AI output schema (version 2) must include: source identity, evidence-manifest digest, failure class, root-cause codes, confidence, exact repair recipe ID or null, capability IDs, `repair_attempted`, `repair_verified`, `rea_status`, `state_readback_status`, `resume_authorized`, and `next_state`. Every authority boolean defaults to false. Unknown fields, missing fields, stale source attempts, and mismatched digests are rejected.

**No generic “repair the system” prompt may modify code.** Repairs are deterministic, narrow recipes tested against the failure class. If a failure has no recipe, Recovery AI emits a minimal PR proposal or HOLD; it does not invent a patch and retry.

## 6. Recovery transaction (same task only)

For a repair-capable failure:

1. Freeze the failed run evidence; compute a manifest containing artifact names, SHA-256 digests, source run identity and task identity.
2. Read durable state and task catalog; verify the exact task still exists and is not superseded, completed, or under a conflicting lease.
3. Match the failure fingerprint to exactly one reviewed repair recipe. Reject cross-task or cross-run matches.
4. Verify the one-shot repair capability and all STOP/Global HOLD/task HOLD gates.
5. Apply the recipe in a fresh isolated worktree; do not mutate the source branch or durable state in place.
6. Run focused regression tests plus the required full test suite. Verify only allowlisted paths changed.
7. Publish a candidate branch and obtain independent REA for that exact candidate SHA.
8. Persist a recovery receipt with compare-and-swap against the state revision; then fetch the persisted revision independently and verify every identity/digest.
9. Only if all prior checks pass, mark `REPAIR_VERIFIED_PENDING_OWNER_RESUME`. A distinct owner resume approval can re-admit the **same task** once. A different task always needs its own approval.

Repair success does not equal task success. The resumed task must still generate its own candidate and pass its own independent REA. No repair path can clear Global HOLD, merge, deploy, or launch three workers.

## 7. Durable ledger and idempotency

Use one canonical state schema with monotonic `state_revision`, per-task state, active lease, approval nonce digest, repair attempt, and append-only receipts. Each write uses compare-and-swap on the expected revision. Each receipt includes:

- `run_id`, `run_attempt`, `task_id`, `task_spec_sha256`
- `base_sha`, `candidate_sha`, `diff_sha256`, changed paths
- execution approval ID and nonce digest
- REA run ID, verified candidate SHA, verifier result and receipt digest
- Recovery AI decision ID and repair recipe ID (when applicable)
- persistent state commit SHA, state revision and independent readback digest

A retry with an already-consumed nonce is rejected. A duplicate dispatch returns the existing run/receipt and never creates a second lease. State writes are idempotent by receipt ID. Missing artifact, stale revision, duplicate task definition, malformed catalog, or ambiguous state fails closed.

## 8. Reporting must not control execution truth

Produce two independent results:

- `execution_outcome`: COMPLETED / IDLE / BLOCKED / HOLD, derived only from task, REA and durable receipt evidence.
- `reporting_outcome`: COMPLETE / DEGRADED / FAILED, derived from report/Sheets/notification delivery.

A reporting exception must never rewrite a valid execution outcome or cause an already-completed task to be executed again. Conversely, a successful GitHub Actions job must never be used as proof that the task passed.

Final report generation must be total: it emits a minimal machine-readable report even when detailed classification fails. Include the classifier exception class and safe source location; do not suppress the original failure. The report step may fail separately after the minimal report is uploaded.

## 9. Single-worker proof gate (required before 30-minute scheduler or 3 workers)

Do not enable recurring dispatch or parallel workers until all of the following pass in one exact run and are independently inspectable:

1. Exact owner-approved task admitted once; approval digest and lease read back.
2. One worker executes exactly one task in a fresh sandbox.
3. Candidate SHA differs from base SHA when a patch is expected; changed paths match the allowlist.
4. Regression tests pass.
5. Independent REA PASS references exactly the same candidate SHA.
6. Durable completion receipt is committed and fetched from the persistent branch; digest and revision match.
7. A fresh process reads the state and confirms the same task is COMPLETED with the exact receipt.
8. A deliberately injected, non-production failure proves Recovery AI classification and recipe selection.
9. The bounded repair test proves at most one repair attempt, regression verification, independent REA, durable readback, and same-task resume only when a separate resume capability is supplied.
10. A reporting-only injected failure proves reporting degradation cannot change execution truth or trigger another task run.

A failed item means the gate remains closed. Do not substitute workflow success, a green CI suite, a recovery workflow conclusion, or a branch merge for this proof.

## 10. Implementation sequence

- **Phase A — specification and contract tests:** implement the state transition validator, typed outcomes, failure taxonomy, evidence-manifest schema, and tests with no workflow dispatch side effects.
- **Phase B — read-only shadow mode:** run against actual artifacts and durable state; compare old/new decisions; no state mutation, repair, resume, or task dispatch.
- **Phase C — single-worker controlled execution:** enable one task only after owner approval and all Phase A/B contracts pass.
- **Phase D — Recovery AI one-shot repair:** enable only the recipe-based repair path and prove it using an injected test failure, not by damaging a production task.
- **Phase E — scheduler:** only after the single-worker proof gate passes; 30-minute scheduling remains disabled otherwise.
- **Phase F — three workers:** separate design and approval after single-worker success; independent leases, per-worker receipts and cross-worker conflict tests required.

## 11. Current run disposition

For source run `53294982028`, the correct disposition is `IDLE_NO_ELIGIBLE_TASK` plus `PROPOSALS_WAITING_FOR_REVIEW`, not a successful task and not a repairable worker failure. The held task `review-coverage-gap-d899162953` must remain held until its exact review/approval protocol is completed. The newly generated candidate `review-coverage-gap-b0aa85703b` is a different task and cannot inherit that approval.

This RFC does not change state, clear any HOLD, approve a task, dispatch a run, merge, or deploy.
