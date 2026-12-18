"""Measure ARC model-visible compaction on synthetic, redacted Loop-shaped logs.

This is an isolated benchmark fixture, not captured production task output.
Run only in the dedicated OneComp ARC environment.
"""
from __future__ import annotations

import importlib.metadata
import json
import sys
import tempfile
from pathlib import Path

from onecomp import CompactionConfig, CompactionRunner

EXPECTED_VERSION = "1.5.0"
OBSERVATION_COUNT = 5
LINES_PER_OBSERVATION = 180


def build_redacted_loop_output(index: int) -> str:
    """Build deterministic pytest/worker/git-style output with no real secrets."""
    lines = [
        f"LOOP_BENCHMARK fixture={index} source=synthetic-redacted",
        "COMPONENT=worker",
        "PHASE=validation",
        "DIAGNOSTIC_CLASS=boundary-test",
        "TARGET_AREA=tests",
    ]
    for line_no in range(LINES_PER_OBSERVATION):
        lines.append(
            f"step={line_no:04d} component=worker phase=validation "
            f"result=PASS fixture={index} detail=deterministic-redacted-output"
        )
    lines.extend(
        [
            "SUMMARY: fixture completed; no repository state was changed",
            "DETAIL=deterministic synthetic diagnostic fixture",
        ]
    )
    return "\n".join(lines) + "\n"


def message_chars(messages: list[dict]) -> int:
    return sum(
        len(str(message.get("content", "")))
        for message in messages
    )


def main() -> int:
    version = importlib.metadata.version("onecomp")
    if version != EXPECTED_VERSION:
        raise SystemExit(f"unexpected_onecomp_version:{version}")
    if "torch" in sys.modules or "transformers" in sys.modules:
        raise SystemExit("quantization_stack_imported_during_arc_benchmark")

    payloads = [build_redacted_loop_output(i) for i in range(OBSERVATION_COUNT)]
    forbidden = ("EXECUTION_APPROVAL", "REA_", "RECOVERY_AI", "CONTROL_TOWER",
                  "TASK_STATUS", "CANDIDATE_ELIGIBLE", "HOLD", "BLOCKED",
                  "NO_CHANGE", "credential", "secret", "token", "ghp_", "sk-", "bearer ")
    if any(marker.lower() in "\n".join(payloads).lower() for marker in forbidden):
        raise SystemExit("benchmark_fixture_contains_forbidden_operational_marker")

    with tempfile.TemporaryDirectory(prefix="onecomp-loop-benchmark-") as tmp:
        config = CompactionConfig.persistent(
            str(Path(tmp) / "archive"),
            keep_recent=1,
            inline_max_chars=512,
            citation_head_chars=96,
            citation_tail_chars=96,
            max_recall_units=32_768,
        )
        with CompactionRunner(config) as compactor:
            records = []
            messages = []
            for index, payload in enumerate(payloads):
                record = compactor.record_observation(
                    command=f"redacted-loop-fixture-{index}",
                    content=payload,
                    source_key=f"loop-benchmark-{index}",
                    returncode=0,
                    tags=["loop", "synthetic", "redacted", "benchmark"],
                )
                records.append(record)
                messages.append(compactor.make_observation_message(record))

            before_chars = message_chars(messages)
            compacted = compactor.compact(messages)
            after_chars = message_chars(compacted)
            if after_chars >= before_chars:
                raise SystemExit("arc_benchmark_no_model_visible_reduction")

            for record, original in zip(records, payloads, strict=True):
                response = compactor.handle_action(f"_recall §{record.obs_id}")
                if response is None or not response.exact or response.body != original:
                    raise SystemExit("arc_benchmark_exact_recall_failed")

            reduction_pct = 100.0 * (before_chars - after_chars) / before_chars
            if reduction_pct < 50.0:
                raise SystemExit(f"arc_benchmark_reduction_below_50pct:{reduction_pct:.2f}")

            print("ONECOMP_LOOP_BENCHMARK=PASS")
            print("FIXTURE=synthetic_redacted_loop_shaped_output")
            print(f"ONECOMP_VERSION={version}")
            print(f"OBSERVATIONS={len(records)}")
            print(f"ORIGINAL_MODEL_VISIBLE_CHARS={before_chars}")
            print(f"COMPACTED_MODEL_VISIBLE_CHARS={after_chars}")
            print(f"MODEL_VISIBLE_REDUCTION_PERCENT={reduction_pct:.2f}")
            print("ALL_OBSERVATIONS_EXACT_RECALL=PASS")
            print("PRODUCTION_LOOP_MODIFIED=false")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
