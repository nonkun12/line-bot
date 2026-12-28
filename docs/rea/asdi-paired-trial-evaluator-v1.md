# ASDI paired-trial evaluator v1

Status: diagnostic-only implementation. This evaluator consumes captured records; it does not execute Builder AI, Recovery AI, candidate code, tests, workflows, or repository mutations.

## Why this exists

The first offline paired benchmark established that the synthetic RAG harness is repeatable, but it produced identical baseline/candidate metrics and performed no model inference. It therefore provides no evidence of capability improvement.

The next evaluation layer checks whether repository-owned Builder and Recovery task records are complete and repeatable without conflating the two lanes.

## Rules

- Exactly two records are required per requested task.
- Each record is first checked by `validate_diagnostic_record`.
- Run IDs must be unique; baseline and candidate SHAs must match across the pair and must differ from each other.
- A mismatch in status or failed-check set becomes `NON_DETERMINISTIC`; results are never averaged.
- A consistently failed task remains `FAIL`.
- R-03 remains `INCONCLUSIVE`, even when its two observations agree.
- Builder and Recovery counts are reported separately. There is no combined score.
- Missing, extra, malformed, duplicate, or mismatched records are rejected.
- The output is always `DIAGNOSTIC_ONLY`; all execution, patch, dispatch, merge, and deploy authority flags remain false.

## Limits

This is a record-integrity and repeatability evaluator, not an agent benchmark runner. It does not prove that an AI performed the recorded work, that the logs are authentic, or that any model improved. Independent provenance and attestation remain separate requirements.
