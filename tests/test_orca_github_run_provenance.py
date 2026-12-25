import pytest

from scripts.orca_github_run_provenance import (
    SourceRunProvenanceError, verify_source_run_metadata, fetch_and_verify_source_run,
)


def _metadata(**overrides):
    value = {
        "id": 51696195918, "run_attempt": 1,
        "repository": {"full_name": "nonkun12/line-bot"},
        "path": ".github/workflows/orca-three-worker-goal-runtime.yml",
        "head_sha": "d" * 40, "status": "completed", "conclusion": "success",
    }
    value.update(overrides)
    return value


def test_authenticates_exact_completed_github_source_run():
    result = verify_source_run_metadata(
        _metadata(), repository="nonkun12/line-bot", run_id="51696195918",
        run_attempt=1,
        workflow_path=".github/workflows/orca-three-worker-goal-runtime.yml",
    )
    assert result == {
        "repository": "nonkun12/line-bot", "run_id": "51696195918",
        "run_attempt": "1",
        "workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
        "head_sha": "d" * 40, "status": "completed",
    }


@pytest.mark.parametrize("override", [
    {"id": 51696195919}, {"run_attempt": 2},
    {"repository": {"full_name": "attacker/line-bot"}},
    {"path": ".github/workflows/distributed-autonomous-loop.yml"},
    {"status": "in_progress"}, {"head_sha": "invalid"},
])
def test_rejects_mismatched_or_incomplete_github_run_metadata(override):
    with pytest.raises(SourceRunProvenanceError, match="source_run_github_metadata_mismatch"):
        verify_source_run_metadata(
            _metadata(**override), repository="nonkun12/line-bot",
            run_id="51696195918", run_attempt=1,
            workflow_path=".github/workflows/orca-three-worker-goal-runtime.yml",
        )


def test_rejects_invalid_expected_identity():
    with pytest.raises(SourceRunProvenanceError, match="source_run_expected_identity_invalid"):
        verify_source_run_metadata(
            _metadata(), repository="nonkun12/line-bot", run_id="51696195918",
            run_attempt=True,
            workflow_path=".github/workflows/orca-three-worker-goal-runtime.yml",
        )


def test_fetch_and_verify_fails_closed_on_api_error():
    def denied(*args, **kwargs):
        raise OSError("sensitive transport detail")
    with pytest.raises(SourceRunProvenanceError, match="source_run_github_metadata_unavailable"):
        fetch_and_verify_source_run(
            token="token", repository="nonkun12/line-bot", run_id="51696195918",
            run_attempt=1,
            workflow_path=".github/workflows/orca-three-worker-goal-runtime.yml",
            opener=denied,
        )


def test_parent_receipts_must_share_one_exact_source_run():
    from scripts.orca_github_run_provenance import authenticate_parent_source_run
    from scripts.orca_multi_lease_recovery import PARENT_TASK_IDS

    rows = [{
        "task_id": task_id, "source_repository": "nonkun12/line-bot",
        "source_run_id": "51696195918", "source_run_attempt": 1,
        "source_workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
    } for task_id in PARENT_TASK_IDS]
    state = {"results": rows}
    def unused(*args, **kwargs):
        raise AssertionError("mixed provenance must fail before API access")
    rows[2]["source_workflow"] = ".github/workflows/distributed-autonomous-loop.yml"
    with pytest.raises(SourceRunProvenanceError, match="source_run_parent_receipts_mixed"):
        authenticate_parent_source_run(
            state, token="token", repository="nonkun12/line-bot", opener=unused)
