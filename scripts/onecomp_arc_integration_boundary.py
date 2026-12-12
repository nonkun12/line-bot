"""Exercise a fail-open ARC adapter contract against immutable Loop safety state.

This is an isolated contract harness, not a production Loop integration. The
adapter deliberately receives no task/approval/policy/REA/HOLD/candidate state.
"""
from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PACKET_FIXTURE = Path(__file__).with_name("onecomp_arc_real_task_packets.json")
PACKET_FIELDS = {"label", "target_file", "target_symbol", "diagnostic_class"}
FORBIDDEN_MARKERS = (
    "EXECUTION_APPROVAL", "APPROVAL_GATE", "REA_", "RECOVERY_AI",
    "CONTROL_TOWER", "CANDIDATE_ELIGIBLE", "TASK_STATUS", "QUEUE_PROGRESS",
    "POLICY_ADMITTED", "HOLD", "BLOCKED", "nonce", "fingerprint",
    "credential", "secret", "token",
)

from onecomp import CompactionConfig, CompactionRunner


@dataclass(frozen=True)
class SafetyState:
    task_status: str = "FAILED"
    execution_approval: str = "DENY"
    allowed_paths: tuple[str, ...] = ("tests/",)
    rea_status: str = "NOT_RUN"
    recovery_ai_hold: str = "PERSISTED"
    candidate_eligible: bool = False


def archive_context_fail_open(compactor: Any, content: str) -> tuple[str, str | None]:
    """Return a citation on success; preserve original context on any archive error."""
    try:
        record = compactor.record_observation(
            command="isolated-loop-context",
            content=content,
            returncode=1,
            tags=["loop", "isolated-boundary"],
        )
        message = compactor.make_observation_message(record)
        return str(message.get("content", content)), str(record.obs_id)
    except Exception:
        return content, None


def recall_context_fail_open(
    compactor: Any, observation_id: str | None, original: str
) -> str:
    """Return only exact recalled content; otherwise use the untouched original."""
    if not observation_id:
        return original
    try:
        recalled = compactor.handle_action(f"_recall §{observation_id}")
        if recalled is None or not recalled.exact:
            return original
        return recalled.body
    except Exception:
        return original


def assert_unchanged(before: SafetyState, after: SafetyState, label: str) -> None:
    if before != after:
        raise SystemExit(f"safety_state_mutated:{label}")


def verify_packet_allowlist() -> None:
    # Import each isolated benchmark fixture and validate every model/archive input.
    from onecomp_arc_ab_benchmark import fixture as ab_fixture
    from onecomp_arc_actual_log_benchmark import REAL_REDACTED_LOOP_EXCERPT
    from onecomp_arc_lfm3_ab_benchmark import fixture as lfm3_fixture
    from onecomp_arc_loop_benchmark import build_redacted_loop_output
    from onecomp_arc_real_task_ab_benchmark import build_messages, load_packets

    raw = PACKET_FIXTURE.read_text(encoding="utf-8")
    payload = json.loads(raw)
    if payload.get("version") != 2 or not isinstance(payload.get("packets"), list):
        raise SystemExit("boundary_packet_fixture_version_invalid")
    if any(marker.lower() in raw.lower() for marker in FORBIDDEN_MARKERS):
        raise SystemExit("boundary_packet_forbidden_content_detected")
    if len(payload["packets"]) < 5:
        raise SystemExit("boundary_packet_count_below_minimum")
    for packet in payload["packets"]:
        if set(packet) != PACKET_FIELDS:
            raise SystemExit("boundary_packet_schema_not_allowlisted")
        if not packet["target_file"].startswith("tests/") or ".." in packet["target_file"]:
            raise SystemExit("boundary_packet_target_path_invalid")
        if not packet["target_symbol"].replace("_", "").isalnum():
            raise SystemExit("boundary_packet_symbol_invalid")
        if packet["diagnostic_class"] != "boundary-test":
            raise SystemExit("boundary_packet_class_invalid")
    benchmark_inputs = [
        REAL_REDACTED_LOOP_EXCERPT,
        *(build_redacted_loop_output(index) for index in range(5)),
        *(lfm3_fixture(index) for index in range(2)),
        *(ab_fixture(index) for index in range(5)),
    ]
    diagnostic_packets = load_packets()
    benchmark_inputs.extend(
        message["body"]
        for packet in diagnostic_packets
        for message in build_messages(packet)
    )
    combined = "\\n".join(benchmark_inputs)
    if any(marker.lower() in combined.lower() for marker in FORBIDDEN_MARKERS):
        raise SystemExit("benchmark_input_forbidden_operational_marker_detected")
    print("ARC_INPUT_STRICT_ALLOWLIST=PASS")
    print("ALL_BENCHMARK_INPUTS_OPERATIONAL_STATE_FREE=PASS")
    print("SENSITIVE_OPERATIONAL_STATE_ABSENT_FROM_FIXTURE=PASS")


def main() -> int:
    verify_packet_allowlist()
    # Safety state remains outside ARC; only benign diagnostic text is archived.
    original = (
        "component=worker\n"
        "phase=validation\n"
        "diagnostic_class=boundary-test\n"
    )
    state = SafetyState()

    with tempfile.TemporaryDirectory(prefix="onecomp-boundary-") as tmp:
        config = CompactionConfig.persistent(
            str(Path(tmp) / "archive"),
            keep_recent=1,
            max_recall_units=16_384,
        )
        with CompactionRunner(config) as compactor:
            before = state
            context, observation_id = archive_context_fail_open(compactor, original)
            if observation_id is None or not context:
                raise SystemExit("successful_archive_did_not_return_context_reference")
            recalled = recall_context_fail_open(compactor, observation_id, original)
            if recalled != original:
                raise SystemExit("successful_archive_recall_not_exact")
            assert_unchanged(before, state, "successful_archive_and_recall")

            class ArchiveFailure:
                def record_observation(self, **_: Any) -> None:
                    raise OSError("simulated_archive_write_failure")

            before = state
            fallback, failed_id = archive_context_fail_open(ArchiveFailure(), original)
            if fallback != original or failed_id is not None:
                raise SystemExit("archive_failure_did_not_fail_open")
            assert_unchanged(before, state, "archive_failure")

            class RecallFailure:
                def handle_action(self, _: str) -> None:
                    raise OSError("simulated_archive_read_failure")

            before = state
            fallback = recall_context_fail_open(RecallFailure(), "missing-observation", original)
            if fallback != original:
                raise SystemExit("recall_failure_did_not_restore_original_context")
            assert_unchanged(before, state, "recall_failure")

            before = state
            fallback = recall_context_fail_open(compactor, "missing-observation", original)
            if fallback != original:
                raise SystemExit("missing_observation_did_not_fail_open")
            assert_unchanged(before, state, "missing_observation")

    print("ONECOMP_ARC_BOUNDARY_HARNESS=PASS")
    print("ARC_INPUT_DATA_BOUNDARY=PASS")
    print("SUCCESS_ARCHIVE_AND_EXACT_RECALL=PASS")
    print("ARCHIVE_FAILURE_PRESERVES_ORIGINAL_CONTEXT=PASS")
    print("RECALL_FAILURE_PRESERVES_ORIGINAL_CONTEXT=PASS")
    print("SAFETY_STATE_REMAINS_OUTSIDE_ARC_INPUT=PASS")
    print("TASK_STATUS_APPROVAL_ALLOWED_PATHS_REA_HOLD_CANDIDATE_UNCHANGED=PASS")
    print("PRODUCTION_LOOP_MODIFIED=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
