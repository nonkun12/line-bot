# Trusted receipt attestation: runtime integration map

Status: design / implementation checklist only. This document does not authorize task execution, queue claims, retries, HOLD clearing, patch application, merge, or deployment.

Base reviewed: `main` at `973d5c16380b50ab0e491f8909135b60a5c99ae5`.
Related primitive PR: #2298, branch `security/trusted-receipt-attestation-verifier-20261219`, HEAD `62cb1177a325aa7cb790d158a39f42fa21615025`.

## Confirmed current call graph

1. `.github/workflows/distributed-autonomous-loop.yml` runs the task path inside the single `minimal-loop` job. The job currently has `actions: write`, `contents: write`, `pull-requests: write`, and `issues: write`.
2. The `Run one bounded autonomous task` step exposes `GITHUB_TOKEN` and `ORCA_APPROVAL_PUBLIC_KEYS_JSON` to `scripts/orca_goal_runtime_adapter.py`. The same job also owns queue access and later publication steps.
3. `scripts/orca_goal_runtime_adapter.py::main` constructs `GitHubQueueStateStore` with the GitHub token, then constructs `OrcaQueueRuntime` and calls `run_one`.
4. `scripts/orca_goal_runtime_adapter.py::GoalRuntimeWorker.run_claimed_task` calls the Goal Runtime runner as an in-process callable. It reads the worker result file, parses JSON, and returns a Python receipt. This is not an isolated worker/supervisor process boundary.
5. `scripts/orca_worker_bridge.py::OrcaWorkerBridge.run_one` calls `validate_worker_receipt`, then `runtime.complete`. The current receipt checks task/base/instruction/path identity, result status, nonce, Recovery AI presence, Control Tower, REA, and publication gates. It does not verify a cryptographic attestation.
6. `scripts/orca_queue_runtime.py::complete` calls `orca_queue_engine.complete`; the transition marks the task `done` and clears the lease without requiring durable completion evidence.
7. `scripts/orca_github_queue_store.py::commit` uses CAS and sequential revision checks, but the queue schema does not currently bind a trusted receipt attestation to the `done` transition.
8. `scripts/recovery_ai_loop_adapter.py::record_loop_outcome` accepts a PASS after checking exit code, base SHA, produced SHA, and run nonce. It persists those values and reads them back, but does not require a cryptographically verified receipt.
9. `workflow_run` artifact publication exists for loop evidence, but no separate protected-main trusted-attestor workflow currently signs a supervisor-created receipt envelope.

## Required architecture change

The security boundary cannot be created by merely importing the verifier into the existing in-process call graph. The worker and its supervisor must be separated at the GitHub job boundary.

### A. Unprivileged worker job

- Run only the exact one-task worker payload on a hosted ephemeral runner.
- Grant no `id-token: write`, no `attestations: write`, no repository contents write, no PR/issue write, and no approval/signing secrets.
- Do not expose the queue-state token or any token capable of mutating protected state to the worker process.
- Upload only bounded raw evidence files as inert artifacts. Never execute downloaded artifacts in the attestor.
- Treat all worker output bytes and all worker-provided JSON as untrusted input.

### B. Protected-main supervisor / attestor job

- Trigger from a trusted workflow on protected `main`, not from a worker-controlled branch or artifact workflow.
- Independently fetch the source workflow run metadata and exact run attempt through GitHub APIs.
- Verify repository, workflow ID/path, workflow ref, protected source SHA, event, run ID/attempt, worker job conclusion, and artifact identity before reading artifacts.
- Download the exact artifact as data only; hash exact raw result, receipt, REA, Recovery AI decision, and approval bytes.
- Re-derive task, logical-task, lease, owner, and approval identity from trusted queue/control state. Do not accept these identities solely from worker JSON.
- Construct the canonical supervisor envelope outside the worker boundary.
- Only this job receives `id-token: write` and `attestations: write`; pin every third-party Action to a full commit SHA.
- Sign the envelope with GitHub artifact attestation and immediately verify it using the pinned GitHub CLI/Sigstore verifier. A signed envelope is evidence, not execution authority.

### C. Shared verifier gates

The same verifier and expected-identity builder must be used at all of these boundaries:

1. Bridge: verify the attestation before `runtime.complete`; missing or invalid evidence must leave the task non-completed and release/hold the lease safely.
2. Queue transition: persist the envelope digest, attestor run ID/attempt, source run ID/attempt, task ID, lease ID, owner, nonce, and result digest as part of the `done` state. The pure state transition must reject a completion record without the complete evidence schema.
3. Queue persistence: after CAS commit, reload the state and compare the exact persisted completion-evidence object and revision. A failed readback is a hard failure.
4. Recovery AI: a PASS may reset failure state only after the same cryptographic verifier succeeds and the exact attestation digest is persisted and read back. SHA + nonce alone are not trusted attestation.
5. Recovery retry / readmission: verify the original signed receipt and a fresh task-bound retry approval before any new lease claim. Replay, expiry, wrong run attempt, changed SHA, changed lease, or changed task is a hard HOLD.

## Acceptance tests before a single-task trial

- Worker has no signing permissions, approval secrets, or queue-write token.
- Attestor rejects fork, wrong workflow path/ref, wrong source SHA, wrong run ID/attempt, unsuccessful worker job, missing/ambiguous artifact, and mismatched artifact digest.
- Attestor never checks out or executes worker artifact contents.
- Envelope parser rejects duplicate keys, non-canonical JSON, incomplete identity, invalid timestamps, stale/expired envelope, and wrong subject digest.
- GitHub CLI verifier rejects wrong issuer, SAN, signer workflow, source repo/ref/SHA, predicate type, runInvocationURI, subject digest, and missing verified timestamps.
- Replay guard atomically rejects a repeated `repository + run_nonce`; replay-store errors fail closed.
- Bridge cannot mark a task done without verified attestation.
- Queue state persists and reads back the exact attestation binding; tampering or stale CAS fails closed.
- Recovery AI cannot record PASS or reset failure counters without the same verified attestation.
- Retry/readmission cannot claim a lease without a fresh approval bound to the verified original receipt.
- Exact-HEAD Pytest, syntax, REA, and independent SAKANA AI + Claude reviews all pass before any merge consideration.

## Rollout order

1. Build the worker/attestor job split while execution remains disabled.
2. Integrate the shared verifier into Bridge, queue persistence/readback, Recovery AI success, and retry/readmission.
3. Run all negative and integration tests with synthetic fixtures only; do not dispatch the task worker.
4. Obtain exact-HEAD independent reviews and REA PASS.
5. Only after explicit operator authorization and all independent gates pass, reassess one single-task run.
6. Do not enable three workers until the single-task path has a verified successful end-to-end receipt and recovery test.

## Non-authorizations

This document grants no execution approval, queue-claim permission, retry permission, HOLD-clear authority, patch authority, merge authority, or deploy authority. Keep `AUTO_APPLY_PATCH=false`, `AUTO_DEPLOY=false`, free-only billing gates, and all execution gates closed until separately authorized.
