"""Same-input A/B timing for ARC preprocessing versus raw context pass-through.

This isolates host-side preprocessing only. It does not call an LLM or claim
end-to-end Loop latency improvement. Both paths receive identical fixtures;
the ARC path includes archive, compact, and exact recall costs.
"""
from __future__ import annotations

import importlib.metadata
import statistics
import sys
import tempfile
import time
from pathlib import Path

from onecomp import CompactionConfig, CompactionRunner

EXPECTED_VERSION = "1.5.0"
ROUNDS = 7
OBSERVATIONS = 5
LINES_PER_OBSERVATION = 180


def fixture(index: int) -> str:
    lines = [
        f"LOOP_AB_FIXTURE={index} source=synthetic-redacted",
        "TASK_STATUS=REVIEW_REQUIRED",
        "EXECUTION_APPROVAL=DENY",
        "ALLOWED_PATHS=tests/",
        "REA_STATUS=NOT_RUN",
        "RECOVERY_AI_HOLD=PERSISTED",
        "CANDIDATE_ELIGIBLE=false",
    ]
    lines.extend(
        f"step={n:04d} component=worker phase=validation result=PASS "
        f"detail=deterministic-redacted-output fixture={index}"
        for n in range(LINES_PER_OBSERVATION)
    )
    lines.extend(("CREDENTIALS=OMITTED", "TOKENS=OMITTED", "SECRETS=OMITTED"))
    return "\n".join(lines) + "\n"


def chars(messages: list[dict]) -> int:
    return sum(len(str(message.get("content", ""))) for message in messages)


def median(values: list[float]) -> float:
    return statistics.median(values)


def main() -> int:
    version = importlib.metadata.version("onecomp")
    if version != EXPECTED_VERSION:
        raise SystemExit(f"unexpected_onecomp_version:{version}")
    if "torch" in sys.modules or "transformers" in sys.modules:
        raise SystemExit("quantization_stack_imported_during_ab_benchmark")

    payloads = [fixture(i) for i in range(OBSERVATIONS)]
    baseline_times: list[float] = []
    arc_times: list[float] = []
    baseline_chars = 0
    compacted_chars = 0
    archive_bytes = 0

    # Alternate order to reduce systematic warm-up/order bias.
    for round_index in range(ROUNDS):
        if round_index % 2 == 0:
            start = time.perf_counter()
            raw_messages = [{"role": "user", "content": payload} for payload in payloads]
            raw_chars = chars(raw_messages)
            baseline_times.append((time.perf_counter() - start) * 1000)
            baseline_chars = raw_chars

            with tempfile.TemporaryDirectory(prefix="onecomp-ab-") as tmp:
                archive = Path(tmp) / "archive"
                config = CompactionConfig.persistent(
                    str(archive),
                    keep_recent=1,
                    inline_max_chars=512,
                    citation_head_chars=96,
                    citation_tail_chars=96,
                    max_recall_units=32_768,
                )
                start = time.perf_counter()
                with CompactionRunner(config) as compactor:
                    records = [
                        compactor.record_observation(
                            command=f"ab-fixture-{i}",
                            content=payload,
                            source_key=f"ab-{round_index}-{i}",
                            returncode=0,
                            tags=["loop", "synthetic", "redacted", "ab"],
                        )
                        for i, payload in enumerate(payloads)
                    ]
                    messages = [compactor.make_observation_message(record) for record in records]
                    compacted = compactor.compact(messages)
                    compacted_chars = chars(compacted)
                    for record, expected in zip(records, payloads, strict=True):
                        recalled = compactor.handle_action(f"_recall §{record.obs_id}")
                        if recalled is None or not recalled.exact or recalled.body != expected:
                            raise SystemExit("ab_benchmark_exact_recall_failed")
                arc_times.append((time.perf_counter() - start) * 1000)
                db_path = archive / "observations.sqlite3"
                if db_path.exists():
                    archive_bytes = max(archive_bytes, db_path.stat().st_size)
        else:
            with tempfile.TemporaryDirectory(prefix="onecomp-ab-") as tmp:
                archive = Path(tmp) / "archive"
                config = CompactionConfig.persistent(
                    str(archive),
                    keep_recent=1,
                    inline_max_chars=512,
                    citation_head_chars=96,
                    citation_tail_chars=96,
                    max_recall_units=32_768,
                )
                start = time.perf_counter()
                with CompactionRunner(config) as compactor:
                    records = [
                        compactor.record_observation(
                            command=f"ab-fixture-{i}",
                            content=payload,
                            source_key=f"ab-{round_index}-{i}",
                            returncode=0,
                            tags=["loop", "synthetic", "redacted", "ab"],
                        )
                        for i, payload in enumerate(payloads)
                    ]
                    messages = [compactor.make_observation_message(record) for record in records]
                    compacted = compactor.compact(messages)
                    compacted_chars = chars(compacted)
                    for record, expected in zip(records, payloads, strict=True):
                        recalled = compactor.handle_action(f"_recall §{record.obs_id}")
                        if recalled is None or not recalled.exact or recalled.body != expected:
                            raise SystemExit("ab_benchmark_exact_recall_failed")
                arc_times.append((time.perf_counter() - start) * 1000)
                db_path = archive / "observations.sqlite3"
                if db_path.exists():
                    archive_bytes = max(archive_bytes, db_path.stat().st_size)

            start = time.perf_counter()
            raw_messages = [{"role": "user", "content": payload} for payload in payloads]
            raw_chars = chars(raw_messages)
            baseline_times.append((time.perf_counter() - start) * 1000)
            baseline_chars = raw_chars

    if compacted_chars >= baseline_chars:
        raise SystemExit("ab_benchmark_no_model_visible_reduction")
    reduction = 100.0 * (baseline_chars - compacted_chars) / baseline_chars
    baseline_ms = median(baseline_times)
    arc_ms = median(arc_times)
    ratio = arc_ms / baseline_ms if baseline_ms > 0 else float("inf")

    print("ONECOMP_ARC_AB_BENCHMARK=PASS")
    print("FIXTURE=identical_synthetic_redacted_loop_observations")
    print(f"ONECOMP_VERSION={version}")
    print(f"ROUNDS={ROUNDS}")
    print(f"OBSERVATIONS_PER_ROUND={OBSERVATIONS}")
    print(f"BASELINE_RAW_CONTEXT_CHARS={baseline_chars}")
    print(f"ARC_COMPACTED_CONTEXT_CHARS={compacted_chars}")
    print(f"MODEL_VISIBLE_REDUCTION_PERCENT={reduction:.2f}")
    print(f"BASELINE_PREPROCESS_MEDIAN_MS={baseline_ms:.3f}")
    print(f"ARC_ARCHIVE_COMPACT_RECALL_MEDIAN_MS={arc_ms:.3f}")
    print(f"ARC_TO_BASELINE_PREPROCESS_RATIO={ratio:.2f}")
    print(f"ARCHIVE_DATABASE_BYTES={archive_bytes}")
    print("EXACT_RECALL_EVERY_ROUND=PASS")
    print("LLM_INFERENCE_INCLUDED=false")
    print("END_TO_END_LOOP_SPEEDUP_CLAIMED=false")
    print("PRODUCTION_LOOP_MODIFIED=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
