"""Correlate three workflow_dispatch child runs without guessing task assignment."""
from __future__ import annotations

import re
from typing import Any

from scripts.orca_child_worker_run import (
    ChildWorkerRunError, validate_child_worker_run_identity,
)


class ChildWorkerCorrelationError(ValueError):
    """Child workflow dispatches cannot be mapped unambiguously to worker slots."""


_NONCE = re.compile(r"[0-9a-f]{32}")
_SLOTS = {"1", "2", "3"}


def resolve_three_child_runs(
    runs: Any, *, correlation_id: str, repository: str, repository_id: int,
    expected_sha: str, expected_ref: str, parent_run_id: str,
    require_success: bool = True,
) -> dict[str, dict[str, Any]]:
    """Resolve exactly one real child run for each nonce-bound slot.

    Task IDs and lease IDs are intentionally not dispatch inputs: the child
    atomically claims one queued task after it starts. Those fields are bound
    later against the canonical queue receipt, not inferred from run ordering.
    """
    if not isinstance(correlation_id, str) or not _NONCE.fullmatch(correlation_id):
        raise ChildWorkerCorrelationError("child_correlation_nonce_invalid")
    if not isinstance(runs, list):
        raise ChildWorkerCorrelationError("child_runs_list_invalid")
    matches: dict[str, list[dict[str, Any]]] = {slot: [] for slot in _SLOTS}
    for run in runs:
        if not isinstance(run, dict):
            continue
        title = run.get("display_title")
        if not isinstance(title, str):
            continue
        for slot in _SLOTS:
            if title == f"Orca independent worker [{correlation_id}] slot={slot}":
                matches[slot].append(run)
    if any(len(rows) != 1 for rows in matches.values()):
        raise ChildWorkerCorrelationError("child_run_missing_or_ambiguous")

    selected: dict[str, dict[str, Any]] = {}
    run_ids: list[str] = []
    for slot in sorted(_SLOTS):
        try:
            proof = validate_child_worker_run_identity(
                matches[slot][0], repository=repository,
                repository_id=repository_id, expected_sha=expected_sha,
                expected_ref=expected_ref, parent_run_id=parent_run_id,
                require_success=require_success,
            )
        except ChildWorkerRunError as exc:
            raise ChildWorkerCorrelationError(str(exc)) from None
        selected[slot] = proof
        run_ids.append(proof["run_id"])
    if len(set(run_ids)) != 3:
        raise ChildWorkerCorrelationError("child_run_id_reused")
    return selected
