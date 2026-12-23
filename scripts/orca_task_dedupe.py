"""Append-only, hash-chained task deduplication ledger.

This ledger is advisory evidence only: it never claims work or authorizes execution.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

GENESIS = "0" * 64


class DedupeLedgerError(ValueError):
    """The deduplication ledger is malformed or inconsistent."""


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        raise DedupeLedgerError("ledger_json_invalid") from None


def task_dedupe_key(contract: dict[str, Any]) -> str:
    """Fingerprint execution-equivalent work, independent of generated task IDs."""
    if not isinstance(contract, dict):
        raise DedupeLedgerError("contract_invalid")
    fields = (
        "logical_task_id", "goal", "role", "base_sha", "allowed_paths",
        "read_only_paths", "depends_on", "acceptance_criteria", "test_commands",
        "risk_class",
    )
    if any(field not in contract for field in fields):
        raise DedupeLedgerError("contract_fields_missing")
    fingerprint = {field: contract[field] for field in fields}
    return hashlib.sha256(_canonical(fingerprint)).hexdigest()


def _event_body(event: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in event.items() if key != "event_sha256"}


def read_ledger(path: str | Path) -> list[dict[str, Any]]:
    ledger = Path(path)
    if not ledger.exists():
        return []
    events: list[dict[str, Any]] = []
    previous = GENESIS
    try:
        lines = ledger.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        raise DedupeLedgerError("ledger_unreadable") from None
    for number, line in enumerate(lines, 1):
        try:
            event = json.loads(line)
        except ValueError:
            raise DedupeLedgerError(f"ledger_json_invalid_line_{number}") from None
        if not isinstance(event, dict) or set(event) != {
            "schema_version", "sequence", "previous_sha256", "dedupe_key",
            "task_id", "status", "event_sha256",
        }:
            raise DedupeLedgerError(f"ledger_event_shape_invalid_line_{number}")
        if (type(event["schema_version"]) is not int or event["schema_version"] != 1
                or event["sequence"] != number
                or event["previous_sha256"] != previous
                or not isinstance(event["dedupe_key"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", event["dedupe_key"])
                or not isinstance(event["task_id"], str) or not event["task_id"]
                or event["status"] not in {"admitted", "completed", "failed", "cancelled"}):
            raise DedupeLedgerError(f"ledger_event_invalid_line_{number}")
        digest = hashlib.sha256(_canonical(_event_body(event))).hexdigest()
        if event["event_sha256"] != digest:
            raise DedupeLedgerError(f"ledger_hash_mismatch_line_{number}")
        previous = digest
        events.append(event)
    return events


def find_duplicate(path: str | Path, contract: dict[str, Any]) -> dict[str, Any] | None:
    key = task_dedupe_key(contract)
    latest: dict[str, Any] | None = None
    for event in read_ledger(path):
        if event["dedupe_key"] == key:
            latest = event
    if latest and latest["status"] in {"admitted", "completed"}:
        return dict(latest)
    return None


def append_event(path: str | Path, *, contract: dict[str, Any], status: str) -> dict[str, Any]:
    """Atomically append one event under an advisory file lock and fsync it."""
    if status not in {"admitted", "completed", "failed", "cancelled"}:
        raise DedupeLedgerError("event_status_invalid")
    task_id = contract.get("task_id") if isinstance(contract, dict) else None
    if not isinstance(task_id, str) or not task_id:
        raise DedupeLedgerError("task_id_invalid")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_CREAT | os.O_RDWR | os.O_APPEND, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with os.fdopen(os.dup(fd), "r", encoding="utf-8") as stream:
            existing = stream.read()
        events = read_ledger_from_text(existing)
        previous = events[-1]["event_sha256"] if events else GENESIS
        body = {
            "schema_version": 1,
            "sequence": len(events) + 1,
            "previous_sha256": previous,
            "dedupe_key": task_dedupe_key(contract),
            "task_id": task_id,
            "status": status,
        }
        event = {**body, "event_sha256": hashlib.sha256(_canonical(body)).hexdigest()}
        os.write(fd, _canonical(event) + b"\\n")
        os.fsync(fd)
        return event
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def read_ledger_from_text(content: str) -> list[dict[str, Any]]:
    """Validate a locked in-memory snapshot without reopening the file."""
    # Reuse the exact parser via a temporary in-memory line loop.
    events: list[dict[str, Any]] = []
    previous = GENESIS
    for number, line in enumerate(content.splitlines(), 1):
        try:
            event = json.loads(line)
        except ValueError:
            raise DedupeLedgerError(f"ledger_json_invalid_line_{number}") from None
        if not isinstance(event, dict) or set(event) != {
            "schema_version", "sequence", "previous_sha256", "dedupe_key",
            "task_id", "status", "event_sha256",
        }:
            raise DedupeLedgerError(f"ledger_event_shape_invalid_line_{number}")
        if (type(event["schema_version"]) is not int or event["schema_version"] != 1
                or event["sequence"] != number or event["previous_sha256"] != previous
                or not isinstance(event["dedupe_key"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", event["dedupe_key"])
                or not isinstance(event["task_id"], str) or not event["task_id"]
                or event["status"] not in {"admitted", "completed", "failed", "cancelled"}):
            raise DedupeLedgerError(f"ledger_event_invalid_line_{number}")
        digest = hashlib.sha256(_canonical(_event_body(event))).hexdigest()
        if event["event_sha256"] != digest:
            raise DedupeLedgerError(f"ledger_hash_mismatch_line_{number}")
        previous = digest
        events.append(event)
    return events
