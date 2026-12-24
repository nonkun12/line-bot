"""Deterministic, fail-closed task contracts and dependency planning for ASDI.

This module does not claim leases, execute workers, or authorize patch/merge/deploy.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from typing import Any

CONTRACT_SCHEMA_VERSION = 1
ROLES = {"explorer", "builder", "verifier"}
RISK_CLASSES = {"low", "medium", "high", "critical"}
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_TASK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{2,127}$")


class TaskContractError(ValueError):
    """A task contract or plan is unsafe or invalid."""


def _require_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TaskContractError(f"{field}_invalid")
    return value.strip()


def _normalize_path(value: Any) -> str:
    path = _require_string(value, "path").replace("\\", "/")
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        raise TaskContractError("path_must_be_repository_relative")
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise TaskContractError("path_not_normalized")
    if any(part.startswith(".git") for part in parts):
        raise TaskContractError("protected_path")
    return "/".join(parts)


def canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise TaskContractError("canonical_json_invalid") from None


def contract_digest(contract: dict[str, Any]) -> str:
    unsigned = {k: v for k, v in contract.items() if k != "contract_sha256"}
    return hashlib.sha256(canonical_json(unsigned)).hexdigest()


def validate_task_contract(contract: Any) -> dict[str, Any]:
    if not isinstance(contract, dict):
        raise TaskContractError("contract_invalid")
    required = {
        "schema_version", "task_id", "logical_task_id", "goal", "role",
        "base_sha", "allowed_paths", "read_only_paths", "depends_on",
        "acceptance_criteria", "test_commands", "risk_class",
        "approval_policy", "deadline_seconds", "contract_sha256",
    }
    if set(contract) != required:
        raise TaskContractError("contract_fields_invalid")
    if type(contract["schema_version"]) is not int or contract["schema_version"] != CONTRACT_SCHEMA_VERSION:
        raise TaskContractError("schema_version_unsupported")
    for field in ("task_id", "logical_task_id"):
        value = _require_string(contract[field], field)
        if not _TASK_ID_RE.fullmatch(value):
            raise TaskContractError(f"{field}_invalid")
    _require_string(contract["goal"], "goal")
    if contract["role"] not in ROLES:
        raise TaskContractError("role_invalid")
    if not isinstance(contract["base_sha"], str) or not _SHA_RE.fullmatch(contract["base_sha"]):
        raise TaskContractError("base_sha_invalid")
    for field in ("allowed_paths", "read_only_paths", "depends_on", "acceptance_criteria", "test_commands"):
        value = contract[field]
        if not isinstance(value, list):
            raise TaskContractError(f"{field}_invalid")
        if any(not isinstance(item, str) or not item.strip() for item in value):
            raise TaskContractError(f"{field}_item_invalid")
        if len(value) != len(set(value)):
            raise TaskContractError(f"{field}_duplicate")
    allowed = [_normalize_path(p) for p in contract["allowed_paths"]]
    readonly = [_normalize_path(p) for p in contract["read_only_paths"]]
    if set(allowed) & set(readonly):
        raise TaskContractError("path_scope_overlap")
    if contract["role"] != "builder" and allowed:
        raise TaskContractError("non_builder_must_be_read_only")
    if contract["role"] == "builder" and not allowed:
        raise TaskContractError("builder_scope_empty")
    if contract["task_id"] in contract["depends_on"]:
        raise TaskContractError("self_dependency")
    if contract["risk_class"] not in RISK_CLASSES:
        raise TaskContractError("risk_class_invalid")
    if not isinstance(contract["approval_policy"], dict):
        raise TaskContractError("approval_policy_invalid")
    deadline = contract["deadline_seconds"]
    if type(deadline) is not int or not 1 <= deadline <= 7200:
        raise TaskContractError("deadline_seconds_invalid")
    digest = contract["contract_sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise TaskContractError("contract_digest_invalid")
    if digest != contract_digest(contract):
        raise TaskContractError("contract_digest_mismatch")
    return dict(contract)


def _paths_conflict(left: str, right: str) -> bool:
    return left == right or left.startswith(right.rstrip("/") + "/") or right.startswith(left.rstrip("/") + "/")


def validate_task_graph(contracts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(contracts, list):
        raise TaskContractError("contracts_invalid")
    validated = [validate_task_contract(item) for item in contracts]
    by_id = {item["task_id"]: item for item in validated}
    if len(by_id) != len(validated):
        raise TaskContractError("task_id_duplicate")
    for item in validated:
        unknown = set(item["depends_on"]) - set(by_id)
        if unknown:
            raise TaskContractError("dependency_unknown")
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(task_id: str) -> None:
        if task_id in visiting:
            raise TaskContractError("dependency_cycle")
        if task_id in visited:
            return
        visiting.add(task_id)
        for parent in by_id[task_id]["depends_on"]:
            visit(parent)
        visiting.remove(task_id)
        visited.add(task_id)

    for task_id in sorted(by_id):
        visit(task_id)
    return validated


def plan_ready_tasks(
    contracts: list[dict[str, Any]], *, verified_task_ids: set[str] | None = None,
    max_workers: int = 3,
) -> list[dict[str, Any]]:
    """Return a deterministic conflict-free ready batch; never mutates input."""
    if type(max_workers) is not int or not 1 <= max_workers <= 3:
        raise TaskContractError("max_workers_invalid")
    tasks = validate_task_graph(contracts)
    verified = verified_task_ids or set()
    known = {task["task_id"] for task in tasks}
    if not verified <= known:
        raise TaskContractError("verified_task_unknown")
    candidates = [
        task for task in tasks
        if task["role"] == "builder"
        and task["task_id"] not in verified
        and set(task["depends_on"]) <= verified
    ]
    candidates.sort(key=lambda task: (
        {"low": 0, "medium": 1, "high": 2, "critical": 3}[task["risk_class"]],
        task["task_id"],
    ))
    selected: list[dict[str, Any]] = []
    selected_paths: list[str] = []
    for task in candidates:
        paths = [_normalize_path(p) for p in task["allowed_paths"]]
        if any(_paths_conflict(path, existing) for path in paths for existing in selected_paths):
            continue
        selected.append(task)
        selected_paths.extend(paths)
        if len(selected) >= max_workers:
            break
    return selected
