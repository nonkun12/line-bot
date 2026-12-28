# Signed Recovery Retry Admission

## Status

This is a verifier and design foundation only. It does not enable Recovery
execution. The production workflow must remain fail-closed until the signing
job is protected by a verified human-approval environment, replay state is
persisted with atomic compare-and-swap (CAS), and end-to-end provenance passes
independent review.

## Approval boundary

The proposed signer job reuses GitHub Environment `orca-admission` as the
human approval boundary. The environment must have required reviewers
configured and tested. Repository source cannot prove that configuration.
During the last successful read-only inspection, the `main` branch protection
endpoint reported protection disabled. Recheck the current ruleset/branch
protection state before relying on branch-controlled workflow code; the
available GitHub connection cannot verify or change this administrative setting.

The existing Ed25519 key ID is `iphone-ed25519-01`. Reusing it avoids
introducing a second secret, but couples the compromise impact of three-worker
admission and Recovery retry signing. The signed schema and verifier are
purpose-specific; the longer-term safer option is a dedicated Recovery key
stored in the same protected environment. Do not silently rotate or create
keys as part of this PR.

Environment approval may only release the signer job. It does not authorize
worker execution, patch application, hold clearing, resume, merge, or deploy.

## Signed payload

The signature binds the exact source repository and producer workflow, source
run ID and attempt, source commit SHA, downloaded artifact SHA-256, ORCA task
ID, lease ID, queue revision, Recovery AI evidence SHA-256, approval ID,
nonce, issue/expiry timestamps, schema version, and key ID.

The source run must be independently fetched from GitHub and verified as a
completed failed run from the expected workflow, repository, branch, SHA, and
attempt. Download the artifact by exact run ID and attempt and hash its bytes.
Read task, lease, queue revision, and Recovery AI evidence from trusted durable
state; never trust workflow_dispatch inputs as the source of those bindings.

## Replay protection and atomicity

`consume_signed_retry_admission` is a pure state transition. The caller MUST
persist the returned state with a compare-and-swap against the exact prior
Git ref/blob revision. A CAS conflict means HOLD and a fresh read; it must
never cause worker execution or silent replay. Both approval IDs and nonces
are consumed. A valid signature without a successful durable CAS commit is
not authorization.

## Required workflow integration

1. Put the signing job behind `environment: orca-admission`.
2. Keep private-key access isolated from artifact parsing, model inference,
   and worker execution.
3. Grant least-privilege permissions; no broad write token in the signer job.
4. Bind the exact run attempt and artifact digest, task/lease/revision, and
   fresh Recovery AI evidence.
5. Re-check global HOLD and emergency STOP immediately before CAS consume.
6. Keep all execution/patch/resume/hold-clear/merge/deploy flags false.
7. Preserve the production `authorized=false` gate until reviewer settings,
   CAS persistence, and end-to-end negative tests are independently verified.

## Negative tests

Malformed schema; wrong repository/workflow; run ID/attempt/SHA mismatch;
artifact digest mismatch; task/lease/revision mismatch; Recovery evidence
digest mismatch; unknown key; invalid signature; expired/future approval;
overlong TTL; duplicate approval ID; duplicate nonce; malformed consumption
state; and concurrent CAS conflict. Missing evidence always means HOLD.

## Trade-offs

Reusing the current key is operationally simpler but increases blast radius.
The existing protected environment can gate secret access only if required
reviewers are actually configured. The GitHub connection used for this
inspection cannot read environment reviewer settings or secret values. These
are external release gates, not conditions that can be inferred from passing
repository CI.


## Canonical signature profile

The signed payload uses a deliberately restricted scalar schema: fixed ASCII
field names, ASCII-only string values, and integers only (no booleans, floats,
arrays, or nested objects). Under these constraints, sorted compact JSON
serialization is byte-identical to RFC 8785/JCS for the signed payload. The
verifier rejects unknown fields and non-ASCII strings before signature
verification. Cross-language implementations must preserve this exact profile.

The replay ledger rejects a new consumption once either consumed-record list
already contains 100,000 entries. It does not produce an over-limit state;
ledger rotation requires a separate reviewed migration.

## Current release gate status (2026-12-22)

- PR #2378 is merged to `main`; its run-attempt evidence binding and empty
  queue classification changes are now part of the base branch.
- This PR remains a verifier/design foundation only. Production Recovery
  dispatch is not wired and `authorized=false` remains mandatory.
- Do not release signing until `orca-admission` required reviewers are
  independently verified, a dedicated Recovery Ed25519 key is provisioned
  and independently verified, the canonicalization profile has independent
  cross-implementation test evidence, branch protection is confirmed, and
  ledger rotation/retention is designed and reviewed.
- Any unavailable or unverified gate means HOLD. No retry, worker, patch,
  resume, hold-clear, merge, or deploy authority is granted here.
