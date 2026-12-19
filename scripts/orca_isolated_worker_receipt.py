"""Validate the minimal receipt schema used by the isolated worker proof.

This is intentionally not a queue finalizer and does not authorize task
completion, retries, patches, merges, deployments, or Loop dispatch.
"""
from __future__ import annotations

import json
import re
from typing import Any


class IsolatedWorkerReceiptError(ValueError):
    pass


_REQUIRED = {
    "schema_version", "kind", "task_id", "source_sha", "source_ref",
    "source_run_id", "source_run_attempt", "worker_outcome",
    "execution_authorized", "patch_authorized", "queue_completion_authorized",
}


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise IsolatedWorkerReceiptError("receipt_duplicate_key")
        result[key] = value
    return result


def validate_test_only_receipt(
    raw: bytes, *, expected_sha: str, expected_run_id: int,
    expected_run_attempt: int, expected_task_id: str,
) -> dict[str, Any]:
    if not isinstance(raw, bytes) or not raw or len(raw) > 65536:
        raise IsolatedWorkerReceiptError("receipt_bytes_invalid")
    if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", expected_sha):
        raise IsolatedWorkerReceiptError("expected_sha_invalid")
    if type(expected_run_id) is not int or expected_run_id <= 0:
        raise IsolatedWorkerReceiptError("expected_run_id_invalid")
    if type(expected_run_attempt) is not int or expected_run_attempt <= 0:
        raise IsolatedWorkerReceiptError("expected_run_attempt_invalid")
    if not isinstance(expected_task_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", expected_task_id):
        raise IsolatedWorkerReceiptError("expected_task_id_invalid")
    try:
        value = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys,
            parse_constant=lambda _: (_ for _ in ()).throw(
                IsolatedWorkerReceiptError("receipt_non_finite_number")),
        )
    except IsolatedWorkerReceiptError:
        raise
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
        if value.get(key) != item or (key.endswith("_authorized") and type(value.get(key)) is not bool):
            raise IsolatedWorkerReceiptError("receipt_identity_mismatch:" + key)
    return value
