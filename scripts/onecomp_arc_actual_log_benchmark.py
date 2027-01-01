"""Benchmark ARC using non-sensitive diagnostic metadata derived from a Loop run.

Only component, phase, and diagnostic_class fields are archived. Task outcomes,
approval/REA/HOLD state, control decisions, identifiers, credentials, and raw
logs are excluded. This measures archival/recall behavior, not production use.
"""
from __future__ import annotations

import importlib.metadata
import sys
import tempfile
from pathlib import Path

from onecomp import CompactionConfig, CompactionRunner

EXPECTED_VERSION = "1.5.0"

# Allowlisted diagnostic metadata only; no task outcome or safety decision.
REAL_REDACTED_LOOP_EXCERPT = """component=worker phase=validation diagnostic_class=boundary-test
component=worker phase=pytest diagnostic_class=boundary-test
component=worker phase=compile diagnostic_class=boundary-test
component=review phase=validation diagnostic_class=boundary-test
component=worker phase=reporting diagnostic_class=boundary-test
"""


def main() -> int:
    version = importlib.metadata.version("onecomp")
    if version != EXPECTED_VERSION:
        raise SystemExit(f"unexpected_onecomp_version:{version}")
    if "torch" in sys.modules or "transformers" in sys.modules:
        raise SystemExit("quantization_stack_imported_during_real_log_benchmark")
    forbidden = (
        "EXECUTION_APPROVAL", "APPROVAL_GATE", "REA_", "RECOVERY_AI",
        "CONTROL_TOWER", "CANDIDATE_ELIGIBLE", "TASK_STATUS", "QUEUE_PROGRESS",
        "POLICY_ADMITTED", "HOLD", "BLOCKED", "NO_CHANGE", "credential",
        "secret", "token", "ghp_", "sk-", "bearer ", "authorization:",
    )
    if any(marker.lower() in REAL_REDACTED_LOOP_EXCERPT.lower() for marker in forbidden):
        raise SystemExit("forbidden_operational_or_credential_marker_in_fixture")

    # Split the authentic, sanitized run excerpt into chronological observations
    # to model an accumulating session without fabricating additional run data.
    lines = REAL_REDACTED_LOOP_EXCERPT.splitlines()
    chunks = ["\n".join(lines[i:i + 2]) + "\n" for i in range(0, len(lines), 2)]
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
                    source_key=f"diagnostic-phase-{index}",
                    returncode=1 if index == len(chunks) - 1 else 0,
                    tags=["loop", "synthetic-diagnostic", "allowlisted"],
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
            if recalled_full != REAL_REDACTED_LOOP_EXCERPT:
                raise SystemExit("allowlisted_diagnostic_fixture_changed_after_recall")
            reduction = 0.0 if before_chars == 0 else 100.0 * (before_chars - after_chars) / before_chars
            print("ONECOMP_ALLOWLISTED_DIAGNOSTIC_LOG_BENCHMARK=PASS")
            print(f"ONECOMP_VERSION={version}")
            print(f"SOURCE_ACTIONS_RUN=OMITTED")
            print("FIXTURE=allowlisted_diagnostic_metadata_split_into_observations")
            print(f"OBSERVATIONS={len(records)}")
            print(f"ORIGINAL_MODEL_VISIBLE_CHARS={before_chars}")
            print(f"COMPACTED_MODEL_VISIBLE_CHARS={after_chars}")
            print(f"MODEL_VISIBLE_REDUCTION_PERCENT={reduction:.2f}")
            print("ALL_OBSERVATIONS_EXACT_RECALL=PASS")
            print("SENSITIVE_OPERATIONAL_STATE_INCLUDED=false")
            print("PRODUCTION_LOOP_MODIFIED=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
