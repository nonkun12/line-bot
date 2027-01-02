from __future__ import annotations

import hashlib
import io
import json
import zipfile

import pytest

from core import rea_independent_verification_client as client
from core.rea_independent_verification import WORKFLOW_PATH

SHA = "a" * 40
RUN_ID = 987


def _archive():
    receipt = {
        "schema_version": 1,
        "run_id": RUN_ID,
        "verified_sha": SHA,
        "base_sha": "b" * 40,
        "test_outcome": "SUCCESS",
        "risk": "LOW",
        "rea_finding_count": 0,
        "rea_diff_sha256": "c" * 64,
        "identity_outcome": "SUCCESS",
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    buffer = io.BytesIO()
    diff_scan = {
        "schema_version": 1,
        "scanner": "rea-readonly-diff",
        "status": "PASS",
        "complete": True,
        "base_sha": "b" * 40,
        "target_sha": SHA,
        "diff_sha256": "c" * 64,
        "findings_count": 0,
        "findings": [],
    }
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("rea-independent-verification.json", json.dumps(receipt))
        archive.writestr("rea-diff-scan.json", json.dumps(diff_scan))
    return buffer.getvalue()


def test_client_downloads_only_exact_sha_run_bound_artifact(monkeypatch):
    archive = _archive()
    run = {
        "id": RUN_ID,
        "run_number": 22,
        "status": "completed",
        "conclusion": "success",
        "repository": {"full_name": "nonkun12/line-bot"},
        "path": WORKFLOW_PATH,
        "event": "push",
        "head_branch": "line-dev/987",
        "head_sha": SHA,
    }
    artifact = {
        "name": f"rea-independent-verification-{RUN_ID}",
        "expired": False,
        "archive_download_url": "https://api.github.com/archive.zip",
        "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
        "workflow_run": {"id": RUN_ID, "head_sha": SHA},
    }

    def fake_get(url, token, *, api=True):
        if "/actions/runs?" in url:
            return json.dumps({"workflow_runs": [run]}).encode()
        if url.endswith(f"/actions/runs/{RUN_ID}"):
            return json.dumps(run).encode()
        if url.endswith(f"/actions/runs/{RUN_ID}/artifacts?per_page=100"):
            return json.dumps({"artifacts": [artifact]}).encode()
        if url == artifact["archive_download_url"]:
            return archive
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(client, "_get", fake_get)
    receipt, metadata = client.load_independent_verification_for_sha(
        SHA, token="test-token", expected_run_id=RUN_ID, expected_branch="line-dev/987"
    )
    assert receipt["run_id"] == RUN_ID
    assert metadata["head_sha"] == SHA


def test_client_rejects_artifact_digest_mismatch(monkeypatch):
    archive = _archive()
    run = {
        "id": RUN_ID,
        "run_number": 22,
        "status": "completed",
        "conclusion": "success",
        "repository": {"full_name": "nonkun12/line-bot"},
        "path": WORKFLOW_PATH,
        "event": "push",
        "head_branch": "line-dev/987",
        "head_sha": SHA,
    }
    artifact = {
        "name": f"rea-independent-verification-{RUN_ID}",
        "expired": False,
        "archive_download_url": "https://api.github.com/archive.zip",
        "digest": "sha256:" + "0" * 64,
        "workflow_run": {"id": RUN_ID, "head_sha": SHA},
    }

    def fake_get(url, token, *, api=True):
        if "/actions/runs?" in url:
            return json.dumps({"workflow_runs": [run]}).encode()
        if url.endswith(f"/actions/runs/{RUN_ID}"):
            return json.dumps(run).encode()
        if url.endswith(f"/actions/runs/{RUN_ID}/artifacts?per_page=100"):
            return json.dumps({"artifacts": [artifact]}).encode()
        if url == artifact["archive_download_url"]:
            return archive
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(client, "_get", fake_get)
    receipt, metadata = client.load_independent_verification_for_sha(
        SHA, token="test-token", expected_run_id=RUN_ID, expected_branch="line-dev/987"
    )
    assert receipt is None
    assert metadata["id"] == RUN_ID


def test_client_requires_exact_sha_and_token(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert client.load_independent_verification_for_sha("not-a-sha", token="x", expected_run_id=RUN_ID) == (None, None)
    assert client.load_independent_verification_for_sha(SHA, token="") == (None, None)
    # SHA-only discovery is deliberately insufficient: a previous run for the
    # same candidate commit must never be mistaken for this dispatch.
    assert client.load_independent_verification_for_sha(SHA, token="x") == (None, None)


def test_client_rejects_run_id_or_branch_mismatch(monkeypatch):
    archive = _archive()
    run = {
        "id": RUN_ID, "run_number": 22, "status": "completed", "conclusion": "success",
        "repository": {"full_name": "nonkun12/line-bot"}, "path": WORKFLOW_PATH,
        "event": "push", "head_branch": "line-dev/987", "head_sha": SHA,
        "created_at": "2026-12-02T00:00:00Z",
    }
    artifact = {
        "name": f"rea-independent-verification-{RUN_ID}", "expired": False,
        "archive_download_url": "https://api.github.com/archive.zip",
        "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
        "workflow_run": {"id": RUN_ID, "head_sha": SHA},
    }
    def fake_get(url, token, *, api=True):
        if "/actions/runs?" in url: return json.dumps({"workflow_runs": [run]}).encode()
        if url.endswith(f"/actions/runs/{RUN_ID}"): return json.dumps(run).encode()
        if url.endswith(f"/actions/runs/{RUN_ID}/artifacts?per_page=100"): return json.dumps({"artifacts": [artifact]}).encode()
        if url == artifact["archive_download_url"]: return archive
        raise AssertionError(f"unexpected URL: {url}")
    monkeypatch.setattr(client, "_get", fake_get)
    assert client.load_independent_verification_for_sha(
        SHA, token="test-token", expected_run_id=RUN_ID + 1,
        expected_branch="line-dev/987"
    ) == (None, None)
    assert client.load_independent_verification_for_sha(
        SHA, token="test-token", expected_run_id=RUN_ID,
        expected_branch="rea-candidate/987"
    ) == (None, None)
    assert client.load_independent_verification_for_sha(
        SHA, token="test-token", expected_run_id=RUN_ID,
        expected_branch="line-dev/987", dispatched_after="2026-12-02T00:01:00Z"
    ) == (None, None)


def test_client_rejects_missing_or_expired_verifier_artifact(monkeypatch):
    run = {
        "id": RUN_ID,
        "run_number": 22,
        "status": "completed",
        "conclusion": "success",
        "repository": {"full_name": "nonkun12/line-bot"},
        "path": WORKFLOW_PATH,
        "event": "push",
        "head_branch": "line-dev/987",
        "head_sha": SHA,
        "created_at": "2026-12-02T00:00:05Z",
    }

    for artifacts in ([], [{
        "name": f"rea-independent-verification-{RUN_ID}",
        "expired": True,
        "archive_download_url": "https://api.github.com/archive.zip",
        "workflow_run": {"id": RUN_ID, "head_sha": SHA},
    }]):
        def fake_get(url, token, *, api=True):
            if "/actions/runs?" in url:
                return json.dumps({"workflow_runs": [run]}).encode()
            if url.endswith(f"/actions/runs/{RUN_ID}"):
                return json.dumps(run).encode()
            if url.endswith(f"/actions/runs/{RUN_ID}/artifacts?per_page=100"):
                return json.dumps({"artifacts": artifacts}).encode()
            raise AssertionError(f"unexpected URL: {url}")

        monkeypatch.setattr(client, "_get", fake_get)
        receipt, metadata = client.load_independent_verification_for_sha(
            SHA, token="test-token", expected_run_id=RUN_ID,
            expected_branch="line-dev/987",
        )
        assert receipt is None
        assert metadata["id"] == RUN_ID


def _provisional_task_files(tmp_path):
    task_id = "task-a"
    base_sha = "a" * 40
    produced_sha = "b" * 40
    provisional_path = tmp_path / "minimal-autonomous-loop.jsonl"
    marker_path = tmp_path / "rea-provisional-finalization.json"
    verification_path = tmp_path / "rea-verification-reconciliation.json"
    recovery_path = tmp_path / "recovery-ai-state.json"
    observation_path = tmp_path / "control-tower-history.jsonl"
    row = {
        "task_id": task_id,
        "status": "BLOCKED",
        "exit_code": 1,
        "failure_reason": "rea_artifact_hold",
        "finalization_state": "PROVISIONAL",
        "task_completed": False,
        "base_sha": base_sha,
        "produced_sha": produced_sha,
        "rea_artifact": {
            "status": "HOLD",
            "reason_code": "verification_incomplete",
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
        "recovery_ai": {"recorded": False},
        "control_tower": {"recorded": False},
    }
    marker = {
        "finalization_state": "PROVISIONAL",
        "task_id": task_id,
        "base_sha": base_sha,
        "produced_sha": produced_sha,
    }
    verification = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_sha": produced_sha,
        "candidate_branch": "rea-candidate/987",
        "verification_run_id": 987,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }
    provisional_path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    marker_path.write_text(json.dumps(marker) + "\n", encoding="utf-8")
    verification_path.write_text(json.dumps(verification) + "\n", encoding="utf-8")
    return {
        "task_id": task_id,
        "base_sha": base_sha,
        "produced_sha": produced_sha,
        "provisional_path": provisional_path,
        "marker_path": marker_path,
        "verification_path": verification_path,
        "recovery_path": recovery_path,
        "observation_path": observation_path,
    }


@pytest.mark.parametrize("seed_failure,expected_failures", [(False, 0), (True, 1)])
def test_verified_pending_review_creates_hold_without_incrementing_failure_count(
    tmp_path, seed_failure, expected_failures
):
    from scripts.rea_task_finalization import finalize_provisional_task
    from scripts.recovery_ai import RecoveryStore

    paths = _provisional_task_files(tmp_path)
    store = RecoveryStore(paths["recovery_path"])
    store.ensure_initialized()
    if seed_failure:
        store.record_failure(paths["task_id"], "timeout")

    result = finalize_provisional_task(
        paths["provisional_path"],
        paths["verification_path"],
        paths["recovery_path"],
        paths["observation_path"],
        wait_outcome="success",
        guard_outcome="success",
        marker_path=paths["marker_path"],
    )

    status = RecoveryStore(paths["recovery_path"]).task_status(paths["task_id"])
    assert result["status"] == "VERIFIED_PENDING_REVIEW"
    assert result["task_completed"] is False
    assert result["recovery_ai_hold_preserved"] is True
    assert status["held"] is True
    assert status["hold_reason"] == "independent_verification_pending_review"
    assert status["consecutive_failures"] == expected_failures
    assert status["last_decision_reason"] == "human_review_required"
    decision = result["recovery_ai_evidence"]["decision"]
    # One prior failure is not an active HOLD; verified pending review
    # must retain its own decision reason without incrementing that counter.
    assert decision["reason"] == "independent_verification_pending_review"
