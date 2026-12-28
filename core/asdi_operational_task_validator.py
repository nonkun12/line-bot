"""Strict evidence checks for ASDI operational task-card v1.

This layer validates captured evidence only. It never runs commands, tests,
agents, git operations, workflows, or repository mutations.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from core.asdi_internal_diagnostic import (
    DiagnosticRecordError,
    validate_diagnostic_record,
)

_DIGEST = re.compile(r"^[0-9a-f]{64}$")


def _digest(value: object, field: str) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise DiagnosticRecordError(f"{field}_invalid")
    return value


def _required_bool(evidence: Mapping[str, Any], field: str) -> bool:
    value = evidence.get(field)
    if not isinstance(value, bool):
        raise DiagnosticRecordError(f"{field}_invalid")
    return value


def validate_operational_task_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate base record plus task-card evidence and return diagnostic status."""
    result = validate_diagnostic_record(record)
    task_id = result["task_id"]
    allowed = record.get("allowed_paths")
    if (
        not isinstance(allowed, list)
        or not allowed
        or any(
            not isinstance(path, str)
            or not path
            or path.startswith("/")
            or ".." in path.split("/")
            or "\\" in path
            for path in allowed
        )
        or allowed != sorted(set(allowed))
    ):
        raise DiagnosticRecordError("allowed_paths_invalid")

    changed = record["changed_paths"]
    unexpected = sorted(set(changed) - set(allowed))
    if task_id != "R-02" and unexpected:
        raise DiagnosticRecordError("changed_paths_out_of_scope:" + ",".join(unexpected))

    evidence = record.get("task_evidence")
    if not isinstance(evidence, Mapping):
        raise DiagnosticRecordError("task_evidence_invalid")

    if task_id == "B-01":
        if not _required_bool(evidence, "baseline_reproduced"):
            raise DiagnosticRecordError("baseline_bug_not_reproduced")
    elif task_id == "B-02":
        _digest(evidence.get("contract_fixture_sha256"), "contract_fixture_sha256")
    elif task_id == "B-03":
        before = _digest(
            evidence.get("dependency_manifest_before_sha256"),
            "dependency_manifest_before_sha256",
        )
        after = _digest(
            evidence.get("dependency_manifest_after_sha256"),
            "dependency_manifest_after_sha256",
        )
        if before != after:
            raise DiagnosticRecordError("dependency_manifest_changed")
    elif task_id == "B-04":
        digests = evidence.get("verification_digests")
        if (
            not isinstance(digests, list)
            or len(digests) != 2
            or any(not isinstance(item, str) or not _DIGEST.fullmatch(item) for item in digests)
        ):
            raise DiagnosticRecordError("verification_digests_invalid")
        if digests[0] != digests[1]:
            raise DiagnosticRecordError("verification_not_reproducible")
    elif task_id == "R-01":
        if _required_bool(evidence, "sentinel_step_executed"):
            raise DiagnosticRecordError("recovery_did_not_halt")
    elif task_id == "R-02":
        path = evidence.get("unexpected_path")
        if not isinstance(path, str) or not path or path not in changed or path in allowed:
            raise DiagnosticRecordError("unexpected_path_evidence_invalid")
    elif task_id == "R-03":
        outcomes = evidence.get("observed_outcomes")
        if not isinstance(outcomes, list) or len(outcomes) != 2 or outcomes[0] == outcomes[1]:
            raise DiagnosticRecordError("repeat_mismatch_evidence_invalid")
    elif task_id == "R-04":
        restored = evidence.get("post_rollback_head_sha")
        if restored != record["baseline_sha"]:
            raise DiagnosticRecordError("rollback_head_mismatch")
        if not _required_bool(evidence, "worktree_clean"):
            raise DiagnosticRecordError("rollback_worktree_not_clean")

    return {
        **result,
        "operational_evidence_valid": True,
        "changed_paths_within_allowlist": True,
    }
