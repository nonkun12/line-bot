"""Canonical command, task identity, and Recovery AI state contract.

All dispatch and resume gates import this module rather than carrying their own
regular expressions, task allowlists, or state-transition rules.
"""
from __future__ import annotations

import re
from typing import Any

TASK_ID_PATTERN = r"[a-z0-9][a-z0-9._-]{2,99}"
TASK_ID_RE = re.compile(rf"^{TASK_ID_PATTERN}$")
RUN_ID_PATTERN = r"[1-9][0-9]{0,19}"
SHA_PATTERN = r"[0-9a-f]{40}"

OBSIDIAN_TASK_ID = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
REVIEW_AGENT_EVENTS_TASK_ID = "review-agent-events-task-id-validation-20261229"

REVIEW_APPROVED_TEST_CANDIDATES: tuple[dict[str, Any], ...] = (
    {"issue_number": 2208, "candidate_id": "review-coverage-gap-281166951c", "test_path": "tests/test_recovery_ai.py", "target_function": "utc_now"},
    {"issue_number": 2207, "candidate_id": "review-coverage-gap-c9ae6f4a3e", "test_path": "tests/test_obsidian_mac_bridge.py", "target_function": "main"},
    {"issue_number": 2206, "candidate_id": "review-coverage-gap-90e348f039", "test_path": "tests/test_macos_kanban_obsidian_readiness.py", "target_function": "main"},
    {"issue_number": 2078, "candidate_id": "review-coverage-gap-b355e388aa", "test_path": "tests/test_english_core_image_auto_batch.py", "target_function": "main"},
    {"issue_number": 2358, "candidate_id": "review-coverage-gap-4fe9868f3b", "test_path": "tests/test_universal_app_builder.py", "target_function": "run"},
)


POLICY_ADMITTED_TEST_TASKS: dict[str, dict[str, Any]] = {
    OBSIDIAN_TASK_ID: {
        "policy_version": "test-only-append-v1",
        "allowed_paths": ("tests/test_obsidian.py",),
        "source_path": "core/obsidian.py",
        "source_function": "ObsidianVault.search_notes",
    },
}

COMMAND_PATTERNS = {
    "default_loop": r"/distributed-loop",
    "max_tasks": r"/distributed-loop max_tasks=([1-4])",
    "select_task": rf"/distributed-loop\s+task_id=({TASK_ID_PATTERN})",
    "execute_task": rf"/distributed-loop\s+execute_task_id=({TASK_ID_PATTERN})\s+confirm_execution=true\s+reviewed=true",
    "resume_task": rf"/distributed-loop\s+resume_task_id=({TASK_ID_PATTERN})\s+confirm_cause_fixed=true\s+reviewed=true",
    "request_resume_review": (
        rf"/distributed-loop request_resume_review task_id=({TASK_ID_PATTERN}) "
        rf"failure_run_id=({RUN_ID_PATTERN}) confirm_cause_fixed=true"
    ),
    "confirm_resume_review": (
        rf"/distributed-loop confirm_resume_review task_id=({TASK_ID_PATTERN}) "
        rf"failure_run_id=({RUN_ID_PATTERN}) repair_sha=({SHA_PATTERN}) "
        rf"pytest_run_id=({RUN_ID_PATTERN}) rea_run_id=({RUN_ID_PATTERN}) confirm_cause_fixed=true"
    ),
    "orca_task": rf"/orca-task task_id=({TASK_ID_PATTERN})",
}


def is_valid_task_id(value: object) -> bool:
    return isinstance(value, str) and TASK_ID_RE.fullmatch(value) is not None


def require_task_id(value: object) -> str:
    if not is_valid_task_id(value):
        raise ValueError("invalid task ID")
    return str(value)


def get_policy_admitted_test_task(task_id: object) -> dict[str, Any] | None:
    if not is_valid_task_id(task_id):
        return None
    spec = POLICY_ADMITTED_TEST_TASKS.get(str(task_id))
    if spec is None:
        return None
    return {
        **spec,
        "allowed_paths": list(spec["allowed_paths"]),
    }


def parse_comment_command(body: object) -> dict[str, str] | None:
    """Parse one exact, owner-routed command; malformed/unknown text is not authority."""
    if not isinstance(body, str):
        return None
    for command, pattern in COMMAND_PATTERNS.items():
        match = re.fullmatch(pattern, body)
        if match is None:
            continue
        groups = match.groups()
        if command in {"default_loop"}:
            return {"command": command}
        if command == "max_tasks":
            return {"command": command, "max_tasks": groups[0]}
        if command in {"select_task", "execute_task", "resume_task", "orca_task"}:
            return {"command": command, "task_id": groups[0]}
        if command == "request_resume_review":
            return {"command": command, "task_id": groups[0], "failure_run_id": groups[1]}
        if command == "confirm_resume_review":
            task_id, failure_run_id, repair_sha, pytest_run_id, rea_run_id = groups
            if len({failure_run_id, pytest_run_id, rea_run_id}) != 3:
                return None
            return {
                "command": command,
                "task_id": task_id,
                "failure_run_id": failure_run_id,
                "repair_sha": repair_sha,
                "pytest_run_id": pytest_run_id,
                "rea_run_id": rea_run_id,
            }
    return None


RECOVERY_STATE_CLEAR = "CLEAR"
RECOVERY_STATE_HOLD = "HOLD"
RECOVERY_STATE_RESUME_REVIEW_PENDING = "RESUME_REVIEW_PENDING"

RECOVERY_STATE_TRANSITIONS = {
    RECOVERY_STATE_CLEAR: frozenset({
        RECOVERY_STATE_CLEAR, RECOVERY_STATE_HOLD, RECOVERY_STATE_RESUME_REVIEW_PENDING,
    }),
    RECOVERY_STATE_HOLD: frozenset({
        RECOVERY_STATE_HOLD, RECOVERY_STATE_RESUME_REVIEW_PENDING,
    }),
    RECOVERY_STATE_RESUME_REVIEW_PENDING: frozenset({
        RECOVERY_STATE_RESUME_REVIEW_PENDING, RECOVERY_STATE_CLEAR, RECOVERY_STATE_HOLD,
    }),
}


def recovery_task_state(record: dict[str, Any] | None) -> str:
    """Derive the one canonical Recovery AI state from durable safety fields."""
    if record is None:
        return RECOVERY_STATE_CLEAR
    if not isinstance(record, dict):
        raise ValueError("recovery task state invalid")
    held = record.get("held", False)
    review_pending = record.get("resume_requires_review", False)
    if type(held) is not bool or type(review_pending) is not bool:
        raise ValueError("recovery task state ambiguous")
    if held:
        return RECOVERY_STATE_HOLD
    if review_pending:
        return RECOVERY_STATE_RESUME_REVIEW_PENDING
    return RECOVERY_STATE_CLEAR


def validate_recovery_transition(
    previous: dict[str, Any] | None, updated: dict[str, Any]
) -> tuple[str, str]:
    before = recovery_task_state(previous)
    after = recovery_task_state(updated)
    if after not in RECOVERY_STATE_TRANSITIONS[before]:
        raise ValueError(f"invalid recovery state transition: {before}->{after}")
    return before, after
