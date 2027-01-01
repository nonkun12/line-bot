"""Build a run-local queue by adding a bounded, reviewed task catalog.

This never mutates the tracked queue or durable completion state. Invalid inputs
fail closed; each run adds at most the catalog's explicit cap.
"""
from __future__ import annotations

import argparse
import json
import os
import traceback
import re
from collections import Counter
from pathlib import Path

from scripts.autonomous_task_candidate_contract import TASK_ID, TEST_PATH, validate_task_fields


class RefillBlocked(ValueError):
    """A reviewed resume request rejected by an explicit runtime policy gate."""

    def __init__(self, code: str, task_id: str, reason: str) -> None:
        self.code = code
        self.task_id = task_id
        self.reason = reason
        super().__init__(f"{code} task_id={task_id} reason={reason}")


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"invalid JSON input: {path.name}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"JSON root must be an object: {path.name}")
    return data


def _task_id(task: object) -> str:
    if not isinstance(task, dict):
        raise ValueError("task must be an object")
    task_id = task.get("id")
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        raise ValueError("invalid task ID")
    return task_id


def _validate_task(task: object) -> dict:
    normalized = validate_task_fields(task, instruction_limit=5000, max_paths=10)
    # Exact boolean True is the only affirmative approval value.
    normalized["execution_approved"] = task.get("execution_approved") is True
    return normalized


def _history_priority(history_path: Path | None, registered_ids: set[str]) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
    """Score sanitized feedback for registered task IDs only."""
    counts: dict[str, Counter[str]] = {}
    if history_path is None or not history_path.exists():
        return {}, {}
    try:
        lines = history_path.read_text(encoding="utf-8").splitlines()[-200:]
    except (OSError, UnicodeError):
        return {}, {}
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(row, dict):
            continue
        task_id, kind = row.get("task_id"), row.get("kind")
        if not isinstance(task_id, str) or task_id not in registered_ids:
            continue
        if not isinstance(kind, str) or kind not in {"success", "repair", "failure"}:
            continue
        counts.setdefault(task_id, Counter())[kind] += 1
    details = {task_id: dict(counter) for task_id, counter in counts.items()}
    scores = {task_id: counter.get("failure", 0) * 3 + counter.get("repair", 0) - counter.get("success", 0) for task_id, counter in counts.items()}
    return scores, details


def _deterministic_targets() -> dict[str, str] | None:
    """Load the runtime's deterministic target allowlist; fail closed on import errors."""
    try:
        from core.line_development_runtime import _DETERMINISTIC_AUTONOMOUS_TASK_TARGETS
        from scripts.autonomous_task_target_allowlist import TEST_ONLY_TASK_TARGETS
        targets = dict(_DETERMINISTIC_AUTONOMOUS_TASK_TARGETS)
        for task_id, path in TEST_ONLY_TASK_TARGETS.items():
            existing = targets.get(task_id)
            if existing is not None and existing != path:
                return None
            targets[task_id] = path
        return targets
    except Exception:
        return None



def _is_model_free_task(task: dict, deterministic_targets: dict[str, str] | None) -> bool:
    """Only exact runtime allowlist ID/target matches can enter a no-model queue."""
    task_id = task["id"]
    if deterministic_targets is None:
        return False
    paths = task["allowed_paths"]
    return len(paths) == 1 and deterministic_targets.get(task_id) == paths[0]


def _runner_local_lfm3_available() -> bool:
    """Permit model-required catalog tasks only on the verified runner-local LFM3 lane."""
    return (
        os.environ.get("RSI_MODEL_PROVIDER", "").strip().lower() == "ollama"
        and os.environ.get("AUTONOMOUS_RUN_SOURCE", "").strip().lower() == "distributed-loop"
        and os.environ.get("RSI_LOCAL_TASK_MODEL_NAME", "").strip() == "lfm3:1.7b-qad-q4_0"
        and os.environ.get("RSI_LOCAL_MODEL_BASE_URL", "").strip() == "http://127.0.0.1:11434"
        and os.environ.get("RSI_LOCAL_MODEL_PROTOCOL", "").strip().lower() == "ollama"
        and os.environ.get("LOCAL_MODEL_INFERENCE_VERIFIED", "").strip().lower() == "true"
    )


def _runner_local_litert_lm_available() -> bool:
    """Permit model-required tasks only on the exact verified free local Gemma 4 E2B lane."""
    provider = (
        os.environ.get("RSI_MODEL_PROVIDER")
        or os.environ.get("LOCAL_MODEL_PROVIDER", "")
    ).strip().lower()
    return (
        provider == "litert-lm"
        and os.environ.get("AUTONOMOUS_RUN_SOURCE", "").strip().lower() == "distributed-loop"
        and os.environ.get("RSI_LOCAL_TASK_MODEL_NAME", "").strip() == "gemma4-e2b"
        and os.environ.get("RSI_LOCAL_MODEL_NAME", "").strip() == "gemma4-e2b"
        and os.environ.get("RSI_LOCAL_MODEL_BASE_URL", "").strip() == "http://127.0.0.1:9379/v1"
        and os.environ.get("RSI_LOCAL_MODEL_PROTOCOL", "").strip().lower() == "openai-compatible"
        and os.environ.get("LOCAL_MODEL_PROVIDER", "").strip().lower() == "litert-lm"
        and os.environ.get("LOCAL_MODEL_INFERENCE_VERIFIED", "").strip().lower() == "true"
        and os.environ.get("FREE_ONLY_BILLING_GUARD_CONFIRMED", "").strip().lower() == "true"
    )


def _is_executable_task(task: dict, deterministic_targets: dict[str, str] | None) -> bool:
    return (
        _is_model_free_task(task, deterministic_targets)
        or _runner_local_lfm3_available()
        or _runner_local_litert_lm_available()
    )



def build_queue(queue_path: Path, catalog_path: Path, completed_path: Path, output_path: Path, history_path: Path | None = None, selected_task_id: str | None = None, resume_task_id: str | None = None, max_tasks_override: int | None = None) -> dict:
    if selected_task_id is not None and (not isinstance(selected_task_id, str) or not TASK_ID.fullmatch(selected_task_id)):
        raise ValueError("invalid selected task ID")
    if resume_task_id is not None and (not isinstance(resume_task_id, str) or not TASK_ID.fullmatch(resume_task_id)):
        raise ValueError("invalid resume task ID")
    if selected_task_id and resume_task_id:
        raise ValueError("selected task and resume task cannot be combined")
    queue = read_json(queue_path)
    catalog = read_json(catalog_path)
    state = read_json(completed_path)
    existing = queue.get("tasks")
    candidates = catalog.get("tasks")
    completed = state.get("completed", [])
    cap = catalog.get("max_additions_per_run")
    configured_max_tasks = queue.get("max_tasks_per_run", 4)
    max_tasks = configured_max_tasks if max_tasks_override is None else max_tasks_override
    if not isinstance(existing, list) or not isinstance(candidates, list):
        raise ValueError("queue and catalog tasks must be lists")
    if not isinstance(completed, list) or not all(isinstance(x, str) and x for x in completed):
        raise ValueError("completed state must be a string list")
    no_change_review = state.get("no_change_review", [])
    if (not isinstance(no_change_review, list)
            or not all(isinstance(x, str) and TASK_ID.fullmatch(x) for x in no_change_review)
            or len(no_change_review) != len(set(no_change_review))):
        raise ValueError("no_change_review state must be a unique task ID list")
    if not isinstance(cap, int) or isinstance(cap, bool) or not 1 <= cap <= 4:
        raise ValueError("catalog cap must be between 1 and 4")
    if not isinstance(configured_max_tasks, int) or isinstance(configured_max_tasks, bool) or not 1 <= configured_max_tasks <= 4:
        raise ValueError("max_tasks_per_run must be an integer between 1 and 4")
    if not isinstance(max_tasks, int) or isinstance(max_tasks, bool) or not 1 <= max_tasks <= 4:
        raise ValueError("effective max_tasks_per_run must be an integer between 1 and 4")

    normalized_existing = []
    original_ids: set[str] = set()
    for raw_task in existing:
        task = _validate_task(raw_task)
        if task["id"] in original_ids:
            raise ValueError("duplicate task ID in existing queue")
        original_ids.add(task["id"])
        normalized_existing.append(task)

    normalized_catalog = []
    catalog_ids: set[str] = set()
    for raw_task in candidates:
        task = _validate_task(raw_task)
        if task["id"] in catalog_ids:
            raise ValueError("duplicate catalog task ID")
        catalog_ids.add(task["id"])
        normalized_catalog.append(task)

    if "recovery_ai" not in state:
        raise ValueError("Recovery AI state is missing")
    recovery = state["recovery_ai"]
    if (not isinstance(recovery, dict)
            or type(recovery.get("schema_version")) is not int
            or recovery.get("schema_version") != 1
            or not isinstance(recovery.get("tasks"), dict)
            or "checkpoint" not in recovery):
        raise ValueError("Recovery AI state is invalid")
    recovery_tasks = recovery["tasks"]
    held_ids = set()
    review_required_ids = set()
    for task_id, recovery_task in recovery_tasks.items():
        if not isinstance(task_id, str) or not isinstance(recovery_task, dict):
            raise ValueError("invalid Recovery AI task state")
        held = recovery_task.get("held", False)
        review_required = recovery_task.get("resume_requires_review", False)
        if not isinstance(held, bool):
            raise ValueError("invalid Recovery AI held flag")
        if not isinstance(review_required, bool):
            raise ValueError("invalid Recovery AI resume review flag")
        if held:
            held_ids.add(task_id)
        if review_required:
            review_required_ids.add(task_id)

    goal = state.get("goal_autopilot")
    goal_blocked_ids = set()
    if goal is not None:
        if not isinstance(goal, dict) or not isinstance(goal.get("tasks"), list):
            raise ValueError("GoalAutopilot state is invalid")
        goal_task_ids: set[str] = set()
        for goal_task in goal["tasks"]:
            if not isinstance(goal_task, dict):
                raise ValueError("invalid GoalAutopilot task state")
            task_id, status = goal_task.get("task_id"), goal_task.get("status")
            if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
                raise ValueError("invalid GoalAutopilot task ID")
            if status not in {"PENDING", "IN_PROGRESS", "COMPLETED", "FAILED", "HELD"}:
                raise ValueError("invalid GoalAutopilot task status")
            if task_id in goal_task_ids:
                raise ValueError("duplicate GoalAutopilot task ID")
            goal_task_ids.add(task_id)
            if status in {"IN_PROGRESS", "COMPLETED", "FAILED", "HELD"}:
                goal_blocked_ids.add(task_id)

    completed_ids = set(completed)
    no_change_review_ids = set(no_change_review)
    deterministic_targets = _deterministic_targets()
    if resume_task_id:
        goal_matches = [
            item for item in (goal.get("tasks", []) if isinstance(goal, dict) else [])
            if isinstance(item, dict) and item.get("task_id") == resume_task_id
        ]
        recovery_item = recovery_tasks.get(resume_task_id)
        registered_item = next((item for item in normalized_catalog if item["id"] == resume_task_id), None)
        recovery_resume_valid = (
            isinstance(recovery_item, dict)
            and recovery_item.get("held") is False
            and recovery_item.get("resume_requires_review") is False
            and isinstance(recovery_item.get("resumed_at"), str)
            and bool(recovery_item.get("resumed_at"))
            and isinstance(recovery_item.get("resume_reviewed_at"), str)
            and bool(recovery_item.get("resume_reviewed_at"))
        )
        # Some durable states have no GoalAutopilot ledger at all. In that
        # schema, a reviewed Recovery-AI-held task may resume from the exact
        # approved catalog entry. If a GoalAutopilot ledger exists, require its
        # exact HELD/authorized task record; never infer a missing record.
        recovery_review_evidence_valid = (
            isinstance(recovery_item, dict)
            and recovery_item.get("resume_reviewed_evidence_status") == "VERIFIED"
            and isinstance(recovery_item.get("resume_reviewed_repair_sha"), str)
            and re.fullmatch(r"[0-9a-f]{40}", recovery_item["resume_reviewed_repair_sha"])
            and type(recovery_item.get("resume_reviewed_failure_run_id")) is int
            and recovery_item["resume_reviewed_failure_run_id"] > 0
            and type(recovery_item.get("resume_reviewed_pytest_run_id")) is int
            and recovery_item["resume_reviewed_pytest_run_id"] > 0
            and type(recovery_item.get("resume_reviewed_rea_run_id")) is int
            and recovery_item["resume_reviewed_rea_run_id"] > 0
        )
        goal_resume_valid = False
        if registered_item is not None:
            goal_resume_valid = (
                goal is None
                or (not goal_matches and recovery_review_evidence_valid)
                or (
                    len(goal_matches) == 1
                    and goal_matches[0].get("status") in {"HELD", "PENDING"}
                    and goal_matches[0].get("execution_authorized") is True
                    and goal_matches[0].get("instruction") == registered_item.get("instruction")
                    and goal_matches[0].get("allowed_paths") == registered_item.get("allowed_paths")
                    and (
                        goal_matches[0].get("status") == "HELD"
                        or recovery_review_evidence_valid
                    )
                )
            )
        resume_blockers = []
        if registered_item is None:
            resume_blockers.append("catalog_task_missing")
        elif registered_item.get("execution_approved") is not True:
            resume_blockers.append("catalog_execution_not_approved")
        if not isinstance(recovery_item, dict):
            resume_blockers.append("recovery_task_missing")
        else:
            if recovery_item.get("held") is not False:
                resume_blockers.append("recovery_task_still_held")
            if recovery_item.get("resume_requires_review") is not False:
                resume_blockers.append("resume_review_pending")
            if not isinstance(recovery_item.get("resumed_at"), str) or not recovery_item.get("resumed_at"):
                resume_blockers.append("resume_timestamp_missing")
            if not isinstance(recovery_item.get("resume_reviewed_at"), str) or not recovery_item.get("resume_reviewed_at"):
                resume_blockers.append("review_timestamp_missing")
        if registered_item is not None and not goal_resume_valid:
            if goal is None:
                resume_blockers.append("goal_ledger_missing")
            elif len(goal_matches) > 1:
                resume_blockers.append("goal_task_duplicate")
            elif not goal_matches:
                resume_blockers.append(
                    "goal_pending_requires_verified_recovery_evidence"
                    if recovery_review_evidence_valid is False
                    else "goal_task_record_missing"
                )
            else:
                goal_item = goal_matches[0]
                if goal_item.get("status") not in {"HELD", "PENDING"}:
                    resume_blockers.append("goal_task_status_not_resumable")
                if goal_item.get("execution_authorized") is not True:
                    resume_blockers.append("goal_execution_not_authorized")
                if goal_item.get("instruction") != registered_item.get("instruction"):
                    resume_blockers.append("goal_instruction_mismatch")
                if goal_item.get("allowed_paths") != registered_item.get("allowed_paths"):
                    resume_blockers.append("goal_allowed_paths_mismatch")
                if goal_item.get("status") == "PENDING" and not recovery_review_evidence_valid:
                    resume_blockers.append("goal_pending_requires_verified_recovery_evidence")
        if resume_blockers:
            # Diagnostics identify failed predicates only; they never relax any gate.
            raise ValueError(
                f"resume task blocked: task_id={resume_task_id} missing={','.join(sorted(set(resume_blockers)))}"
            )
        # A completed human review is not a substitute for a deterministic
        # execution plan. Report this separately so REA can classify it without
        # weakening the allowlist or repeatedly treating it as an opaque error.
        if (registered_item is not None
                and registered_item.get("execution_approved") is True
                and recovery_resume_valid
                and goal_resume_valid
                and not _is_model_free_task(registered_item, deterministic_targets)):
            code = (
                "DETERMINISTIC_CLASSIFIER_UNAVAILABLE"
                if deterministic_targets is None
                else "MODEL_REQUIRED"
            )
            reason = (
                "deterministic_classifier_unavailable"
                if deterministic_targets is None
                else "no_exact_deterministic_target"
            )
            raise RefillBlocked(code, resume_task_id, reason)
        # This exception is scoped to one explicitly reviewed task only.
        goal_blocked_ids.discard(resume_task_id)
    # Recovery AI and GoalAutopilot maintain separate durable safety state.
    # Respect both: a task held by either system must never be reintroduced
    # from the catalog until an explicit, reviewed recovery changes that state.
    ineligible_ids = held_ids | review_required_ids | completed_ids | goal_blocked_ids | no_change_review_ids
    if (selected_task_id
            and selected_task_id in no_change_review_ids
            and selected_task_id not in (held_ids | review_required_ids | completed_ids | goal_blocked_ids)):
        # Explicit selection may retry NO_CHANGE only; all independent safety blocks remain authoritative.
        ineligible_ids.discard(selected_task_id)
    if resume_task_id:
        ineligible_ids.discard(resume_task_id)
    # The version-controlled catalog is the sole approval authority. Runtime
    # queue files intentionally omit approval metadata, so reconcile each
    # existing entry by ID and exact definition against the catalog on every run.
    catalog_by_id = {task["id"]: task for task in normalized_catalog}
    eligible_existing = []
    skipped_unapproved_ids = []
    skipped_definition_mismatch_ids = []
    for task in normalized_existing:
        trusted = catalog_by_id.get(task["id"])
        same_definition = trusted is not None and all(
            task[key] == trusted[key] for key in ("id", "instruction", "allowed_paths")
        )
        if not same_definition:
            if task.get("execution_approved") is not True:
                skipped_unapproved_ids.append(task["id"])
            else:
                skipped_definition_mismatch_ids.append(task["id"])
        elif trusted.get("execution_approved") is not True:
            skipped_unapproved_ids.append(task["id"])
        elif task["id"] not in ineligible_ids:
            eligible_existing.append(trusted)
    skipped_unapproved_ids = sorted(skipped_unapproved_ids)
    skipped_definition_mismatch_ids = sorted(skipped_definition_mismatch_ids)
    skipped_held_ids = sorted(original_ids.intersection(held_ids))
    skipped_review_ids = sorted(original_ids.intersection(review_required_ids))
    skipped_completed_ids = sorted(original_ids.intersection(completed_ids))
    skipped_goal_blocked_ids = sorted(original_ids.intersection(goal_blocked_ids))
    skipped_model_free_existing = sorted(
        task["id"] for task in normalized_existing
        if task["execution_approved"] and not _is_executable_task(task, deterministic_targets)
    )
    eligible_existing = [
        task for task in eligible_existing
        if _is_executable_task(task, deterministic_targets)
    ]
    priority_scores, history_counts = _history_priority(history_path, catalog_ids)
    eligible_additions = [
        task for task in normalized_catalog
        if task["id"] not in original_ids
        and task["id"] not in completed_ids
        and task["id"] not in ineligible_ids
        and task["execution_approved"]
        and _is_executable_task(task, deterministic_targets)
    ]
    # Stable sort: recurring failures first; ties preserve reviewed catalog order.
    catalog_order = {task["id"]: index for index, task in enumerate(normalized_catalog)}
    eligible_additions.sort(key=lambda task: (-priority_scores.get(task["id"], 0), catalog_order[task["id"]]))
    if resume_task_id is not None:
        selected = catalog_by_id.get(resume_task_id)
        if selected is None or selected.get("execution_approved") is not True:
            raise ValueError("resume task is not explicitly approved in the catalog")
        eligible_existing = [task for task in eligible_existing if task["id"] == resume_task_id]
        eligible_additions = [task for task in eligible_additions if task["id"] == resume_task_id]
        if len(eligible_existing) + len(eligible_additions) != 1:
            raise ValueError("resume task is blocked, completed, ineligible, or unavailable")
    if selected_task_id is not None:
        selected = catalog_by_id.get(selected_task_id)
        if selected is None or selected.get("execution_approved") is not True:
            raise ValueError("selected task is not explicitly approved in the catalog")
        eligible_existing = [task for task in eligible_existing if task["id"] == selected_task_id]
        eligible_additions = [task for task in eligible_additions if task["id"] == selected_task_id]
        if len(eligible_existing) + len(eligible_additions) != 1:
            if selected_task_id in held_ids:
                recovery_item = recovery_tasks.get(selected_task_id, {})
                hold_reason = recovery_item.get("hold_reason")
                if not isinstance(hold_reason, str) or not re.fullmatch(r"[a-z0-9_]{1,80}", hold_reason):
                    hold_reason = "recovery_ai_hold"
                raise RefillBlocked("RECOVERY_AI_HOLD", selected_task_id, hold_reason)
            if selected_task_id in review_required_ids:
                raise RefillBlocked("RECOVERY_AI_REVIEW_REQUIRED", selected_task_id, "review_required")
            if selected_task_id in completed_ids:
                raise RefillBlocked("TASK_ALREADY_COMPLETED", selected_task_id, "completed")
            if selected_task_id in goal_blocked_ids:
                raise RefillBlocked("GOAL_AUTOPILOT_BLOCKED", selected_task_id, "goal_autopilot_block")
            raise ValueError("selected task is blocked, completed, ineligible, or unavailable")
    # Enforce the run-level limit before adding new work. Existing approved
    # tasks retain priority; catalog additions may only consume remaining slots.
    retained_existing = eligible_existing[:max_tasks]
    skipped_limit_ids = [task["id"] for task in eligible_existing[max_tasks:]]
    remaining_capacity = max_tasks - len(retained_existing)
    eligible_additions_for_run = eligible_additions[:remaining_capacity]
    additions = eligible_additions_for_run[:cap]
    skipped_limit_ids.extend(task["id"] for task in eligible_additions[remaining_capacity:])
    # Preserve the stable runtime task schema; approval metadata is catalog-only.
    final_tasks = [
        {"id": task["id"], "instruction": task["instruction"], "allowed_paths": task["allowed_paths"]}
        for task in retained_existing + additions
    ]
    output = {"version": 1, "max_tasks_per_run": max_tasks, "tasks": final_tasks}
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    catalog_ids_set = {task["id"] for task in normalized_catalog}
    skipped_catalog_held_ids = sorted(catalog_ids_set.intersection(held_ids))
    skipped_catalog_review_ids = sorted(catalog_ids_set.intersection(review_required_ids))
    skipped_catalog_completed_ids = sorted(catalog_ids_set.intersection(completed_ids))
    skipped_catalog_goal_blocked_ids = sorted(catalog_ids_set.intersection(goal_blocked_ids))
    skipped_catalog_already_queued_ids = sorted(catalog_ids_set.intersection(original_ids))
    execution_approved_catalog_ids = {
        task["id"] for task in normalized_catalog if task["execution_approved"] is True
    }
    skipped_catalog_unapproved_ids = sorted(catalog_ids_set - execution_approved_catalog_ids)
    skipped_catalog_model_required_ids = sorted(
        task["id"] for task in normalized_catalog
        if task["execution_approved"] and not _is_executable_task(task, deterministic_targets)
    )
    eligible_catalog_ids = sorted(
        catalog_ids_set
        - original_ids
        - completed_ids
        - no_change_review_ids
        - held_ids
        - review_required_ids
        - goal_blocked_ids
        - (catalog_ids_set - execution_approved_catalog_ids)
        - set(skipped_catalog_model_required_ids)
    )
    return {
        # Keep the original input-count field stable for existing consumers.
        "existing": len(existing),
        "retained_existing": len(retained_existing),
        "skipped_limit_ids": skipped_limit_ids,
        "skipped_held_ids": skipped_held_ids,
        "skipped_unapproved_ids": skipped_unapproved_ids,
        "skipped_model_free_existing_ids": skipped_model_free_existing,
        "skipped_definition_mismatch_ids": sorted(skipped_definition_mismatch_ids),
        "skipped_review_ids": skipped_review_ids,
        "skipped_completed_ids": skipped_completed_ids,
        "skipped_goal_blocked_ids": skipped_goal_blocked_ids,
        # Explain catalog exhaustion separately from the legacy queue fields.
        "skipped_catalog_held_ids": skipped_catalog_held_ids,
        "skipped_catalog_review_ids": skipped_catalog_review_ids,
        "skipped_catalog_completed_ids": skipped_catalog_completed_ids,
        "skipped_catalog_goal_blocked_ids": skipped_catalog_goal_blocked_ids,
        "skipped_catalog_unapproved_ids": skipped_catalog_unapproved_ids,
        "skipped_catalog_model_required_ids": skipped_catalog_model_required_ids,
        "deterministic_classifier_available": deterministic_targets is not None,
        "skipped_catalog_already_queued_ids": skipped_catalog_already_queued_ids,
        "eligible_catalog_count": len(eligible_catalog_ids),
        "eligible_catalog_ids": eligible_catalog_ids,
        "exhaustion_reason": "no_eligible_catalog_tasks" if not eligible_catalog_ids else None,
        # Emit an explicit queue lifecycle outcome for Actions logs and artifacts.
        # An empty queue is a controlled wait condition, never a synthetic task.
        "queue_state": "READY" if final_tasks else "EXHAUSTED",
        "next_task_id": final_tasks[0]["id"] if final_tasks else None,
        "wait_reason": None if final_tasks else "no_eligible_catalog_tasks",
        "added": len(additions),
        "total": len(final_tasks),
        "added_ids": [t["id"] for t in additions],
        "feedback_priority_scores": {task["id"]: priority_scores.get(task["id"], 0) for task in additions},
        "feedback_signal_counts": {task["id"]: history_counts.get(task["id"], {}) for task in additions},
        "feedback_policy": "failure*3+repair-success; registered catalog IDs only",
        "selected_task_id": selected_task_id,
        "resume_task_id": resume_task_id,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--completed-state", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--history", type=Path, default=None)
    parser.add_argument("--task-id", default=None)
    parser.add_argument("--resume-task-id", default=None)
    parser.add_argument("--max-tasks", type=int, default=None)
    args = parser.parse_args()
    try:
        result = build_queue(
            args.queue, args.catalog, args.completed_state, args.output,
            args.history, args.task_id, args.resume_task_id, args.max_tasks,
        )
    except RefillBlocked as exc:
        print(f"REFILL_BLOCKED: code={exc.code} task_id={exc.task_id} reason={exc.reason}")
        return 2
    except (ValueError, OSError) as exc:
        frames = [
            {
                "file": Path(frame.filename).name[:80],
                "line": int(frame.lineno),
                "function": str(frame.name)[:80],
            }
            for frame in traceback.extract_tb(exc.__traceback__)[-5:]
        ]
        print(json.dumps({
            "status": "BLOCKED",
            "exception_class": type(exc).__name__,
            "exception_frames": frames,
            "raw_error_included": False,
        }, ensure_ascii=False, sort_keys=True))
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
