# ASDI benchmark evidence intake

The capability evaluator and Research AI bridge compare paired observations.
This intake layer accepts a captured benchmark bundle and produces a
content-addressed evaluation record.

## Run

```bash
python -m scripts.evaluate_asdi_benchmark_bundle --input evidence.json --output evaluation.json
```

The input bundle must include a validated research hypothesis, paired
baseline/candidate observations, full 40-character Git revisions, a SHA-256
digest for the exact benchmark dataset, source/run identifiers, and explicit
provenance flags. Baseline and candidate must use identical benchmark/trial
pairs. Target metrics require repeated trials.

## Trust boundary

This tool does not execute model inference, run candidate code, fetch a
benchmark dataset, or independently attest a source. It rejects synthetic
fixtures and any claim that the bundle is already production evidence.
Its output is always
`UNTRUSTED_PENDING_INDEPENDENT_ATTESTATION`; a PASS means only that the
supplied observations satisfy the declared comparison criteria.

The tool grants no execution, dispatch, patch, merge, or deployment authority.
A separate trusted runner, locked holdout registry, signed dataset provenance,
and independent attestation are still required before results can become
production capability evidence.
