from __future__ import annotations

from scripts import rea_verification_wait as wait


SHA = "a" * 40
BRANCH = "rea-candidate/123"
RUN_ID = 456
DISPATCHED = "2026-12-02T00:00:00Z"


def _run(status="in_progress", conclusion=None):
    return {
        "id": RUN_ID,
        "path": ".github/workflows/rea-independent-verification.yml",
        "head_sha": SHA,
        "head_branch": BRANCH,
        "created_at": "2026-12-02T00:00:05Z",
        "repository": {"full_name": "nonkun12/line-bot"},
        "event": "workflow_dispatch",
        "status": status,
        "conclusion": conclusion,
    }


def test_wait_records_pass_as_pending_review_without_authority(monkeypatch):
    calls = {"count": 0}

    def api_get(url, token):
        if "/workflows/rea-independent-verification.yml/runs?" in url:
            return {"workflow_runs": [_run("completed", "success")]}
        return _run("completed", "success")

    def load(*args, **kwargs):
        calls["count"] += 1
        return (
            {
                "schema_version": 1,
                "run_id": RUN_ID,
                "verified_sha": SHA,
                "base_sha": "b" * 40,
                "test_outcome": "SUCCESS",
                "identity_outcome": "SUCCESS",
                "execution_authorized": False,
                "patch_authorized": False,
                "hold_clear_authorized": False,
                "merge_deploy_authorized": False,
            },
            _run("completed", "success"),
        )

    monkeypatch.setattr(wait, "_api_get", api_get)
    monkeypatch.setattr(wait, "load_independent_verification_for_sha", load)
    result = wait.wait_for_verifier(
        expected_sha=SHA, expected_branch=BRANCH,
        dispatched_after=DISPATCHED, token="test-token",
    )
    assert result["status"] == "VERIFIED_PENDING_REVIEW"
    assert result["verification_run_id"] == RUN_ID
    assert result["hold_clear_authorized"] is False
    assert result["recovery_ai_resume_authorized"] is False
    assert result["merge_deploy_authorized"] is False
    assert calls["count"] == 1


def test_wait_fails_closed_on_ambiguous_runs(monkeypatch):
    monkeypatch.setattr(
        wait, "_api_get",
        lambda url, token: {"workflow_runs": [_run(), {**_run(), "id": RUN_ID + 1}]},
    )
    result = wait.wait_for_verifier(
        expected_sha=SHA, expected_branch=BRANCH,
        dispatched_after=DISPATCHED, token="test-token",
    )
    assert result == {"status": "BLOCKED", "reason_code": "ambiguous_verifier_runs"}


def test_wait_fails_closed_on_failed_verifier(monkeypatch):
    monkeypatch.setattr(
        wait, "_api_get",
        lambda url, token: {"workflow_runs": [_run("completed", "failure")]}
        if "/workflows/rea-independent-verification.yml/runs?" in url
        else _run("completed", "failure"),
    )
    result = wait.wait_for_verifier(
        expected_sha=SHA, expected_branch=BRANCH,
        dispatched_after=DISPATCHED, token="test-token",
    )
    assert result["status"] == "BLOCKED"
    assert result["reason_code"] == "verifier_run_failed"


def test_wait_rejects_wrong_candidate_branch():
    try:
        wait.wait_for_verifier(
            expected_sha=SHA, expected_branch="main",
            dispatched_after=DISPATCHED, token="test-token",
        )
    except ValueError as exc:
        assert str(exc) == "candidate_branch_not_allowed"
    else:
        raise AssertionError("non-candidate branch must be rejected")



def test_wait_revalidates_event_from_exact_run_metadata(monkeypatch):
    def api_get(url, token):
        if "/workflows/rea-independent-verification.yml/runs?" in url:
            return {"workflow_runs": [_run()]}
        return {**_run(), "event": "push"}

    monkeypatch.setattr(wait, "_api_get", api_get)
    result = wait.wait_for_verifier(
        expected_sha=SHA, expected_branch=BRANCH,
        dispatched_after=DISPATCHED, token="test-token",
    )
    assert result == {
        "status": "BLOCKED",
        "reason_code": "verifier_run_identity_mismatch",
    }


def test_main_writes_blocked_evidence_when_wait_raises(monkeypatch, tmp_path):
    import json
    import sys

    output = tmp_path / "rea-result.json"
    monkeypatch.setattr(
        sys, "argv",
        ["rea_verification_wait.py", "--sha", SHA, "--branch", BRANCH,
         "--dispatched-after", DISPATCHED, "--output", str(output)],
    )
    monkeypatch.setenv("GH_TOKEN", "test-token")

    def fail_wait(**kwargs):
        raise OSError("temporary API failure")

    monkeypatch.setattr(wait, "wait_for_verifier", fail_wait)
    assert wait.main() == 1
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["status"] == "BLOCKED"
    assert result["reason_code"] == "verifier_wait_error"
    assert result["error_type"] == "OSError"
    assert result["recovery_ai_resume_authorized"] is False


def test_wait_observes_delayed_verifier_completion(monkeypatch):
    calls = {"list": 0, "metadata": 0, "receipt": 0}
    ticks = iter([0, 0, 1, 2, 3, 4])

    def api_get(url, token):
        if "/workflows/rea-independent-verification.yml/runs?" in url:
            calls["list"] += 1
            return {"workflow_runs": [_run("in_progress")]}
        calls["metadata"] += 1
        if calls["metadata"] == 1:
            return _run("in_progress")
        return _run("completed", "success")

    def load(*args, **kwargs):
        calls["receipt"] += 1
        return (
            {
                "schema_version": 1, "run_id": RUN_ID, "verified_sha": SHA,
                "base_sha": "b" * 40, "test_outcome": "SUCCESS",
                "identity_outcome": "SUCCESS", "execution_authorized": False,
                "patch_authorized": False, "hold_clear_authorized": False,
                "merge_deploy_authorized": False,
            },
            _run("completed", "success"),
        )

    monkeypatch.setattr(wait, "_api_get", api_get)
    monkeypatch.setattr(wait, "load_independent_verification_for_sha", load)
    monkeypatch.setattr(wait.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(wait.time, "sleep", lambda _seconds: None)

    result = wait.wait_for_verifier(
        expected_sha=SHA, expected_branch=BRANCH,
        dispatched_after=DISPATCHED, token="test-token",
        timeout_seconds=10, poll_seconds=1,
    )

    assert result["status"] == "VERIFIED_PENDING_REVIEW"
    assert calls["list"] == 1
    assert calls["metadata"] == 2
    assert calls["receipt"] == 1


def test_wait_times_out_when_dispatched_run_never_appears(monkeypatch):
    ticks = iter([0, 0, 2, 2])
    monkeypatch.setattr(wait, "_api_get", lambda url, token: {"workflow_runs": []})
    monkeypatch.setattr(wait.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(wait.time, "sleep", lambda _seconds: None)

    result = wait.wait_for_verifier(
        expected_sha=SHA, expected_branch=BRANCH,
        dispatched_after=DISPATCHED, token="test-token",
        timeout_seconds=1, poll_seconds=1,
    )

    assert result["status"] == "BLOCKED"
    assert result["reason_code"] == "verifier_run_discovery_timeout"
