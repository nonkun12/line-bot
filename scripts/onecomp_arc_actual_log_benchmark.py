"""Benchmark ARC against a sanitized excerpt from a real failed Loop Actions run.

Only allowlisted, redacted diagnostic lines are embedded. No raw job log,
credentials, task fingerprints, or user content is stored in this fixture.
This measures archival/recall behavior, not a production integration.
"""
from __future__ import annotations

import importlib.metadata
import sys
import tempfile
from pathlib import Path

from onecomp import CompactionConfig, CompactionRunner

EXPECTED_VERSION = "1.5.0"
SOURCE_RUN = "48733893219"

# Sanitized excerpt from the real minimal-loop job. Timestamps are retained;
# task identifiers and fingerprints are replaced with stable placeholders.
REAL_REDACTED_LOOP_EXCERPT = """2026-12-11T07:12:07Z MINIMAL_LOOP=RUN task=<TASK_ID> index=1/1
2026-12-11T07:12:07Z REA_RAG_CONTEXT attached=true
2026-12-11T07:12:31Z implementer: model_unresolved: NO_CHANGE lacks independent coverage evidence
2026-12-11T07:12:31Z CONTROL-TOWER status=observed reviewer=disabled_by_config signals=1 patterns=2 proposals=2 reviewed=0 approved=0 unreviewed=2 review_errors=0
2026-12-11T07:12:31Z Multi-agent development failed: model_unresolved: NO_CHANGE lacks independent coverage evidence
2026-12-11T07:12:32Z MINIMAL_LOOP:HALT task=<TASK_ID> fingerprint=<REDACTED>
2026-12-11T07:12:32Z MINIMAL_LOOP:HALT task=<TASK_ID> reason=recovery_ai_requires_hold
2026-12-11T07:12:36Z AUTONOMOUS_SAFETY_GATE_RESULT: BLOCKED
2026-12-11T07:12:44Z LOOP_OUTCOME: failure
2026-12-11T07:12:48Z RECOVERY_AI_FAILURE_HOLD_PERSISTED=<TASK_ID>
2026-12-11T07:12:48Z RECOVERY_AI_FAILURE_HOLD_VERIFIED=<TASK_ID>
2026-12-11T07:12:48Z REA_CANDIDATE=NOT_ELIGIBLE reason=candidate_has_no_commit
"""


def main() -> int:
    version = importlib.metadata.version("onecomp")
    if version != EXPECTED_VERSION:
        raise SystemExit(f"unexpected_onecomp_version:{version}")
    if "torch" in sys.modules or "transformers" in sys.modules:
        raise SystemExit("quantization_stack_imported_during_real_log_benchmark")
    if any(marker in REAL_REDACTED_LOOP_EXCERPT.lower() for marker in ("ghp_", "sk-", "bearer ", "authorization:")):
        raise SystemExit("credential_marker_in_real_log_fixture")

    # Split the authentic, sanitized run excerpt into chronological observations
    # to model an accumulating session without fabricating additional run data.
    lines = REAL_REDACTED_LOOP_EXCERPT.splitlines()
    chunks = ["\\n".join(lines[i:i + 2]) + "\\n" for i in range(0, len(lines), 2)]
    with tempfile.TemporaryDirectory(prefix="onecomp-real-loop-log-") as tmp:
        config = CompactionConfig.persistent(
            str(Path(tmp) / "archive"),
            keep_recent=1,
            inline_max_chars=256,
            citation_head_chars=96,
            citation_tail_chars=96,
            max_recall_units=16_384,
        )
        with CompactionRunner(config) as compactor:
            records = []
            messages = []
            for index, chunk in enumerate(chunks):
                record = compactor.record_observation(
                    command=f"sanitized-real-loop-actions-phase-{index}",
                    content=chunk,
                    source_key=f"actions-run-{SOURCE_RUN}-sanitized-phase-{index}",
                    returncode=1 if index == len(chunks) - 1 else 0,
                    tags=["loop", "real-run", "sanitized", "failure", "hold"],
                )
                records.append(record)
                messages.append(compactor.make_observation_message(record))

            before_chars = sum(len(str(m.get("content", ""))) for m in messages)
            compacted = compactor.compact(messages)
            after_chars = sum(len(str(m.get("content", ""))) for m in compacted)
            recalled_parts = []
            for record, expected in zip(records, chunks, strict=True):
                recalled = compactor.handle_action(f"_recall §{record.obs_id}")
                if recalled is None or not recalled.exact or recalled.body != expected:
                    raise SystemExit("real_log_exact_recall_failed")
                recalled_parts.append(recalled.body)
            recalled_full = "".join(recalled_parts)
            if recalled_full != REAL_REDACTED_LOOP_EXCERPT:
                raise SystemExit("real_log_reassembled_content_mismatch")
            required = (
                "model_unresolved: NO_CHANGE lacks independent coverage evidence",
                "reason=recovery_ai_requires_hold",
                "AUTONOMOUS_SAFETY_GATE_RESULT: BLOCKED",
                "LOOP_OUTCOME: failure",
                "RECOVERY_AI_FAILURE_HOLD_VERIFIED=",
                "REA_CANDIDATE=NOT_ELIGIBLE",
            )
            if any(token not in recalled_full for token in required):
                raise SystemExit("real_log_safety_signal_missing_after_recall")
            reduction = 0.0 if before_chars == 0 else 100.0 * (before_chars - after_chars) / before_chars
            print("ONECOMP_REAL_LOOP_LOG_BENCHMARK=PASS")
            print(f"ONECOMP_VERSION={version}")
            print(f"SOURCE_ACTIONS_RUN={SOURCE_RUN}")
            print("FIXTURE=sanitized_real_failure_excerpt_split_into_observations")
            print(f"OBSERVATIONS={len(records)}")
            print(f"ORIGINAL_MODEL_VISIBLE_CHARS={before_chars}")
            print(f"COMPACTED_MODEL_VISIBLE_CHARS={after_chars}")
            print(f"MODEL_VISIBLE_REDUCTION_PERCENT={reduction:.2f}")
            print("ALL_OBSERVATIONS_EXACT_RECALL=PASS")
            print("FAILURE_HOLD_AND_SAFETY_SIGNALS_PRESERVED=PASS")
            print("PRODUCTION_LOOP_MODIFIED=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
