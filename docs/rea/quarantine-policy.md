# Quarantine test policy

## Purpose and gate separation

Quarantine is an observation-only lane for known flaky, order-dependent, or externally nondeterministic tests. It is not a way to hide an ordinary failing test.

- Main Gate: `pytest -m "not quarantine"` is the only pytest result that feeds L1/L2 deterministic pass, retry, halt, and promotion decisions.
- Observation lane: `pytest -m quarantine` runs separately. Its failures are recorded in logs, JUnit XML, and a 30-day artifact; they do not alter Main Gate status or error signatures.
- The quarantine metadata audit is a separate blocking CI check. Expired, malformed, unlinked, or overlong entries block CI.
- A missing observation artifact is not a zero-failure result. Inspect the job outcome and evidence status.

## Marker format

Use one function-level marker with literal keyword arguments:

```python
@pytest.mark.quarantine(
    reason="flaky clock behavior in CI",
    issue="#418",
    expires="YYYY-MM-DD",
)
def test_clock_behavior():
    ...
```

`reason` must be non-empty. `issue` must use `#123`, `ABC-123`, or a canonical issue URL in this repository. `expires` must be a literal ISO date. Positional arguments, `**kwargs`, variables, unknown fields, and duplicate fields are rejected.

The CI audit verifies issue-reference syntax and presence; it does not currently query GitHub to prove that the referenced issue exists or is open. The owning reviewer must verify that manually.

Maximum TTL is 30 days. Entries expiring within five days produce a warning. Expired entries and TTLs over 30 days fail strict CI. Class-level and inherited markers are rejected by the pytest collection policy.

## Lifecycle

1. **Quarantine admission:** create or identify a tracking issue, document the reproducible failure and evidence, and request a dedicated human-reviewed quarantine maintenance change. Normal feature/fix changes cannot add, remove, or edit quarantine markers.
2. **Observation:** review the quarantine job's JUnit XML and logs. Keep failures out of Main Gate metrics and error signatures.
3. **Five-day warning:** prioritize the fix or record investigation evidence in the issue. Any extension needs a new explicit maintenance review and remains limited to 30 days.
4. **Expiry:** ordinary feature PRs remain blocked until a dedicated review resolves the entry. Preferred resolution is to fix the test or implementation and remove the marker. Remove the test only when the tested behavior is genuinely obsolete.
5. **Promotion:** remove the marker only after shuffled/repeated L1 stability checks and the L2 Main Gate pass. The current built-in L1 runner supports seeds `101,202,303` and 2–5 repetitions per seed; it uses the repository's dependency-free plugin, not `pytest-randomly`. Example arguments: `--stability-check --stability-seeds 101,202,303 --stability-repeat-count 5`. L2 remains authoritative.

## Authorization boundary

The tampering checker blocks every quarantine marker addition, removal, or metadata change in an ordinary diff. It also blocks weakening the quarantine configuration, Main Gate exclusion, observation job, or TTL audit. This repository does not yet grant a self-service bypass for that finding: until a separately protected maintenance workflow is implemented and reviewed, keep marker changes blocked. A PR label or an agent-authored allowlist is not authorization.

No quarantine result or L1 receipt authorizes patch application, retry dispatch, merge, deployment, or production worker execution.