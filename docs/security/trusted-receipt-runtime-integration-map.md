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


## Workflow-level extraction findings (verified against main)

The current workflow is not safely separable by moving only the
`Run one bounded autonomous task` step:

- The `minimal-loop` job has one job-wide permission set:
  `actions: write`, `contents: write`, `pull-requests: write`,
  and `issues: write`.
- The task step receives `GITHUB_TOKEN` and
  `ORCA_APPROVAL_PUBLIC_KEYS_JSON`; it also performs the Orca claim and
  Goal Runtime invocation in the same shell process.
- The step relies on job-local files created by earlier steps:
  `/tmp/autonomous-loop-state.json`, the billing/budget attestation,
  emergency-stop and Global-HOLD observations, and the task catalog.
- Later steps in that same job consume mutable local files including
  `/tmp/minimal-autonomous-loop.jsonl`, the provisional marker, the
  REA evidence, and Recovery AI state. They publish a candidate branch,
  dispatch REA verification, reconcile evidence, and persist completion
  and Recovery AI state.
- The three-worker path is a separate branch inside the same privileged
  task step; it is not a separately permissioned worker job.

### Required job graph (do not implement as a permissions-only edit)

1. `prepare_and_claim` — protected workflow code; validates emergency STOP,
   Global HOLD, billing, signed approval, task/catalog identity and base SHA;
   performs the single durable claim; exports a minimal, signed, task-bound
   launch manifest. This job retains queue-write authority and never executes
   model-generated or task-provided code.
2. `untrusted_worker` — a separate ephemeral hosted job with read-only
   repository permissions only. It receives only the manifest and bounded
   task inputs; no GitHub queue token, approval public-key secret, signing
   capability, OIDC permission, attestation permission, or publication token.
   It emits bounded raw result/receipt/REA/Recovery AI evidence as an artifact.
3. `trusted_attestor` — runs only from the protected default-branch workflow
   definition. It independently queries the source run and exact attempt,
   checks worker job conclusion and exact artifact identity, downloads the
   artifact as data only, and rejects missing/ambiguous/oversized files.
   It re-derives the lease, owner, approval and task binding from trusted
   state; it must not trust worker-supplied identity fields. Only this job
   receives `id-token: write` and `attestations: write`. It creates and
   verifies the canonical envelope.
4. `finalize` — separate privileged job that consumes only the attestor's
   verified output. It rechecks STOP/HOLD and current queue revision, verifies
   the attestation again, commits the exact completion-evidence binding with
   CAS, reloads the state, and compares the persisted evidence byte-for-byte.
   Recovery AI PASS/readmission must use the same verified binding.
5. `report` — read-only reporting job. LINE/Render notifications must not
   inherit queue, repository, PR, or attestation write permissions.

### Data contracts and failure behavior

- The launch manifest must bind repository, source workflow path/ref/SHA,
  source run ID/attempt, task ID, logical task ID, lease ID, owner, nonce,
  approval ID/digest, instruction digest, allowed-path digest, and expiry.
- The worker artifact is untrusted data. It cannot set its own trusted run,
  lease, approval, supervisor outcome, or attestor identity.
- Artifact transfer must preserve exact bytes; do not parse and re-serialize
  before hashing. Reject duplicate JSON keys when parsing.
- A failed, cancelled, timed-out, skipped, retried, or ambiguous worker run
  cannot produce a success attestation. A rerun must use a fresh attempt-bound
  manifest and nonce; old artifacts are not reusable.
- If attestation, finalization, CAS, or readback fails, the task must not enter
  `done`, Recovery AI must not record PASS, and no retry/readmission is
  authorized. Preserve a fail-closed held/failed state with explicit evidence.
- No job may use `needs.*.outputs` as a substitute for cryptographic
  verification. Job outputs are routing hints only; the finalizer must verify
  the attestation and all expected identities itself.

### Explicit implementation blocker

The current `GoalRuntimeWorker.run_claimed_task` API combines worker execution
with receipt construction from a local result file. Before adding the jobs,
refactor this into separate interfaces: a trusted launch-manifest/claim
producer, an untrusted worker entrypoint that has no queue runtime dependency,
and a trusted finalizer that consumes raw artifact bytes. Do not expose
`GitHubQueueStateStore` or `OrcaQueueRuntime` to the worker job.

This is a verified design contract, not an implemented workflow. Keep all
execution, retry, HOLD-clear, patch, merge, deploy, and three-worker gates
closed until the complete job graph and negative tests exist.
