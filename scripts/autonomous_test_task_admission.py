"""Fail-closed, run-local policy admission for one verified test-only task.

The policy never edits the tracked catalog, durable state, or queue. It admits
at most one analyzer candidate per cycle into temporary runtime inputs, and
only after revalidating its source/test fingerprint and exact allowlisted path.
"""
from __future__ import annotations

import argparse
import ast
import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from scripts.autonomous_task_refill import _validate_task, read_json
from scripts.autonomous_task_target_allowlist import TARGETS
from scripts.catalog_exhaustion_analyzer import (
    _called_symbols,
    _covered_cli_entrypoints,
    _public_functions,
)

POLICY_VERSION = "test-only-append-v1"
TASK_ID = re.compile(r"^review-coverage-gap-[a-f0-9]{10}$")
FUNCTION = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
FINGERPRINT = re.compile(r"^[a-f0-9]{64}$")

# One owner-reviewed task may be re-admitted once after its explicit resume
# review. This exception is intentionally pinned to the exact task identity.
REVIEWED_REENTRY_TASK_ID = "review-coverage-gap-14d64a3a45"
REVIEWED_REENTRY_REPAIR_SHA = "c1a5a83cf631e2d2065342fbb1815cfbf910507d"
REVIEWED_REENTRY_FAILURE_RUN_ID = 48227906614
REVIEWED_REENTRY_PYTEST_RUN_ID = 48249557525
REVIEWED_REENTRY_REA_RUN_ID = 48249891484


def _is_reviewed_reentry(task_id: str, record: object) -> bool:
    if task_id != REVIEWED_REENTRY_TASK_ID or not isinstance(record, dict):
        return False
    if (
        record.get("held") is not False
        or record.get("resume_requires_review") is not False
        or type(record.get("consecutive_failures")) is not int
        or record.get("consecutive_failures") != 0
        or type(record.get("same_fingerprint_attempts")) is not int
        or record.get("same_fingerprint_attempts") != 1
        or record.get("hold_category") != "invalid_task"
        or record.get("hold_reason") != "non_repairable_failure"
        or record.get("last_decision_action") != "HOLD"
        or record.get("last_decision_reason") != "non_repairable_failure"
        or record.get("resume_reviewed_evidence_status") != "VERIFIED"
        or record.get("resume_reviewed_repair_sha") != REVIEWED_REENTRY_REPAIR_SHA
        or type(record.get("resume_reviewed_failure_run_id")) is not int
        or record.get("resume_reviewed_failure_run_id") != REVIEWED_REENTRY_FAILURE_RUN_ID
        or type(record.get("resume_reviewed_pytest_run_id")) is not int
        or record.get("resume_reviewed_pytest_run_id") != REVIEWED_REENTRY_PYTEST_RUN_ID
        or type(record.get("resume_reviewed_rea_run_id")) is not int
        or record.get("resume_reviewed_rea_run_id") != REVIEWED_REENTRY_REA_RUN_ID
    ):
        return False
    fingerprints = record.get("fingerprints")
    last_fingerprint = record.get("last_fingerprint")
    if (
        not isinstance(fingerprints, list)
        or not fingerprints
        or not all(isinstance(item, str) and FINGERPRINT.fullmatch(item) for item in fingerprints)
        or not isinstance(last_fingerprint, str)
        or not FINGERPRINT.fullmatch(last_fingerprint)
        or last_fingerprint not in fingerprints
    ):
        return False

    def _timestamp(name: str) -> dt.datetime | None:
        value = record.get(name)
        if not isinstance(value, str) or not value:
            return None
        try:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else None

    resumed_at = _timestamp("resumed_at")
    reviewed_at = _timestamp("resume_reviewed_at")
    updated_at = _timestamp("updated_at")
    return bool(
        resumed_at
        and reviewed_at
        and updated_at
        and reviewed_at >= resumed_at
        and reviewed_at >= updated_at
    )


OWNER_REVIEWED_REENTRY_TASK_ID = "review-coverage-gap-f421571328"
OWNER_REVIEWED_REENTRY_CANDIDATE_BRANCH = "rea-candidate/53218147290"
OWNER_REVIEWED_REENTRY_CANDIDATE_SHA = "a0636a6c205e751f3e64ffd9788469f83bdc0538"
OWNER_REVIEWED_REENTRY_VERIFICATION_RUN_ID = 53218384116


def _is_owner_reviewed_verified_reentry(task_id: str, record: object) -> bool:
    """Allow only the exact owner-reviewed task with its preserved independent REA receipt."""
    if task_id != OWNER_REVIEWED_REENTRY_TASK_ID or not isinstance(record, dict):
        return False
    verification = record.get("independent_verification")
    if (
        record.get("held") is not False
        or record.get("resume_requires_review") is not False
        or record.get("review_state") != "OWNER_REVIEWED"
        or record.get("last_category") != "invalid_evidence"
        or record.get("hold_category") != "invalid_evidence"
        or record.get("hold_reason") != "non_repairable_failure"
        or record.get("last_decision_action") != "HOLD"
        or record.get("last_decision_reason") != "non_repairable_failure"
        or type(record.get("consecutive_failures")) is not int
        or record.get("consecutive_failures") != 0
        or type(record.get("same_fingerprint_attempts")) is not int
        or record.get("same_fingerprint_attempts") != 3
        or not isinstance(verification, dict)
        or verification.get("status") != "VERIFIED_PENDING_REVIEW"
        or verification.get("candidate_branch") != OWNER_REVIEWED_REENTRY_CANDIDATE_BRANCH
        or verification.get("candidate_sha") != OWNER_REVIEWED_REENTRY_CANDIDATE_SHA
        or type(verification.get("verification_run_id")) is not int
        or verification.get("verification_run_id") != OWNER_REVIEWED_REENTRY_VERIFICATION_RUN_ID
        or any(verification.get(key) is not False for key in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized",
            "recovery_ai_resume_authorized", "merge_deploy_authorized",
        ))
    ):
        return False
    fingerprint = record.get("last_fingerprint")
    fingerprints = record.get("fingerprints")
    if (
        not isinstance(fingerprint, str)
        or not FINGERPRINT.fullmatch(fingerprint)
        or not isinstance(fingerprints, list)
        or len(fingerprints) != 3
        or fingerprints != [fingerprint, fingerprint, fingerprint]
    ):
        return False

    def timestamp(name: str) -> dt.datetime | None:
        value = record.get(name)
        if not isinstance(value, str) or not value:
            return None
        try:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else None

    resumed = timestamp("resumed_at")
    reviewed = timestamp("resume_reviewed_at")
    updated = timestamp("updated_at")
    return bool(resumed and reviewed and updated and reviewed >= resumed and reviewed >= updated)


def _safe_repo_file(root: Path, relative: str) -> Path:
    candidate = root / relative
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("candidate_path_contains_symlink")
    resolved_root = root.resolve()
    resolved = candidate.resolve(strict=True)
    try:
        resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError("candidate_path_escapes_repository") from exc
    if not resolved.is_file():
        raise ValueError("candidate_path_not_file")
    return resolved


def _imports_source_function(tree: ast.Module, source_path: str, source_function: str) -> bool:
    """Require an explicit import of the paired source module, not its candidate symbol."""
    module_name = source_path.removesuffix(".py").replace("/", ".")
    package_name, _, module_leaf = module_name.rpartition(".")
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module == module_name:
                # Existing tests commonly import sibling helpers while the candidate
                # function is precisely the missing coverage target.
                if any(alias.name != "*" for alias in node.names):
                    return True
            elif node.level == 0 and node.module == package_name:
                if any(alias.name == module_leaf and alias.name != "*" for alias in node.names):
                    return True
        elif isinstance(node, ast.Import):
            if any(alias.name == module_name for alias in node.names):
                return True
    return False


def _exact_dynamic_loader_functions(tree: ast.Module, source_path: str) -> dict[str, str]:
    """Return loader function names only when importlib calls share one exact source path."""
    loaders: dict[str, str] = {}
    for function in (node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
        assignments = [
            node for node in ast.walk(function)
            if isinstance(node, (ast.Assign, ast.AnnAssign))
        ]
        path_names = {
            target.id
            for node in assignments
            if isinstance(node, ast.Assign)
            and any(isinstance(part, ast.Constant) and part.value == source_path for part in ast.walk(node.value))
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        path_names.update(
            node.target.id
            for node in assignments
            if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value is not None
            and any(isinstance(part, ast.Constant) and part.value == source_path for part in ast.walk(node.value))
        )
        spec_names: set[str] = set()
        module_names: set[str] = set()
        for node in assignments:
            value = node.value
            targets = (
                [target for target in node.targets if isinstance(target, ast.Name)]
                if isinstance(node, ast.Assign)
                else [node.target] if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
                else []
            )
            if not isinstance(value, ast.Call) or not isinstance(value.func, ast.Attribute):
                continue
            if value.func.attr == "spec_from_file_location" and len(value.args) >= 2:
                if isinstance(value.args[1], ast.Name) and value.args[1].id in path_names:
                    spec_names.update(target.id for target in targets)
            elif value.func.attr == "module_from_spec" and value.args:
                if isinstance(value.args[0], ast.Name) and value.args[0].id in spec_names:
                    module_names.update(target.id for target in targets)
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "exec_module"
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr == "loader"
                and isinstance(node.func.value.value, ast.Name)
                and node.func.value.value.id in spec_names
                and len(node.args) == 1
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id in module_names
            ):
                if any(
                    isinstance(ret, ast.Return)
                    and isinstance(ret.value, ast.Name)
                    and ret.value.id in module_names
                    for ret in ast.walk(function)
                ):
                    loaders[function.name] = node.args[0].id
    return loaders


def _loads_exact_source_file(tree: ast.Module, source_path: str) -> bool:
    """Require a single function to connect the exact path, spec, module, and loader."""
    return bool(_exact_dynamic_loader_functions(tree, source_path))


def _calls_dynamic_loaded_source_function(
    tree: ast.Module, source_path: str, source_function: str
) -> bool:
    """Detect candidate calls through the module returned by the exact dynamic loader."""
    target = source_function.rsplit(".", 1)[-1]
    loaders = _exact_dynamic_loader_functions(tree, source_path)
    loaded_aliases: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.Assign, ast.AnnAssign))
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id in loaders
        ):
            targets = (
                [item for item in node.targets if isinstance(item, ast.Name)]
                if isinstance(node, ast.Assign)
                else [node.target] if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
                else []
            )
            loaded_aliases.update(item.id for item in targets)
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == target
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in loaded_aliases
        for node in ast.walk(tree)
    )


def _validate_candidate(candidate: object, repo_root: Path) -> dict[str, Any]:
    if not isinstance(candidate, dict):
        raise ValueError("candidate_not_object")
    task_id = candidate.get("id")
    test_path = candidate.get("target_test")
    source_function = candidate.get("source_function")
    evidence = candidate.get("evidence")
    fingerprint = candidate.get("fingerprint")
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        raise ValueError("candidate_task_id_invalid")
    if not isinstance(test_path, str) or not isinstance(source_function, str) or not FUNCTION.fullmatch(source_function):
        raise ValueError("candidate_target_invalid")
    if not isinstance(fingerprint, str) or not FINGERPRINT.fullmatch(fingerprint):
        raise ValueError("candidate_fingerprint_invalid")
    if candidate.get("status") != "REVIEW_REQUIRED":
        raise ValueError("candidate_status_invalid")
    matches = [pair for pair in TARGETS if pair[1] == test_path]
    if len(matches) != 1:
        raise ValueError("candidate_target_not_allowlisted")
    source_path, expected_test_path = matches[0]
    if not isinstance(evidence, str) or not re.fullmatch(re.escape(source_path) + r":[1-9][0-9]*", evidence):
        raise ValueError("candidate_evidence_invalid")
    expected_id = "review-coverage-gap-" + hashlib.sha256(
        f"{source_path}:{source_function}".encode("utf-8")
    ).hexdigest()[:10]
    if task_id != expected_id:
        raise ValueError("candidate_id_evidence_mismatch")

    source_file = _safe_repo_file(repo_root, source_path)
    test_file = _safe_repo_file(repo_root, expected_test_path)
    source_text = source_file.read_text(encoding="utf-8")
    test_text = test_file.read_text(encoding="utf-8")
    line = int(evidence.rsplit(":", 1)[1])
    if (source_function, line) not in _public_functions(source_text):
        raise ValueError("candidate_source_evidence_stale")
    try:
        test_tree = ast.parse(test_text)
    except SyntaxError as exc:
        raise ValueError("candidate_test_file_syntax_invalid") from exc
    imported_source = (
        _imports_source_function(test_tree, source_path, source_function)
        or _loads_exact_source_file(test_tree, source_path)
    )
    exercised_cli_entrypoint = (
        source_function == "main"
        and "main" in _covered_cli_entrypoints(source_text, test_text, source_path)
    )
    if not imported_source and not exercised_cli_entrypoint:
        raise ValueError("candidate_source_function_not_imported")
    if (
        source_function.rsplit(".", 1)[-1] in _called_symbols(test_text, source_path)
        or _calls_dynamic_loaded_source_function(test_tree, source_path, source_function)
    ):
        raise ValueError("candidate_already_referenced_by_test_ast")
    expected_fingerprint = hashlib.sha256(
        f"{source_path}\0{source_function}\0{line}\0"
        f"{hashlib.sha256(source_text.encode()).hexdigest()}\0"
        f"{hashlib.sha256(test_text.encode()).hexdigest()}".encode()
    ).hexdigest()
    if fingerprint != expected_fingerprint:
        raise ValueError("candidate_fingerprint_stale")
    instruction = (
        f"自律ポリシー {POLICY_VERSION} による限定テストタスクです。"
        f"{test_path} の末尾に、{source_function} ({evidence}) の境界条件を検証する"
        "新しいpytest test関数を1つだけ追記してください。"
        "作業前に既存テスト・fixture・間接カバレッジを確認してください。既存テストが同一の入力・条件・期待結果を検証し、該当するテスト名を具体的に示せる場合に限りNO_CHANGEを報告してください。不確実な場合はNO_CHANGEにせず、重複しない別の境界条件を選んで新しいテストを作成してください。"
        "既存の関数・assert・fixture・parametrize・classは変更、削除、改名、移動禁止。"
        "変更可能なのは指定テストファイル1つだけで、実装コード・CI設定・候補一覧・永続状態は禁止。"
        "ネットワーク、シークレット、外部プロセス、マージ、デプロイは禁止。"
        "テストは決定的かつローカルで完結させ、ファイル操作が必要ならpytestのtmp_path内に限定してください。"
    )
    return {"id": task_id, "instruction": instruction, "allowed_paths": [test_path], "source_path": source_path, "source_function": source_function}


def build_policy_admission(
    report: object,
    queue: object,
    catalog: object,
    state: object,
    repo_root: Path,
    candidate_task_id: str | None = None,
    approved_candidate_ids: list[str] | None = None,
) -> dict[str, Any]:
    if approved_candidate_ids is not None and (
        not isinstance(approved_candidate_ids, list)
        or len(approved_candidate_ids) > 5
        or len(approved_candidate_ids) != len(set(approved_candidate_ids))
        or not all(isinstance(item, str) and TASK_ID.fullmatch(item) for item in approved_candidate_ids)
    ):
        raise ValueError("approved_candidate_ids_invalid")
    if not isinstance(queue, dict) or not isinstance(queue.get("tasks"), list):
        raise ValueError("runtime_queue_invalid")
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise ValueError("task_catalog_invalid")
    if not isinstance(state, dict) or not isinstance(state.get("completed"), list):
        raise ValueError("durable_state_invalid")
    if not all(isinstance(item, str) and item for item in state["completed"]):
        raise ValueError("durable_completed_ids_invalid")
    no_change_review = state.get("no_change_review", [])
    if (not isinstance(no_change_review, list)
            or not all(isinstance(item, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,99}", item) for item in no_change_review)
            or len(no_change_review) != len(set(no_change_review))):
        raise ValueError("durable_no_change_review_ids_invalid")
    recovery = state.get("recovery_ai")
    if (
        not isinstance(recovery, dict)
        or type(recovery.get("schema_version")) is not int
        or recovery.get("schema_version") != 1
        or not isinstance(recovery.get("tasks"), dict)
        or "checkpoint" not in recovery
    ):
        raise ValueError("recovery_state_invalid")

    existing_queue = [_validate_task(item) for item in queue["tasks"]]
    queued_ids = [item["id"] for item in existing_queue]
    if len(queued_ids) != len(set(queued_ids)):
        raise ValueError("runtime_queue_duplicate_ids")
    raw_catalog_tasks = catalog["tasks"]
    catalog_tasks = [_validate_task(item) for item in raw_catalog_tasks]
    catalog_ids = [item["id"] for item in catalog_tasks]
    if len(catalog_ids) != len(set(catalog_ids)):
        raise ValueError("catalog_duplicate_ids")

    cap = catalog.get("max_additions_per_run")
    max_tasks = queue.get("max_tasks_per_run", 4)
    if type(cap) is not int or not 1 <= cap <= 4:
        raise ValueError("catalog_addition_cap_invalid")
    if type(max_tasks) is not int or not 1 <= max_tasks <= 4:
        raise ValueError("runtime_task_cap_invalid")

    base_queue = dict(queue)
    base_catalog = dict(catalog)
    base_report = dict(report) if isinstance(report, dict) else {}
    result: dict[str, Any] = {
        "version": 1,
        "policy_version": POLICY_VERSION,
        "status": "POLICY_SKIPPED",
        "reason": "no_valid_candidate",
        "admitted_task_id": None,
        "max_tasks_per_cycle": 1,
        "persistent_catalog_modified": False,
        "durable_state_modified": False,
        "held_tasks_resumed": False,
        # Explicit negative authority for downstream Recovery AI verification.
        "execution_queue_cleared": False,
        "execution_scope": "one_test_file_append_only",
    }

    # Existing approved work always takes precedence. This policy only fills an
    # otherwise empty run-local queue; it never adds work beside existing tasks.
    if existing_queue:
        result["reason"] = "existing_approved_queue_has_priority"
        return {"queue": base_queue, "catalog": base_catalog, "review_report": base_report, "report": result}
    if not isinstance(report, dict) or report.get("status") != "REVIEW_REQUIRED":
        result["reason"] = "analyzer_did_not_report_reviewable_candidates"
        return {"queue": base_queue, "catalog": base_catalog, "review_report": base_report, "report": result}
    safety = report.get("safety")
    candidates = report.get("candidates")
    if (
        not isinstance(safety, dict)
        or safety.get("read_only") is not True
        or safety.get("requires_human_review") is not True
        or safety.get("candidates_executable") is not False
        or not isinstance(candidates, list)
        or not candidates
        or report.get("candidate_count") != len(candidates)
    ):
        result["reason"] = "analyzer_safety_contract_invalid"
        return {"queue": base_queue, "catalog": base_catalog, "review_report": base_report, "report": result}

    completed = set(state["completed"]) | set(no_change_review)
    recovery_tasks = recovery["tasks"]
    goal_registered_ids: set[str] = set()
    goal_state = state.get("goal_autopilot")
    if goal_state is not None:
        goal_tasks = goal_state.get("tasks") if isinstance(goal_state, dict) else None
        if not isinstance(goal_tasks, list):
            raise ValueError("goal_autopilot_state_invalid")
        for goal_task in goal_tasks:
            if not isinstance(goal_task, dict):
                raise ValueError("goal_autopilot_task_invalid")
            goal_task_id = goal_task.get("task_id")
            goal_status = goal_task.get("status")
            if not isinstance(goal_task_id, str) or not goal_task_id:
                raise ValueError("goal_autopilot_task_id_invalid")
            goal_registered_ids.add(goal_task_id)
            if goal_status not in {"HELD", "FAILED", "PENDING", "IN_PROGRESS", "RUNNING", "COMPLETED"}:
                raise ValueError("goal_autopilot_task_status_invalid")
    for recovery_id, recovery_record in recovery_tasks.items():
        if not isinstance(recovery_id, str) or not isinstance(recovery_record, dict):
            raise ValueError("recovery_task_record_invalid")
        if type(recovery_record.get("held", False)) is not bool or type(recovery_record.get("resume_requires_review", False)) is not bool:
            raise ValueError("recovery_task_flags_invalid")
    registered = set(catalog_ids)
    reviewed_reentry_ids = {
        task_id for task_id, record in recovery_tasks.items()
        if _is_reviewed_reentry(task_id, record)
    }
    reviewed_reentry_ids.update(
        task_id for task_id, record in recovery_tasks.items()
        if _is_owner_reviewed_verified_reentry(task_id, record)
    )
    if candidate_task_id is not None and (
        not isinstance(candidate_task_id, str)
        or not TASK_ID.fullmatch(candidate_task_id)
        or candidate_task_id not in reviewed_reentry_ids
    ):
        result["reason"] = "requested_reentry_not_reviewed"
        return {"queue": base_queue, "catalog": base_catalog, "review_report": base_report, "report": result}
    if candidate_task_id == OWNER_REVIEWED_REENTRY_TASK_ID:
        matches = [
            item for item in raw_catalog_tasks
            if isinstance(item, dict) and item.get("id") == candidate_task_id
        ]
        if len(matches) != 1:
            result["reason"] = "reviewed_reentry_catalog_identity_invalid"
            return {"queue": base_queue, "catalog": base_catalog, "review_report": base_report, "report": result}
        task = _validate_task(matches[0])
        from core.distributed_loop_contract import task_source, task_target
        expected_target = task_target(candidate_task_id)
        expected_source = task_source(candidate_task_id)
        if (
            task.get("execution_approved") is not True
            or expected_target != "tests/test_universal_app_builder.py"
            or task.get("allowed_paths") != [expected_target]
            or expected_source != ("scripts/universal_app_builder.py", "github_api")
        ):
            result["reason"] = "reviewed_reentry_catalog_scope_invalid"
            return {"queue": base_queue, "catalog": base_catalog, "review_report": base_report, "report": result}
        base_queue["tasks"] = [{
            "id": task["id"],
            "instruction": task["instruction"],
            "allowed_paths": task["allowed_paths"],
        }]
        base_queue["max_tasks_per_run"] = 1
        result.update({
            "status": "POLICY_ADMITTED",
            "reason": "exact_owner_reviewed_independent_rea_task_reentry",
            "admitted_task_id": task["id"],
            "admitted_allowed_path": expected_target,
            "admitted_source_path": expected_source[0],
            "admitted_source_function": expected_source[1],
            "persistent_catalog_modified": False,
            "durable_state_modified": False,
            "held_tasks_resumed": False,
            "execution_queue_cleared": False,
            "execution_scope": "one_test_file_append_only",
        })
        return {"queue": base_queue, "catalog": base_catalog, "review_report": base_report, "report": result}

    excluded = (
        registered | set(queued_ids) | completed
        | (set(recovery_tasks) - reviewed_reentry_ids)
        | goal_registered_ids
    )
    validated = None
    selected_index = None
    candidate_rejections: list[dict[str, str]] = []
    exclusion_reasons = {
        "catalog": registered,
        "queued": set(queued_ids),
        "completed_or_no_change_review": completed,
        "recovery_held_or_review_gated": set(recovery_tasks) - reviewed_reentry_ids,
        "goal_autopilot_registered": goal_registered_ids,
    }
    for index, candidate in enumerate(candidates):
        raw_candidate_id = candidate.get("id") if isinstance(candidate, dict) else None
        candidate_id = (
            raw_candidate_id
            if isinstance(raw_candidate_id, str) and TASK_ID.fullmatch(raw_candidate_id)
            else "unknown"
        )
        if candidate_task_id is not None and candidate_id != candidate_task_id:
            continue
        if (
            candidate_task_id is None
            and approved_candidate_ids is not None
            and candidate_id not in approved_candidate_ids
        ):
            continue
        # Invalid/stale candidates are skipped, never partially admitted. Keep
        # only stable reason codes in diagnostics; never emit candidate payloads.
        try:
            spec = _validate_candidate(candidate, repo_root)
        except (OSError, UnicodeError, ValueError) as exc:
            reason_code = str(exc) if isinstance(exc, ValueError) else (
                "candidate_file_io_error" if isinstance(exc, OSError)
                else "candidate_file_encoding_error"
            )
            candidate_rejections.append({"id": candidate_id, "reason": reason_code})
            continue
        exclusion = next(
            (name for name, ids in exclusion_reasons.items() if spec["id"] in ids),
            None,
        )
        if exclusion is not None:
            candidate_rejections.append({
                "id": candidate_id,
                "reason": f"candidate_already_registered:{exclusion}",
            })
            continue
        validated, selected_index = spec, index
        break
    result["candidate_rejections"] = candidate_rejections
    result["candidate_rejection_count"] = len(candidate_rejections)
    if validated is None or selected_index is None:
        result["reason"] = (
            "requested_candidate_not_found_or_invalid"
            if candidate_task_id is not None
            else "no_candidate_passed_current_source_and_state_validation"
        )
        return {"queue": base_queue, "catalog": base_catalog, "review_report": base_report, "report": result}

    # Analyzer findings remain review-only unless the workflow has verified
    # an exact task-bound approval comment from the repository owner.
    if candidate_task_id is None and (
        approved_candidate_ids is None or validated["id"] not in approved_candidate_ids
    ):
        result["reason"] = "human_review_required_for_new_candidate"
        result["review_required_candidate_id"] = validated["id"]
        return {"queue": base_queue, "catalog": base_catalog, "review_report": base_report, "report": result}

    # Runtime-only approval: the tracked catalog and durable task state are untouched.
    ephemeral_entry = {**validated, "execution_approved": True}
    base_catalog["tasks"] = [*raw_catalog_tasks, ephemeral_entry]
    base_queue["tasks"] = [{k: validated[k] for k in ("id", "instruction", "allowed_paths")}]
    base_queue["max_tasks_per_run"] = 1

    remaining = [item for i, item in enumerate(candidates) if i != selected_index]
    review_report = dict(report)
    review_report["candidates"] = remaining
    review_report["candidate_count"] = len(remaining)
    if remaining:
        review_report["status"] = "REVIEW_REQUIRED"
    else:
        review_report["status"] = "NO_SAFE_CANDIDATE"
        review_report["candidate_count"] = 0

    result.update({
        "status": "POLICY_ADMITTED",
        "reason": "one_current_fingerprint_verified_test_only_candidate_admitted_run_locally",
        "admitted_task_id": validated["id"],
        "admitted_allowed_path": validated["allowed_paths"][0],
        "admitted_source_path": validated["source_path"],
        "admitted_source_function": validated["source_function"],
        "remaining_review_candidate_count": len(remaining),
        "persistent_catalog_modified": False,
        "durable_state_modified": False,
        "held_tasks_resumed": False,
    })
    return {"queue": base_queue, "catalog": base_catalog, "review_report": review_report, "report": result}


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--output-queue", type=Path, required=True)
    parser.add_argument("--output-catalog", type=Path, required=True)
    parser.add_argument("--output-review-report", type=Path, required=True)
    parser.add_argument("--output-report", type=Path, required=True)
    parser.add_argument("--candidate-task-id")
    parser.add_argument("--approved-candidate-id", action="append")
    args = parser.parse_args()
    if args.approved_candidate_id is not None:
        if (
            len(args.approved_candidate_id) > 5
            or len(args.approved_candidate_id) != len(set(args.approved_candidate_id))
            or not all(isinstance(item, str) and TASK_ID.fullmatch(item) for item in args.approved_candidate_id)
        ):
            parser.error("--approved-candidate-id must contain up to five unique candidate IDs")
    try:
        analyzer = read_json(args.report)
        queue = read_json(args.queue)
        catalog = read_json(args.catalog)
        state = read_json(args.state)
        result = build_policy_admission(
            analyzer, queue, catalog, state, args.repo_root,
            candidate_task_id=args.candidate_task_id,
            approved_candidate_ids=args.approved_candidate_id,
        )
        _write_json(args.output_queue, result["queue"])
        _write_json(args.output_catalog, result["catalog"])
        _write_json(args.output_review_report, result["review_report"])
        _write_json(args.output_report, result["report"])
    except (OSError, UnicodeError, ValueError) as exc:
        print("AUTONOMOUS_TEST_ADMISSION_BLOCKED: " + type(exc).__name__)
        return 2
    print(json.dumps(result["report"], ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
