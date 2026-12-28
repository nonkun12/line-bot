# Signed Retry Ledger Lifecycle and Rotation

## Status

Design only. This document does not implement compaction, rotation, deletion,
or a production retry path. Until a separately reviewed migration exists, the
100,000-record limit remains a hard stop: admission consumption fails closed
and no retry is authorized.

## Invariants

1. A consumed approval ID or nonce must never become reusable while any
   admission carrying it could still pass signature and expiry validation.
2. Rotation must not discard replay-detection history. Archival is not deletion.
3. The active-ledger pointer and its revision must be updated with atomic CAS.
4. Any missing, corrupt, unavailable, or unverifiable archive/index means
   HOLD. There is no fallback to an empty ledger.
5. The signer and consumer remain separate from workers. Ledger maintenance
   grants no execution, patch, resume, hold-clear, merge, or deploy authority.

## Proposed segmented layout

- Keep one bounded active segment for new consumed approval IDs and nonces.
- When the active segment reaches a reviewed threshold below the hard cap,
  seal it as immutable, content-addressed data and verify its digest by
  read-back.
- Maintain a versioned manifest containing the ordered sealed-segment
  digests, active segment identifier, schema version, and monotonic revision.
- Publish the new manifest only through CAS against the exact prior blob/ref
  revision. A conflict requires a fresh read and full validation.
- Exact replay lookup must cover every sealed segment and the active segment.
  A probabilistic filter may accelerate lookup but must never be the sole
  authority for accepting an identifier.
- Retain sealed segments and their exact lookup index. Any future retention
  policy must prove that removed records cannot correspond to a still-valid
  signed admission and must be reviewed separately.

## Safe rollover protocol

1. Acquire the current manifest and all referenced segment digests.
2. Validate schema, monotonic revisions, uniqueness, and every segment digest.
3. Seal the active segment without changing or dropping any record.
4. Create a new empty active segment with a new unique identifier.
5. Build a candidate manifest that references all prior sealed segments plus
   the newly sealed segment and the new active segment.
6. Read back the candidate objects and verify exact bytes and digests.
7. CAS-publish the candidate manifest against the exact previous manifest
   revision.
8. Re-read the published manifest. Only an exact match is success.
9. On any failure or concurrent update, stop and HOLD; do not consume an
   admission or start a worker.

## Capacity and operational policy

- The current verifier's 100,000-entry cap remains authoritative.
- Rotation must be performed before the active segment reaches that cap.
- If rotation is unavailable, the system stops accepting new admissions.
- No automated deletion, TTL pruning, or lossy compaction is permitted.
- A future implementation must include concurrent rollover tests, crash
  injection at every write/read-back/CAS boundary, archive corruption tests,
  missing-index tests, and replay attempts against both active and archived
  segments.

## Release gates

Before implementation or production use, independently review:
- the exact membership algorithm and its behavior during concurrent rollover;
- the manifest CAS protocol and crash recovery;
- immutable archive permissions and digest verification;
- backup, restore, and disaster-recovery behavior;
- capacity alerts and a tested operator HOLD procedure.

This design does not satisfy external GitHub Environment reviewer, signing-key,
or branch-protection requirements. Those remain separate administrative gates.
