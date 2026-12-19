"""Validate the minimal receipt schema used by the isolated worker proof.

This is intentionally not a queue finalizer and does not authorize task
completion, retries, patches, merges, deployments, or Loop dispatch.
"""
from __future__ import annotations

import json
from typing import Any


class IsolatedWorkerReceiptError(ValueError):
    pass


_REQUIRED = {
    "schema_version", "kind", "task_id", "source_sha", "source_ref",
    "source_run_id", "source_run_attempt", "worker_outcome",
    "execution_authorized", "patch_authorized", "queue_completion_authorized",
}


def validate_test_only_receipt(
    raw: bytes, *, expected_sha: str, expected_run_id: int,
    expected_run_attempt: int, expected_task_id: str,
) -> dict[str, Any]:
    if not isinstance(raw, bytes) or not raw or len(raw) > 65536:
        raise IsolatedWorkerReceiptError("receipt_bytes_invalid")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise IsolatedWorkerReceiptError("receipt_json_invalid") from None
    if not isinstance(value, dict) or set(value) != _REQUIRED:
        raise IsolatedWorkerReceiptError("receipt_schema_mismatch")
    expected = {
        "schema_version": 1,
        "kind": "TEST_ONLY_WORKER_PROOF",
        "task_id": expected_task_id,
        "source_sha": expected_sha,
        "source_ref": "refs/heads/main",
        "source_run_id": expected_run_id,
        "source_run_attempt": expected_run_attempt,
        "worker_outcome": "SUCCESS",
        "execution_authorized": False,
        "patch_authorized": False,
        "queue_completion_authorized": False,
    }
    for key, item in expected.items():
        if value.get(key) != item:
            raise IsolatedWorkerReceiptError("receipt_identity_mismatch:" + key)
    return value
