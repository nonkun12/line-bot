# Recovery Retry CAS Integration

This change connects the signed retry verifier to the durable replay-state CAS
store. It does not wire the function into a production workflow and does not
authorize retry dispatch, worker execution, patching, resume, HOLD clearing,
merge, or deployment.

The integration performs this sequence:

1. Load the current durable replay ledger and its exact blob SHA.
2. Verify the Ed25519 admission against the complete expected source/task
   bindings, TTL, key, approval ID, and nonce.
3. Produce the one-step append-only consumption state.
4. Commit against the exact prior blob SHA.
5. Require the CAS store's exact read-back before returning.

Any signature, replay, load, CAS, write, or read-back error must HOLD. A
successful return means only that the approval was durably consumed; it is
not execution authority.

## Dependency order

The signed verifier is included in this branch so CI checks out a complete,
self-contained source tree at the exact PR head SHA. This PR targets main and
does not depend on the PR merge ref for imports. The verifier implementation
must remain byte-for-byte aligned with PR #2379; after PR #2379 is merged, a
clean follow-up integration branch should be cut from the updated main before
merging this CAS wrapper.

Production workflow integration remains blocked on verified human reviewers
for the signing environment, a dedicated Recovery signing key, exact
run-attempt artifact retrieval and digest verification, trusted task/lease/
queue/recovery evidence derivation, and independent end-to-end review.
