"""Canonical Distributed Loop command, task, and lifecycle contract.

The JSON file beside this module is the single source of truth consumed by
Python runtime gates and the GitHub Actions workflow adapter.
"""
from __future__ import annotations

import copy
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

CONTRACT_PATH = Path(__file__).with_name("distributed_loop_contract.json")

@lru_cache(maxsize=1)
def load_contract() -> dict[str, Any]:
    data = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError("distributed loop contract schema invalid")
    return data

def parse_command(body: object) -> dict[str, Any] | None:
    """Parse exact command syntax from shared prefixes, suffixes, and ID grammars."""
    if not isinstance(body, str):
        return None
    contract = load_contract()
    for name, spec in contract["commands"].items():
        id_pattern = contract.get(spec["id_pattern"])
        if not isinstance(id_pattern, str) or spec.get("max_tasks") != 1:
            continue
        pattern = re.escape(spec["prefix"]) + f"({id_pattern})" + re.escape(spec["suffix"])
        match = re.fullmatch(pattern, body)
        if match is not None:
            return {"kind": name, "task_id": match.group(1), "max_tasks": 1}
    return None

def parse_issue_comment(body: object, author_association: object) -> dict[str, Any] | None:
    """Parse one exact command and enforce the contract's actor role."""
    if not isinstance(author_association, str):
        return None
    parsed = parse_command(body)
    if parsed is None:
        return None
    spec = load_contract()["commands"][parsed["kind"]]
    return parsed if author_association in spec["roles"] else None

def task_target(task_id: str) -> str | None:
    value = load_contract()["task_targets"].get(task_id)
    return value if isinstance(value, str) else None

def apply_run_local_execution_approval(
    catalog: object,
    body: object,
    author_association: object,
) -> tuple[dict[str, Any], str | None]:
    """Apply an exact owner approval to one in-memory catalog snapshot only.

    The persistent catalog is never changed. The caller may write the returned
    snapshot to a run-local temporary file for refill and policy verification.
    """
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise ValueError("execution approval catalog schema invalid")
    snapshot = copy.deepcopy(catalog)
    parsed = parse_issue_comment(body, author_association)
    if parsed is None or parsed.get("kind") != "execution_approval":
        return snapshot, None

    task_id = parsed["task_id"]
    target = task_target(task_id)
    source = task_source(task_id)
    if target is None or source is None:
        raise ValueError("execution approval task is not fully registered")

    matches = [
        item for item in snapshot["tasks"]
        if isinstance(item, dict) and item.get("id") == task_id
    ]
    if len(matches) != 1:
        raise ValueError("execution approval task is missing or ambiguous")
    task = matches[0]
    if (
        task.get("execution_approved") not in (False, True)
        or task.get("allowed_paths") != [target]
    ):
        raise ValueError("execution approval task definition mismatch")
    # This is a run-local authorization only; the version-controlled catalog
    # remains unchanged and all downstream gates still verify the exact task.
    task["execution_approved"] = True
    return snapshot, task_id

def task_source(task_id: str) -> tuple[str, str] | None:
    value = load_contract()["task_sources"].get(task_id)
    if (
        isinstance(value, list)
        and len(value) == 2
        and all(isinstance(part, str) and part for part in value)
    ):
        return value[0], value[1]
    return None

VALID_GATE_STATUSES = frozenset(load_contract()["gate_statuses"])
VALID_NEXT_ACTIONS = frozenset(load_contract()["next_actions"])


CONTROL_TOWER_TASK_ID_PATTERN = load_contract()["control_tower_task_id_pattern"]

def decision_transition_allowed(gate_status: str, next_action: str) -> bool:
    return next_action in load_contract()["state_transitions"].get(gate_status, [])


def matches_task_id(value: object, pattern_name: str = "task_id_pattern") -> bool:
    if not isinstance(value, str):
        return False
    pattern = load_contract().get(pattern_name)
    return isinstance(pattern, str) and re.fullmatch(pattern, value) is not None
