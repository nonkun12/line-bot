from __future__ import annotations

import pytest

from scripts.orca_child_worker_correlation import (
    ChildWorkerCorrelationError, resolve_three_child_runs,
)


NONCE = "a" * 32
SHA = "b" * 40
SLOTS = ("1", "2", "3")


def run(run_id: int, slot: str) -> dict:
    return {
        "id": run_id, "run_attempt": 1,
        "repository": {"full_name": "nonkun12/line-bot", "id": 12345},
        "path": ".github/workflows/orca-independent-worker.yml",
        "event": "workflow_dispatch", "head_branch": "main",
        "head_sha": SHA, "status": "completed", "conclusion": "success",
        "display_title": f"Orca independent worker [{NONCE}] slot={slot}",
    }


def valid_runs() -> list[dict]:
    return [run(700 + i, slot) for i, slot in enumerate(SLOTS)]


def resolve(rows):
    return resolve_three_child_runs(
        rows, correlation_id=NONCE, repository="nonkun12/line-bot",
        repository_id=12345, expected_sha=SHA, expected_ref="refs/heads/main",
        parent_run_id="600",
    )


def test_resolves_three_exact_distinct_child_runs_without_assuming_task_ids():
    result = resolve(valid_runs())
    assert {slot: row["run_id"] for slot, row in result.items()} == {
        "1": "700", "2": "701", "3": "702",
    }
    assert all("task_id" not in row and "lease_id" not in row for row in result.values())


def test_rejects_missing_child_run():
    with pytest.raises(ChildWorkerCorrelationError, match="missing_or_ambiguous"):
        resolve(valid_runs()[:2])


def test_rejects_duplicate_candidate_for_same_slot():
    rows = valid_runs()
    rows.append(dict(rows[0]))
    with pytest.raises(ChildWorkerCorrelationError, match="missing_or_ambiguous"):
        resolve(rows)


def test_rejects_wrong_correlation_title():
    rows = valid_runs()
    rows[0]["display_title"] = "unrelated workflow"
    with pytest.raises(ChildWorkerCorrelationError, match="missing_or_ambiguous"):
        resolve(rows)


def test_rejects_reused_actual_run_id():
    rows = valid_runs()
    rows[1]["id"] = rows[0]["id"]
    with pytest.raises(ChildWorkerCorrelationError, match="child_run_id_reused"):
        resolve(rows)


@pytest.mark.parametrize("field,value", [
    ("path", ".github/workflows/other.yml"),
    ("event", "push"),
    ("head_branch", "feature"),
    ("head_sha", "c" * 40),
    ("conclusion", "failure"),
])
def test_rejects_child_metadata_mismatch(field, value):
    rows = valid_runs()
    rows[0][field] = value
    with pytest.raises(ChildWorkerCorrelationError):
        resolve(rows)


def test_rejects_parent_run_as_child():
    rows = valid_runs()
    rows[0]["id"] = 600
    with pytest.raises(ChildWorkerCorrelationError, match="child_run_is_parent"):
        resolve(rows)


def test_rejects_invalid_nonce():
    with pytest.raises(ChildWorkerCorrelationError, match="nonce_invalid"):
        resolve_three_child_runs(
            valid_runs(), correlation_id="not-a-nonce",
            repository="nonkun12/line-bot", repository_id=12345,
            expected_sha=SHA, expected_ref="refs/heads/main", parent_run_id="600",
        )
