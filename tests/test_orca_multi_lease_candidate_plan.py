from __future__ import annotations

import base64
import hashlib

import pytest

from scripts.orca_multi_lease_candidate_plan import (
    CandidatePlanError,
    build_three_worker_candidate_plan,
)


BASE = "a" * 40
def fixture():
    ids = ["task-alpha", "task-bravo", "task-charlie"]
    catalog = {"tasks": [
        {"id": task_id, "allowed_paths": ["tests/"]}
        for task_id in ids
    ]}
    workers = {}
    for index, task_id in enumerate(ids, 1):
        path = f"tests/test_worker_{index}.py"
        patch = f"diff --git a/{path} b/{path}\n".encode() + str(index).encode()
        workers[task_id] = {
            "status": "PROVISIONAL_PENDING_REA",
            "lease_id": f"{index:064x}",
            "produced_sha": f"{index:040x}",
            "run_nonce": f"{index:032x}",
            "patch_base64": base64.b64encode(patch).decode(),
            "patch_sha256": hashlib.sha256(patch).hexdigest(),
            "changed_paths": [f"tests/test_worker_{index}.py"],
        }
    return workers, catalog


def test_builds_exactly_three_task_scoped_candidate_refs_without_authority():
    workers, catalog = fixture()
    result = build_three_worker_candidate_plan(
        worker_results=workers, catalog=catalog, source_run_id=12345, base_sha=BASE,
    )
    assert result["status"] == "THREE_WORKER_CANDIDATES_PENDING_SIGNED_PUBLICATION_AUTHORIZATION"
    assert [row["candidate_branch"] for row in result["candidates"]] == [
        "rea-candidate/12345/task-alpha",
        "rea-candidate/12345/task-bravo",
        "rea-candidate/12345/task-charlie",
    ]
    assert all(row["base_sha"] == BASE for row in result["candidates"])
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_missing_worker_blocks_entire_plan():
    workers, catalog = fixture()
    del workers["task-charlie"]
    with pytest.raises(CandidatePlanError, match="exactly_three_worker_results_required"):
        build_three_worker_candidate_plan(
            worker_results=workers, catalog=catalog, source_run_id=12345, base_sha=BASE,
        )


def test_bad_patch_digest_blocks_entire_plan():
    workers, catalog = fixture()
    workers["task-bravo"]["patch_sha256"] = "0" * 64
    with pytest.raises(CandidatePlanError, match="patch_digest_or_size_invalid"):
        build_three_worker_candidate_plan(
            worker_results=workers, catalog=catalog, source_run_id=12345, base_sha=BASE,
        )


def test_changed_path_outside_exact_task_allowlist_blocks():
    workers, catalog = fixture()
    workers["task-alpha"]["changed_paths"] = ["scripts/unsafe.py"]
    with pytest.raises(CandidatePlanError, match="changed_paths_outside_task_allowlist"):
        build_three_worker_candidate_plan(
            worker_results=workers, catalog=catalog, source_run_id=12345, base_sha=BASE,
        )


def test_duplicate_lease_identity_blocks():
    workers, catalog = fixture()
    workers["task-bravo"]["lease_id"] = workers["task-alpha"]["lease_id"]
    with pytest.raises(CandidatePlanError, match="lease_id_invalid_or_reused"):
        build_three_worker_candidate_plan(
            worker_results=workers, catalog=catalog, source_run_id=12345, base_sha=BASE,
        )


def test_failed_worker_blocks_instead_of_publishing_partial_batch():
    workers, catalog = fixture()
    workers["task-charlie"]["status"] = "FAILED"
    with pytest.raises(CandidatePlanError, match="worker_not_provisional_pending_rea"):
        build_three_worker_candidate_plan(
            worker_results=workers, catalog=catalog, source_run_id=12345, base_sha=BASE,
        )



def test_patch_headers_must_match_changed_path_receipt():
    workers, catalog = fixture()
    patch = b"diff --git a/tests/not_the_receipt.py b/tests/not_the_receipt.py\n"
    workers["task-alpha"]["patch_base64"] = base64.b64encode(patch).decode()
    workers["task-alpha"]["patch_sha256"] = hashlib.sha256(patch).hexdigest()
    with pytest.raises(CandidatePlanError, match="patch_changed_paths_mismatch"):
        build_three_worker_candidate_plan(
            worker_results=workers, catalog=catalog, source_run_id=12345, base_sha=BASE,
        )


def test_source_run_id_must_fit_supported_branch_identity():
    workers, catalog = fixture()
    with pytest.raises(CandidatePlanError, match="source_run_id_invalid"):
        build_three_worker_candidate_plan(
            worker_results=workers, catalog=catalog, source_run_id=10**20, base_sha=BASE,
        )
