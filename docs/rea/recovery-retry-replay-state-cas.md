# Recovery Retry Replay-State CAS Store

## Status

This is an isolated persistence primitive and test suite. It is not wired to a
signing workflow, Recovery workflow, queue dispatcher, or worker. A successful
CAS write is not execution authorization.

## Storage contract

- Dedicated file: `state/recovery-retry-replay.json` on the protected
  `orca-state` branch.
- State contains schema version, monotonically increasing revision, consumed
  approval IDs, and consumed nonces.
- The GitHub Contents API blob SHA is the compare-and-swap token. A stale blob
  produces a conflict and must result in HOLD.
- A successful write is followed by a read-back. The exact new state must be
  observed before the persistence operation returns successfully.
- HTTP errors, network failures, malformed responses, conflicts, and read-back
  mismatches all fail closed.

## Caller requirements

1. Load the state and retain its exact blob SHA.
2. Verify the signed admission against independently fetched source-run,
   artifact, task, lease, queue revision, and Recovery evidence.
3. Re-check global HOLD and emergency STOP.
4. Produce the next replay state with both approval ID and nonce consumed.
5. Commit using the exact blob SHA returned by the load.
6. Treat any error or ambiguous result as HOLD. Do not retry worker execution.
7. Only a separate future, independently reviewed integration may consume this
   durable result. This PR does not authorize that integration.

## Limits and future work

The state currently caps each consumed-record list at 100,000 entries and
rejects additions beyond the cap. Compaction/rotation requires a separately
reviewed design that preserves replay resistance; do not prune records
automatically. The paired ID/nonce lists must remain the same length.

## Explicit non-enablement

No production workflow changes, secrets, environment settings, retry dispatch,
worker starts, patch application, resume, hold clearing, merge, or deploy are
included. The existing Recovery production gate remains disabled.
