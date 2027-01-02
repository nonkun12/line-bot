# ASDI Phase 0 — authority and state audit summary

Inspected main revision: 578efeb550c99c9391bd2c4319bb3499347a96fc (2027-01-02).

The initial path inventory identified 44 workflow files and 136 related Python module paths. All 44 workflow files were fetched and scanned for triggers, permissions, concurrency, dispatch calls, and state surfaces. Deeper inspection covered the primary Distributed Autonomous Loop, v3 recurring scheduler, frozen v2 scheduler, continuation, post-run, recovery, independent REA, ORCA queue stores, Goal SQLite, Recovery JSON, and self-improvement state persistence.

## Confirmed findings
- v2 30-minute scheduler is frozen; v3 is the recurring scheduler candidate.
- Main loop has multiple entry paths and combines discovery, admission, execution, Goal and ORCA integration.
- Independent REA is a separate read-only trust boundary and must remain separate.
- Goal SQLite, ORCA queue/multi-lease, Recovery JSON and autonomous-loop-state have distinct consistency models.
- Recovery review and task execution approval are distinct. Owner-review does not grant execution.
- AUTO_APPLY_PATCH=false and AUTO_DEPLOY=false remain unchanged.

## Remaining Phase 0 gaps — do not call complete
- Complete call graph for all 136 Python paths.
- Enumerate every writer to autonomous-loop-state, ORCA queue and multi-lease state.
- Map every issuer and consumer of execution, repair, resume, merge and deploy capabilities.
- Verify branch protection/rulesets and repository variables through read-only evidence.
- Reconcile all active dispatch paths and obtain independent architecture review.

No workflow or scheduler was activated, no existing state was modified, no task was resumed, and no merge/deploy was performed by this audit.
