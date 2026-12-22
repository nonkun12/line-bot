"""Validate a complete three-worker handoff before publishing isolated REA candidates.

This module is a pure preflight: it does not apply patches, push branches, dispatch
workflows, or grant execution/merge/deploy authority.
"""
from __future__ import annotations

import base64
import hashlib
import re
from typing import Any

_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA64 = re.compile(r"^[0-9a-f]{64}$")
_TASK_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{2,99}$")


class CandidatePlanError(ValueError):
    """The three-worker candidate handoff is incomplete or unsafe."""


def _safe_scope(path: Any) -> bool:
    if not isinstance(path, str) or not path or path.startswith("/") or "\\" in path:
        return False
    # Catalog directory scopes conventionally end in "/"; normalize that
    # one trailing separator while rejecting empty/interior/dot segments.
    normalized = path[:-1] if path.endswith("/") else path
    return bool(normalized) and all(
        part not in {"", ".", ".."} for part in normalized.split("/")
    )


def build_three_worker_candidate_plan(
    *,
    worker_results: dict[str, Any],
    catalog: dict[str, Any],
    source_run_id: int,
    base_sha: str,
) -> dict[str, Any]:
    """Return three exact task-scoped REA candidate plans, or fail closed."""
    if type(source_run_id) is not int or source_run_id <= 0 or source_run_id >= 10**20:
        raise CandidatePlanError("source_run_id_invalid")
    if not isinstance(base_sha, str) or not _SHA40.fullmatch(base_sha):
        raise CandidatePlanError("base_sha_invalid")
    if not isinstance(worker_results, dict) or len(worker_results) != 3:
        raise CandidatePlanError("exactly_three_worker_results_required")
    if any(not isinstance(key, str) for key in worker_results):
        raise CandidatePlanError("task_id_invalid")
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise CandidatePlanError("task_catalog_invalid")

    task_catalog = {
        item.get("id"): item
        for item in catalog["tasks"]
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    plans = []
    seen_leases: set[str] = set()
    for task_id in sorted(worker_results):
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise CandidatePlanError("task_id_invalid")
        row = worker_results[task_id]
        if not isinstance(row, dict) or row.get("status") != "PROVISIONAL_PENDING_REA":
            raise CandidatePlanError("worker_not_provisional_pending_rea")
        # A retry has a unique attempt identity; the catalog binding stays on
        # the logical task id. Legacy receipts without that field use task_id.
        logical_id = row.get("logical_task_id", task_id)
        if not isinstance(logical_id, str) or not _TASK_ID.fullmatch(logical_id):
            raise CandidatePlanError("logical_task_id_invalid")
        lease_id = row.get("lease_id")
        produced_sha = row.get("produced_sha")
        run_nonce = row.get("run_nonce")
        patch_sha = row.get("patch_sha256")
        encoded = row.get("patch_base64")
        changed_paths = row.get("changed_paths")
        if not isinstance(lease_id, str) or not _SHA64.fullmatch(lease_id) or lease_id in seen_leases:
            raise CandidatePlanError("lease_id_invalid_or_reused")
        seen_leases.add(lease_id)
        if not isinstance(produced_sha, str) or not _SHA40.fullmatch(produced_sha):
            raise CandidatePlanError("produced_sha_invalid")
        if not isinstance(run_nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", run_nonce):
            raise CandidatePlanError("run_nonce_invalid")
        if not isinstance(patch_sha, str) or not _SHA64.fullmatch(patch_sha):
            raise CandidatePlanError("patch_sha256_invalid")
        if not isinstance(encoded, str):
            raise CandidatePlanError("patch_base64_missing")
        try:
            patch = base64.b64decode(encoded, validate=True)
        except (ValueError, base64.binascii.Error):
            raise CandidatePlanError("patch_base64_invalid") from None
        if not patch or len(patch) > 1_000_000 or hashlib.sha256(patch).hexdigest() != patch_sha:
            raise CandidatePlanError("patch_digest_or_size_invalid")

        task = task_catalog.get(logical_id)
        allowed = task.get("allowed_paths") if isinstance(task, dict) else None
        if not isinstance(allowed, list) or not allowed or not all(_safe_scope(p) for p in allowed):
            raise CandidatePlanError("task_allowlist_invalid")
        if not isinstance(changed_paths, list) or not changed_paths:
            raise CandidatePlanError("changed_paths_invalid")
        if any(not _safe_scope(path) for path in changed_paths) or len(changed_paths) != len(set(changed_paths)):
            raise CandidatePlanError("changed_paths_invalid")
        outside = sorted(
            path for path in changed_paths
            if not any(
                path == scope.rstrip("/") or path.startswith(scope.rstrip("/") + "/")
                for scope in allowed
            )
        )
        if outside:
            raise CandidatePlanError("changed_paths_outside_task_allowlist")
        # Independently bind the claimed changed-path list to the actual patch headers.
        patch_paths = []
        for line in patch.decode("utf-8", errors="strict").splitlines():
            if not line.startswith("diff --git "):
                continue
            match = re.fullmatch(r"diff --git a/(.+) b/(.+)", line)
            if not match or match.group(1) != match.group(2):
                raise CandidatePlanError("patch_path_header_invalid")
            patch_paths.append(match.group(1))
        if not patch_paths or len(patch_paths) != len(set(patch_paths)) or set(patch_paths) != set(changed_paths):
            raise CandidatePlanError("patch_changed_paths_mismatch")

        plans.append({
            "task_id": task_id,
            "lease_id": lease_id,
            # Worker produced_sha is provenance only; the published candidate
            # commit is created from this patch and receives a different SHA.
            "worker_produced_sha": produced_sha,
            "run_nonce": run_nonce,
            "base_sha": base_sha,
            "candidate_branch": f"rea-candidate/{source_run_id}/{task_id}",
            "patch_base64": encoded,
            "patch_sha256": patch_sha,
            "changed_paths": sorted(changed_paths),
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        })

    return {
        "status": "THREE_WORKER_CANDIDATES_PENDING_SIGNED_PUBLICATION_AUTHORIZATION",
        "source_run_id": source_run_id,
        "base_sha": base_sha,
        "candidates": plans,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }
