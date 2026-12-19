# Recovery AI trusted failure-attestation design

**Status: DESIGN ONLY — no execution authorization.**

## Decision

Keep single Loop and three-worker Loop denied. Keep `ORCA_TRUSTED_RECEIPT_ATTESTATION_VERIFIED=false`. This document records the trust-boundary requirements before implementation; it does not enable retry, worker claims, patch application, merge, or deployment.

## Findings confirmed against PR #2290 HEAD

The persistence path is integrated into `.github/workflows/distributed-autonomous-loop.yml`: it persists selected failure evidence to the canonical `autonomous-loop-state` ledger and performs a verify-only readback. The retry admission path is also implemented:

- `scripts/orca_multi_lease_admit.py::readmit_failed_batch` requires exactly three tasks and approvals, unique logical/attempt identities, one failed source row and receipt per task, Recovery AI evidence, freshness/order checks, catalog binding, retry authorization, and Ed25519 approval verification.
- It builds all three readmissions before calling the queue transition, rechecks retry authorization, checks the canonical Recovery AI snapshot immediately before commit, then performs one CAS commit. A stale queue snapshot fails closed.
- `scripts/orca_multi_lease_queue.py::readmit_failed_tasks` preflights all three rows before mutation, rejects identity/approval/authorization reuse, verifies recovery and approval callbacks, appends new attempts, consumes approval and retry-authorization IDs, increments revision once, and validates the final state.
- `tests/test_persist_recovery_failure_hold.py` includes matching/missing Orca receipt checks, source-evidence persistence, unleased HOLD behavior, and atomic three-task persistence/readback.

These safeguards reduce replay, substitution, stale-state, and partial-batch risks. They do **not** authenticate the origin of the worker receipt.

## Critical trust gap

`scripts/orca_multi_lease_runtime.py::_digest` computes SHA-256 over JSON. The queue stores this digest as `evidence_sha256`; it is not a digital signature and does not prove who produced the receipt. `scripts/orca_worker_bridge.py::validate_worker_receipt` validates structure, task binding, status, REA, Control Tower, Recovery AI, and approval fields, but it does not verify a trusted receipt signature or independently authenticate GitHub workflow identity.

`scripts/persist_recovery_failure_hold.py` computes `evidence_bundle_sha256` from selected fields and binds it to the queue's digest string. The digest is recomputed during retry admission, but both the bundle and digest can originate from the same untrusted worker-produced data. Rehashing does not authenticate the producer. The existing tests demonstrate consistency and mismatch rejection, not cryptographic issuer authentication.

## Required architecture

### 1. Worker boundary — untrusted

- Worker may produce a proposed result and receipt payload only.
- Worker receives no signing key, GitHub OIDC signing permission, attestation permission, or credential capable of minting trusted provenance.
- Worker output is untrusted input, even when its schema and hashes are valid.
- The worker cannot write or modify the trusted supervisor's finalized receipt envelope.

### 2. Trusted supervisor — independent observation

A trusted supervisor outside the worker's writable sandbox must observe and record:
- actual process exit code and timeout/cancellation outcome;
- task ID, lease ID, lease owner, run ID and run attempt from the admission boundary;
- repository, workflow identity/path, protected ref and immutable source SHA;
- exact result bytes digest and exact canonical Orca receipt bytes digest;
- supervisor implementation/version and a unique evidence nonce.

The supervisor must not accept task-authored claims as proof of these facts. If the current worker isolation cannot prevent the worker from forging the supervisor record, signing must be refused until that isolation is corrected.

### 3. Independent attestor workflow

- Run from a protected, reviewed default-branch revision after the source workflow completes.
- Download artifacts as data only. Never execute source-run code, worker code, artifact-provided scripts, or downloaded commands.
- Verify repository identity, exact expected workflow ID/path, protected `main` ref, source SHA, run ID/attempt, conclusion, and unambiguous artifact identity.
- Independently validate supervisor-observed fields and Orca lease/receipt bindings before signing.
- Grant `id-token: write` and `attestations: write` only to the minimal attestor job/step; do not grant them to the worker job.
- Pin all third-party Actions to full commit SHAs.
- Sign only the canonical evidence envelope as the attestation subject.

A separate workflow that blindly signs worker-authored JSON is not a sufficient trust boundary. Artifact provenance establishes which workflow signed particular bytes; it does not by itself establish that the failure claim is semantically true.

### 4. Canonical subject

Use a versioned deterministic encoding (canonical JSON; UTF-8; fixed key ordering/separators; reject duplicate keys and unsupported numeric values). Bind at least:
- schema version, unique evidence ID/nonce and creation time;
- repository ID/name, workflow ID/path, source run ID/attempt;
- protected source ref and full immutable source SHA;
- task ID, logical task ID, lease ID, lease owner and lease run ID;
- supervisor-observed process outcome and supervisor version;
- exact task-result bytes digest and exact Orca receipt bytes digest;
- approval ID/digest and task-bound approval scope;
- REA, Control Tower and Recovery AI decision digests;
- validity and replay policy identifiers.

Recompute digests from exact bytes in the trusted validator. Do not treat a digest string copied from the worker or queue as proof of those bytes.

### 5. Verification at every trust transition

Add one shared verifier used by:
- `validate_worker_receipt` before accepting a finalized receipt;
- `persist_recovery_failure_hold.py` before writing a retry-eligible source record;
- durable readback before exposing source evidence to candidate discovery;
- `readmit_failed_batch` immediately before retry queue commit;
- retry execution admission immediately before a lease can be claimed.

The verifier must check the attestation cryptographically and enforce exact repository, workflow identity/certificate SAN, OIDC issuer, protected ref, source SHA, run ID/attempt, subject digest, task ID, lease ID, receipt digest, and replay policy. Persist the verified attestation reference and subject digest. Re-verify them on readback and retry admission. Missing, stale, mismatched, replayed, malformed, or unverifiable evidence is a hard HOLD.

For GitHub CLI verification, pin a reviewed version at or above 2.102.0 and enforce the exact certificate identity/SAN and expected issuer from machine-readable verification output. Do not rely on `--signer-workflow` alone or on predicate fields as cryptographic facts.

## Required negative and integration tests

1. Unsigned receipt and forged/invalid signature are rejected.
2. Receipt changed after signing is rejected.
3. Task ID, lease ID, run ID/attempt, source SHA, workflow path/ref, repository, issuer, or subject digest substitution is rejected.
4. Valid attestation from another repository or another workflow with a similar name is rejected.
5. Missing, expired/stale, malformed, duplicate, or replayed attestation is rejected.
6. Worker cannot access attestor permissions or modify finalized supervisor evidence.
7. Tampering with each signed field (approval, REA, Control Tower, Recovery AI, result bytes, receipt bytes) fails verification.
8. Durable readback and retry admission independently re-verify the attestation; deleting or replacing the attestation after persistence blocks retry.
9. A three-task batch with one invalid attestation commits zero retries and consumes no authorization.
10. CAS conflict, stale canonical Recovery AI snapshot, duplicate authorization, and duplicate approval continue to fail closed.

## Delivery sequence

1. Keep PR #2290 and #2291 unmerged and the three-worker gate false.
2. Implement supervisor-observed canonical envelope and isolated attestor boundary on a separate branch.
3. Add the shared verifier and negative/integration tests without enabling execution.
4. Run CI and independent SAKANA/Claude review against the exact final HEAD.
5. Only after independent PASS, reassess whether a single task can be safely trialed. Three-worker execution remains a separate approval decision.

## Explicit non-authorizations

This design does not authorize:
- clearing any Recovery AI HOLD;
- issuing or consuming a retry authorization;
- starting a single or parallel Loop;
- claiming queue work or constructing workers;
- applying patches, merging PRs, or deploying.
