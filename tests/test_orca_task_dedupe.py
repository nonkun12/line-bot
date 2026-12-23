from __future__ import annotations

import json

import pytest

from scripts.orca_task_dedupe import (
    DedupeLedgerError,
    append_event,
    find_duplicate,
    read_ledger,
    task_dedupe_key,
)


def contract(task_id="task-alpha"):
    return {
        "task_id": task_id,
        "logical_task_id": "fix-parser",
        "goal": "Fix parser edge case",
        "role": "builder",
        "base_sha": "a" * 40,
        "allowed_paths": ["scripts/parser.py"],
        "read_only_paths": ["tests/"],
        "depends_on": [],
        "acceptance_criteria": ["regression test passes"],
        "test_commands": ["pytest -q tests/test_parser.py"],
        "risk_class": "low",
    }


def test_dedupe_key_ignores_generated_task_id():
    assert task_dedupe_key(contract("task-one")) == task_dedupe_key(contract("task-two"))


def test_append_chain_and_duplicate_detection(tmp_path):
    path = tmp_path / "events.jsonl"
    first = append_event(path, contract=contract(), status="admitted")
    assert first["sequence"] == 1
    duplicate = find_duplicate(path, contract("task-reissued"))
    assert duplicate["task_id"] == "task-alpha"
    second = append_event(path, contract=contract(), status="failed")
    assert second["sequence"] == 2
    assert find_duplicate(path, contract()) is None
    assert len(read_ledger(path)) == 2


def test_completed_work_is_deduplicated(tmp_path):
    path = tmp_path / "events.jsonl"
    append_event(path, contract=contract(), status="completed")
    assert find_duplicate(path, contract())["status"] == "completed"


def test_tampered_event_is_rejected(tmp_path):
    path = tmp_path / "events.jsonl"
    append_event(path, contract=contract(), status="admitted")
    event = json.loads(path.read_text())
    event["task_id"] = "tampered-task"
    path.write_text(json.dumps(event) + "\\n")
    with pytest.raises(DedupeLedgerError, match="hash_mismatch"):
        read_ledger(path)


def test_invalid_status_is_rejected(tmp_path):
    with pytest.raises(DedupeLedgerError, match="event_status_invalid"):
        append_event(tmp_path / "events.jsonl", contract=contract(), status="approved")
