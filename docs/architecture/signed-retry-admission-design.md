# Signed Retry Admission: fail-closed design

## Current state

The bounded Recovery workflow intentionally emits `authorized=false` and
`RETRY_ADMISSION=HOLD`. This is a safety interlock, not a completed retry
authorization implementation. Artifact availability, a failed workflow
conclusion, or a Recovery AI recommendation must never independently authorize
a retry.

No change in this PR enables repair, patch application, task resume, HOLD
clearing, merge, or deployment. The workflow remains blocked until every
acceptance condition below is implemented and independently tested.

## Required signed admission payload

A future admission must bind all of the following in one canonical,
content-addressed payload:

- repository identity and trusted workflow identity;
- source workflow run ID, exact run attempt, source commit SHA, and artifact
  digest;
- exact task ID, ORCA lease ID, queue revision, approval ID, and failure
  fingerprint;
- Recovery AI readback revision and evidence digest;
- one bounded retry number and an explicit allowed action;
- expiration time, signer identity, and policy version.

The payload must be signed by an explicitly trusted Ed25519 key or an
equivalently verified Sigstore identity. Verification must use a pinned
trust policy and reject unknown keys, expired signatures, duplicate approval
IDs, stale queue revisions, mismatched run attempts, and mismatched artifact
digests.

## Admission sequence

1. Read the source run and exact attempt from the GitHub API; require the
   caller-supplied values to match exactly.
2. Download only the attempt-scoped artifact and verify its digest against the
   signed payload.
3. Validate the source task result, task/lease identity, failure fingerprint,
   and queue revision against the durable ORCA state.
4. Read the current Recovery AI state and require its revision and digest to
   match the signed payload.
5. Verify the signature and trust identity, expiration, one-retry limit, and
   consumed-approval registry.
6. Atomically consume the approval ID and claim the exact retry lease. Any
   conflict or unavailable evidence must produce HOLD.
7. Keep patch application, task resume, global HOLD clearing, merge, and deploy
   as separate authorization boundaries. Retry Admission must not imply any
   of them.

## Required negative tests

- altered artifact, source SHA, run attempt, task ID, lease ID, queue revision,
  failure fingerprint, or Recovery AI digest;
- unsigned, unknown-key, expired, revoked, malformed, or replayed approval;
- concurrent duplicate admission and already-consumed approval ID;
- missing, stale, or unreadable evidence;
- non-transient failure and maximum-attempt exhaustion;
- kill switch, global HOLD, emergency stop, or policy denial.

Every negative case must remain HOLD/BLOCKED with all authorization flags
false and no durable task mutation. Only a separately reviewed implementation
with passing CI and independent security review may replace the current
`authorized=false` interlock.
