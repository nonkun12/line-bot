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

This integration branch is cut directly from current main after PR #2379 and
PR #2380 were merged. The signed verifier and GitHub CAS replay-store
implementation are reused from main and are not duplicated in this change.
CI therefore tests the wrapper against the exact current-main dependencies.

Production workflow integration remains blocked on verified human reviewers
for the signing environment, a dedicated Recovery signing key, exact
run-attempt artifact retrieval and digest verification, trusted task/lease/
queue/recovery evidence derivation, and independent end-to-end review.
