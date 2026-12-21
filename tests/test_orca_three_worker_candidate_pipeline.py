from __future__ import annotations

import pytest

from scripts.orca_three_worker_candidate_pipeline import (
    ThreeWorkerCandidatePipelineError,
    build_candidate_plan_from_runtime,
)


def _patch(path: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n+++ b/{path}\n"
        "@@ -1 +1 @@\n-old\n+new\n"
    )


def _runtime():
    import base64
    import hashlib

    workers = {}
    catalog_tasks = []
    for n in range(1, 4):
        task_id = f"task-{n:02d}"
        path = f"tests/{task_id}.py"
        patch = _patch(path).encode()
        workers[task_id] = {
            "status": "PROVISIONAL_PENDING_REA",
            "lease_id": f"{n:064x}",
            "produced_sha": f"{n:040x}",
            "run_nonce": f"{n:032x}",
            "patch_base64": base64.b64encode(patch).decode(),
            "patch_sha256": hashlib.sha256(patch).hexdigest(),
            "changed_paths": [path],
        }
        catalog_tasks.append({"id": task_id, "allowed_paths": ["tests/"]})
    return {
        "status": "FINISHED_WITH_ISOLATED_RESULTS",
        "claimed": 3,
        "workers": workers,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }, {"tasks": catalog_tasks}


def test_binds_three_worker_runtime_to_exact_task_scoped_candidate_plan():
    runtime, catalog = _runtime()
    result = build_candidate_plan_from_runtime(
        runtime_result=runtime,
        catalog=catalog,
        source_run_id=12345,
        base_sha="a" * 40,
    )
    assert result["status"] == "THREE_WORKER_CANDIDATES_PENDING_SIGNED_PUBLICATION_AUTHORIZATION"
    assert [row["candidate_branch"] for row in result["candidates"]] == [
        "rea-candidate/12345/task-01",
        "rea-candidate/12345/task-02",
        "rea-candidate/12345/task-03",
    ]
    assert result["patch_authorized"] is False


def test_rejects_any_worker_failure_before_candidate_planning():
    runtime, catalog = _runtime()
    runtime["workers"]["task-02"]["status"] = "FAILED"
    with pytest.raises(ThreeWorkerCandidatePipelineError, match="candidate_plan_rejected"):
        build_candidate_plan_from_runtime(
            runtime_result=runtime,
            catalog=catalog,
            source_run_id=12345,
            base_sha="a" * 40,
        )


def test_rejects_runtime_authority_escalation():
    runtime, catalog = _runtime()
    runtime["patch_authorized"] = True
    with pytest.raises(ThreeWorkerCandidatePipelineError, match="runtime_authority_flag_not_false"):
        build_candidate_plan_from_runtime(
            runtime_result=runtime,
            catalog=catalog,
            source_run_id=12345,
            base_sha="a" * 40,
        )
