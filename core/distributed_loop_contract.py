"""Canonical Distributed Loop command, task, and lifecycle contract.

The JSON file beside this module is the single source of truth consumed by
Python runtime gates and the GitHub Actions workflow adapter.
"""
from __future__ import annotations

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

def parse_issue_comment(body: object, author_association: object) -> dict[str, Any] | None:
    """Parse one exact command and enforce its role and single-task bound."""
    if not isinstance(body, str) or not isinstance(author_association, str):
        return None
    for name, spec in load_contract()["commands"].items():
        match = re.fullmatch(spec["pattern"].replace("[[:space:]]", r"\\s"), body)
        if match is None or author_association not in spec["roles"] or spec["max_tasks"] != 1:
            continue
        return {"kind": name, "task_id": match.group(1), "max_tasks": 1}
    return None

def task_target(task_id: str) -> str | None:
    value = load_contract()["task_targets"].get(task_id)
    return value if isinstance(value, str) else None

def transition_allowed(previous: str, following: str) -> bool:
    transitions = load_contract()["state_transitions"]
    return following in transitions.get(previous, [])


VALID_GATE_STATUSES = frozenset(load_contract()["gate_statuses"])
VALID_NEXT_ACTIONS = frozenset(load_contract()["next_actions"])
TASK_STATE_TRANSITIONS = load_contract()["state_transitions"]
