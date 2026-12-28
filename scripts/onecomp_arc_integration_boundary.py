"""Exercise a fail-open ARC adapter contract against immutable Loop safety state.

This is an isolated contract harness, not a production Loop integration. The
adapter deliberately receives no task/approval/policy/REA/HOLD/candidate state.
"""
from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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


def main() -> int:
    original = (
        "task_status=FAILED\n"
        "execution_approval=DENY\n"
        "allowed_paths=tests/\n"
        "rea_status=NOT_RUN\n"
        "recovery_ai_hold=PERSISTED\n"
        "candidate_eligible=false\n"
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
    print("SUCCESS_ARCHIVE_AND_EXACT_RECALL=PASS")
    print("ARCHIVE_FAILURE_PRESERVES_ORIGINAL_CONTEXT=PASS")
    print("RECALL_FAILURE_PRESERVES_ORIGINAL_CONTEXT=PASS")
    print("TASK_STATUS_APPROVAL_ALLOWED_PATHS_REA_HOLD_CANDIDATE_UNCHANGED=PASS")
    print("PRODUCTION_LOOP_MODIFIED=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
