import json

from scripts import orca_multi_lease_admit as admission
from scripts.orca_github_multi_lease_store import MultiLeaseStoreError


def test_main_preserves_bounded_github_write_failure_diagnostics(monkeypatch, tmp_path, capsys):
    class FailingStore:
        def __init__(self, **kwargs):
            pass

        def load(self):
            raise MultiLeaseStoreError(
                'github_api_git_ref_update_http_403:'
                + json.dumps({
                    "message": "Resource not accessible by integration",
                    "documentation_url": "https://docs.github.com/rest",
                })
            )

    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    monkeypatch.setenv("ORCA_MULTI_LEASE_ADMISSION_TASKS_JSON", json.dumps([
        {"task_id": "task-refill-read-json-test-20261102"},
        {"task_id": "proposal-generator-unknown-goal-status-exclusion-regression-20261125"},
        {"task_id": "queue-progress-rejects-whitespace-only-task-id-20261204"},
    ]))
    monkeypatch.setenv("ORCA_MULTI_LEASE_ADMISSION_APPROVALS_JSON", json.dumps([
        {"approval_id": "approval-1"},
        {"approval_id": "approval-2"},
        {"approval_id": "approval-3"},
    ]))
    monkeypatch.setenv("ORCA_APPROVAL_PUBLIC_KEYS_JSON", "{}")
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog))
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("ORCA_STATE_BRANCH", "orca-state")
    monkeypatch.setenv("ORCA_MULTI_LEASE_STATE_PATH", "state/multi-lease-queue.json")
    monkeypatch.setattr(admission, "require_protected_branch", lambda **kwargs: None)
    monkeypatch.setattr(admission, "GitHubMultiLeaseStateStore", FailingStore)

    assert admission.main() == 2
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "BLOCKED"
    assert output["exception_type"] == "MultiLeaseStoreError"
    assert output["reason_code"] == "github_api_git_ref_update_http_403"
    assert output["diagnostic"]["github_message"] == "Resource not accessible by integration"
    assert output["diagnostic"]["documentation_url"] == "https://docs.github.com/rest"
    assert output["workers_started"] is False
    assert output["queue_write_authorized"] is False


def test_main_identifies_malformed_tasks_json_without_leaking_input(monkeypatch, capsys):
    monkeypatch.setenv("ORCA_MULTI_LEASE_ADMISSION_TASKS_JSON", '{"truncated":')
    monkeypatch.setenv("ORCA_MULTI_LEASE_ADMISSION_APPROVALS_JSON", "[]")

    assert admission.main() == 2
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "BLOCKED"
    assert output["reason_code"] == "orca_multi_lease_admission_tasks_json_invalid_json"
    assert output["exception_type"] == "AdmissionError"
    assert output["workers_started"] is False
    assert "truncated" not in json.dumps(output)


def test_main_identifies_malformed_approvals_json_without_leaking_input(monkeypatch, capsys):
    monkeypatch.setenv("ORCA_MULTI_LEASE_ADMISSION_TASKS_JSON", "[]")
    monkeypatch.setenv("ORCA_MULTI_LEASE_ADMISSION_APPROVALS_JSON", '{"secret":"partial')

    assert admission.main() == 2
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "BLOCKED"
    assert output["reason_code"] == "orca_multi_lease_admission_approvals_json_invalid_json"
    assert output["exception_type"] == "AdmissionError"
    assert output["workers_started"] is False
    assert "secret" not in json.dumps(output)
