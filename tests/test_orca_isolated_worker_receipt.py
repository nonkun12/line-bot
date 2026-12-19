import json

import pytest

from scripts.orca_isolated_worker_receipt import (
    IsolatedWorkerReceiptError,
    validate_test_only_receipt,
)


SHA = "a" * 40
TASK = "proof-task-1"


def receipt():
    return {
        "schema_version": 1,
        "kind": "TEST_ONLY_WORKER_PROOF",
        "task_id": TASK,
        "source_sha": SHA,
        "source_ref": "refs/heads/main",
        "source_run_id": 123,
        "source_run_attempt": 1,
        "worker_outcome": "SUCCESS",
        "execution_authorized": False,
        "patch_authorized": False,
        "queue_completion_authorized": False,
    }


def validate(raw):
    return validate_test_only_receipt(
        raw, expected_sha=SHA, expected_run_id=123,
        expected_run_attempt=1, expected_task_id=TASK,
    )


def test_accepts_exact_test_only_receipt():
    raw = json.dumps(receipt(), sort_keys=True).encode()
    assert validate(raw)["task_id"] == TASK


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("source_sha", "b" * 40),
        ("source_run_id", 124),
        ("source_run_attempt", 2),
        ("task_id", "different-task"),
        ("source_ref", "refs/heads/feature"),
        ("execution_authorized", True),
        ("patch_authorized", True),
        ("queue_completion_authorized", True),
        ("kind", "AUTONOMOUS_EXECUTION"),
    ],
)
def test_rejects_identity_or_authority_mismatch(key, value):
    item = receipt()
    item[key] = value
    with pytest.raises(IsolatedWorkerReceiptError):
        validate(json.dumps(item, sort_keys=True).encode())


def test_rejects_duplicate_json_keys():
    raw = (
        b'{"schema_version":1,"schema_version":1,"kind":"TEST_ONLY_WORKER_PROOF"}'
    )
    with pytest.raises(IsolatedWorkerReceiptError, match="receipt_duplicate_key"):
        validate(raw)


def test_rejects_oversized_or_invalid_bytes():
    with pytest.raises(IsolatedWorkerReceiptError, match="receipt_bytes_invalid"):
        validate(b"x" * 65537)
    with pytest.raises(IsolatedWorkerReceiptError, match="receipt_json_invalid"):
        validate(b"not-json")
