from __future__ import annotations

import pytest

from scripts.rea_candidate_dispatch_identity import resolve_candidate_dispatch_base


BASE = "a" * 40
CANDIDATE = "b" * 40


def source_run(**overrides):
    row = {
        "id": 123456789,
        "repository": {"full_name": "nonkun12/line-bot"},
        "path": ".github/workflows/distributed-autonomous-loop.yml",
        "head_branch": "main",
        "event": "workflow_dispatch",
        "head_sha": BASE,
        "status": "in_progress",
        "conclusion": None,
    }
    row.update(overrides)
    return row


@pytest.mark.parametrize(
    "branch",
    [
        "rea-candidate/123456789",
        "rea-candidate/123456789/worker-a01",
        "rea-candidate/123456789/task_02",
    ],
)
def test_accepts_legacy_and_task_scoped_candidate_refs(branch):
    assert resolve_candidate_dispatch_base(
        source_run(),
        repository="nonkun12/line-bot",
        branch=branch,
        candidate_sha=CANDIDATE,
        parent_sha=BASE,
    ) == BASE


@pytest.mark.parametrize(
    "branch",
    [
        "rea-candidate/0/worker-a01",
        "rea-candidate/123456789/x",
        "rea-candidate/123456789/worker-a01/extra",
        "rea-candidate/123456789/UPPER",
        "rea-candidate/123456789/worker-a01;bad",
    ],
)
def test_rejects_malformed_candidate_refs(branch):
    with pytest.raises(ValueError, match="candidate_branch_invalid"):
        resolve_candidate_dispatch_base(
            source_run(),
            repository="nonkun12/line-bot",
            branch=branch,
            candidate_sha=CANDIDATE,
            parent_sha=BASE,
        )


def test_rejects_candidate_parent_not_equal_to_originating_loop_sha():
    with pytest.raises(ValueError, match="candidate_parent_source_sha_mismatch"):
        resolve_candidate_dispatch_base(
            source_run(),
            repository="nonkun12/line-bot",
            branch="rea-candidate/123456789/worker-a01",
            candidate_sha=CANDIDATE,
            parent_sha="c" * 40,
        )


def test_rejects_source_run_id_mismatch_for_worker_ref():
    with pytest.raises(ValueError, match="source_run_id_mismatch"):
        resolve_candidate_dispatch_base(
            source_run(),
            repository="nonkun12/line-bot",
            branch="rea-candidate/123456788/worker-a01",
            candidate_sha=CANDIDATE,
            parent_sha=BASE,
        )


def test_workflow_dispatch_accepts_explicit_task_scoped_candidate_branch():
    from pathlib import Path

    workflow = Path(".github/workflows/rea-independent-verification.yml").read_text(
        encoding="utf-8",
    )
    assert "candidate_branch:" in workflow
    assert "inputs.candidate_branch || github.ref_name" in workflow
    assert "inputs.expected_sha" in workflow
