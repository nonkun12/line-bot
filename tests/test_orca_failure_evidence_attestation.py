import io
import json
import zipfile

import pytest

from scripts.orca_failure_evidence_attestation import (
    SourceFailureAttestationError,
    verify_source_failure_attestation,
)


REPO = "nonkun12/line-bot"
RUN_ID = "51696195918"
SHA = "d7c487a57aa31a37dd280b7ac5e78d40434f7b2f"
TASK = "task-refill-read-json-test-20261102"
LEASE = "8b97ac4831caf991bb72be7b56231f795efbbd026976144b25dec64590fdf721"
WORKFLOW = ".github/workflows/orca-three-worker-goal-runtime.yml"


def _archive(*, status="FAILED", lease_id=LEASE):
    payload = {
        "claimed": 3,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
        "workers": {
            TASK: {"status": status, "lease_id": lease_id},
            "other-task-2": {"status": "FAILED", "lease_id": "2" * 64},
            "other-task-3": {"status": "FAILED", "lease_id": "3" * 64},
        },
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr(
            "orca-multi-lease-results.json",
            json.dumps(payload, sort_keys=True),
        )
    return buffer.getvalue()


def _verify(*, workflow=WORKFLOW, attempt=1, expected_attempt=1, sha=SHA, status="FAILED", lease_id=LEASE):
    calls = []

    def get_json(url, token):
        calls.append(url)
        if url.endswith(f"/actions/runs/{RUN_ID}"):
            return {
                "id": int(RUN_ID),
                "repository": {"full_name": REPO},
                "path": workflow,
                "run_attempt": attempt,
                "head_sha": sha,
            }
        if url.endswith(f"/actions/runs/{RUN_ID}/artifacts"):
            return {
                "artifacts": [{
                    "id": 123,
                    "name": f"orca-three-worker-results-{RUN_ID}-{attempt}",
                    "expired": False,
                    "archive_download_url":
                        f"https://api.github.com/repos/{REPO}/actions/artifacts/123/zip",
                }]
            }
        raise AssertionError("unexpected API URL")

    def get_bytes(url, token):
        assert url.endswith("/actions/artifacts/123/zip")
        return _archive(status=status, lease_id=lease_id)

    result = verify_source_failure_attestation(
        repository=REPO,
        worker_run_id=f"{RUN_ID}:1",
        task_id=TASK,
        base_sha=SHA,
        lease_id=LEASE,
        queue_evidence_sha256="c" * 64,
        gh_token="test-token",
        source_workflow_path=WORKFLOW,
        expected_run_attempt=expected_attempt,
        request_json=get_json,
        request_bytes=get_bytes,
    )
    return result, calls


def test_verifies_github_run_and_exact_failed_worker_artifact():
    result, calls = _verify()
    assert len(calls) == 2
    assert result["source_workflow_path"] == WORKFLOW
    assert result["task_id"] == TASK
    assert result["lease_id"] == LEASE
    assert result["worker_status"] == "FAILED"
    assert result["retry_authorized"] is False
    assert result["dispatch_authorized"] is False


def test_rejects_workflow_path_mismatch():
    with pytest.raises(SourceFailureAttestationError, match="attestation_source_identity_mismatch"):
        _verify(workflow=".github/workflows/distributed-autonomous-loop.yml")


def test_rejects_run_attempt_mismatch():
    with pytest.raises(SourceFailureAttestationError, match="attestation_source_identity_mismatch"):
        _verify(attempt=2, expected_attempt=1)


def test_rejects_worker_lease_mismatch():
    with pytest.raises(SourceFailureAttestationError, match="source_worker_failure_evidence_mismatch"):
        _verify(lease_id="9" * 64)


def test_rejects_non_failed_worker_artifact():
    with pytest.raises(SourceFailureAttestationError, match="source_worker_failure_evidence_mismatch"):
        _verify(status="SUCCEEDED")


def test_requires_exact_single_artifact_file():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as bundle:
        bundle.writestr("other.json", "{}")

    from scripts.orca_failure_evidence_attestation import _artifact_result
    with pytest.raises(SourceFailureAttestationError, match="source_artifact_file_set_invalid"):
        _artifact_result(data.getvalue())
