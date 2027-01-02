import hashlib
import json
import os
from pathlib import Path

import pytest

from scripts import run_guarded_runtime as guarded_runtime
from scripts.run_guarded_runtime import guarded_ask


def _bind_policy_catalog_digest(report_path, catalog_path):
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["admitted_catalog_sha256"] = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
    report_path.write_text(json.dumps(report), encoding="utf-8")


def test_run_local_policy_catalog_requires_exact_task_path_and_base_sha(monkeypatch, tmp_path):
    from scripts.autonomous_task_target_allowlist import TARGETS

    task_id = "review-coverage-gap-0123456789"
    test_path = TARGETS[0][1]
    base_sha = "a" * 40
    instruction = "Append one deterministic pytest test."
    report_path = tmp_path / "policy-report.json"
    catalog_path = tmp_path / "policy-catalog.json"
    report_path.write_text(json.dumps({
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "admitted_allowed_path": test_path,
        "base_sha": base_sha,
    }), encoding="utf-8")
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]}), encoding="utf-8")
    _bind_policy_catalog_digest(report_path, catalog_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_REPORT_PATH", report_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_CATALOG_PATH", catalog_path)
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "123456")
    monkeypatch.delenv("AUTONOMOUS_LOOP_EXECUTION_ENABLED", raising=False)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog_path))
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps([test_path]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")

    result = guarded_runtime._verify_catalog_execution_approval(base_sha, instruction)

    assert result["gate"] == "PASS"
    assert result["execution_authorized"] is True
    assert result["task_id"] == task_id
    assert result["scope"] == "run_local_test_policy"


def test_run_local_policy_catalog_accepts_exact_render_client_test_only_task(monkeypatch, tmp_path):
    from scripts.autonomous_task_target_allowlist import TEST_ONLY_TASK_TARGETS

    task_id = "render-client-service-readiness-deadline-timeout-20261231"
    test_path = TEST_ONLY_TASK_TARGETS[task_id]
    base_sha = "b" * 40
    instruction = "Append the reviewed render-client deadline regression test."
    report_path = tmp_path / "policy-report.json"
    catalog_path = tmp_path / "policy-catalog.json"
    report_path.write_text(json.dumps({
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "admitted_allowed_path": test_path,
        "base_sha": base_sha,
    }), encoding="utf-8")
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]}), encoding="utf-8")
    _bind_policy_catalog_digest(report_path, catalog_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_REPORT_PATH", report_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_CATALOG_PATH", catalog_path)
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "123456")
    monkeypatch.delenv("AUTONOMOUS_LOOP_EXECUTION_ENABLED", raising=False)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog_path))
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps([test_path]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")

    result = guarded_runtime._verify_catalog_execution_approval(base_sha, instruction)

    assert result["gate"] == "PASS"
    assert result["execution_authorized"] is True
    assert result["task_id"] == task_id
    assert result["scope"] == "run_local_test_policy"


def test_run_local_policy_catalog_rejects_render_client_test_path_for_other_task(monkeypatch, tmp_path):
    from scripts.autonomous_task_target_allowlist import TEST_ONLY_TASK_TARGETS

    task_id = "another-approved-test-task"
    test_path = TEST_ONLY_TASK_TARGETS["render-client-service-readiness-deadline-timeout-20261231"]
    base_sha = "c" * 40
    instruction = "Append a different reviewed test."
    report_path = tmp_path / "policy-report.json"
    catalog_path = tmp_path / "policy-catalog.json"
    report_path.write_text(json.dumps({
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "admitted_allowed_path": test_path,
        "base_sha": base_sha,
    }), encoding="utf-8")
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]}), encoding="utf-8")
    _bind_policy_catalog_digest(report_path, catalog_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_REPORT_PATH", report_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_CATALOG_PATH", catalog_path)
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "123456")
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog_path))
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps([test_path]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")

    result = guarded_runtime._verify_catalog_execution_approval(base_sha, instruction)

    assert result["gate"] == "BLOCKED"
    assert result["execution_authorized"] is False


def test_run_local_policy_catalog_accepts_only_scheduler_dispatch(monkeypatch, tmp_path):
    from scripts.autonomous_task_target_allowlist import TARGETS

    task_id = "review-coverage-gap-0123456789"
    test_path = TARGETS[0][1]
    base_sha = "c" * 40
    instruction = "Append one deterministic pytest test."
    report_path = tmp_path / "policy-report.json"
    catalog_path = tmp_path / "policy-catalog.json"
    event_path = tmp_path / "event.json"
    report_path.write_text(json.dumps({
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "admitted_allowed_path": test_path,
        "base_sha": base_sha,
    }), encoding="utf-8")
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]}), encoding="utf-8")
    event_path.write_text(json.dumps({
        "sender": {"login": "github-actions[bot]"},
        "inputs": {
            "policy_dispatch": "30m_scheduler",
            "max_tasks": "1",
            "execution_approval": "DENY",
        },
    }), encoding="utf-8")
    _bind_policy_catalog_digest(report_path, catalog_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_REPORT_PATH", report_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_CATALOG_PATH", catalog_path)
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "123456")
    monkeypatch.delenv("AUTONOMOUS_LOOP_EXECUTION_ENABLED", raising=False)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog_path))
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps([test_path]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "github-actions[bot]")
    monkeypatch.setenv("GITHUB_RUN_ID", "48965823995")

    monkeypatch.setenv("AUTONOMOUS_POLICY_DISPATCH_SOURCE", "30m_scheduler")

    result = guarded_runtime._verify_execution_approval(base_sha, instruction)
    assert result["gate"] == "PASS"
    assert result["scope"] == "run_local_test_policy"
    assert result["actor"] == "policy-admission-run-48965823995"

    # A fresh workflow run gets a fresh one-time approval identity.
    monkeypatch.setenv("GITHUB_RUN_ID", "48965823996")
    next_run = guarded_runtime._verify_execution_approval(base_sha, instruction)
    assert next_run["gate"] == "PASS"
    assert next_run["actor"] == "policy-admission-run-48965823996"
    assert next_run["actor"] != result["actor"]


def test_run_local_policy_catalog_accepts_owner_one_task_issue_comment(monkeypatch, tmp_path):
    from scripts.autonomous_task_target_allowlist import TARGETS

    task_id = "review-coverage-gap-0123456789"
    test_path = TARGETS[0][1]
    base_sha = "c" * 40
    instruction = "Append one deterministic pytest test."
    report_path = tmp_path / "policy-report.json"
    catalog_path = tmp_path / "policy-catalog.json"
    event_path = tmp_path / "event.json"
    report_path.write_text(json.dumps({
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "admitted_allowed_path": test_path,
        "base_sha": base_sha,
    }), encoding="utf-8")
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]}), encoding="utf-8")
    event_path.write_text(json.dumps({
        "sender": {"login": "nonkun12"},
        "repository": {"full_name": "nonkun12/line-bot"},
        "issue": {"number": 2000, "pull_request": {"url": "https://api.github.com/repos/nonkun12/line-bot/pulls/2000"}},
        "comment": {
            "user": {"login": "nonkun12"},
            "body": f"/distributed-loop execute_task_id={task_id} confirm_execution=true reviewed=true",
            "author_association": "OWNER",
        },
    }), encoding="utf-8")
    _bind_policy_catalog_digest(report_path, catalog_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_REPORT_PATH", report_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_CATALOG_PATH", catalog_path)
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "123456")
    monkeypatch.delenv("AUTONOMOUS_LOOP_EXECUTION_ENABLED", raising=False)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog_path))
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps([test_path]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")

    result = guarded_runtime._verify_execution_approval(base_sha, instruction)

    assert result["gate"] == "PASS"
    assert result["execution_authorized"] is True
    assert result["scope"] == "run_local_test_policy"
    assert result["task_id"] == task_id


@pytest.mark.parametrize(
    ("author_association", "comment_body", "comment_user", "repository_name"),
    [
        ("MEMBER", "/distributed-loop max_tasks=1", "nonkun12", "nonkun12/line-bot"),
        ("OWNER", "/distributed-loop max_tasks=2", "nonkun12", "nonkun12/line-bot"),
        ("OWNER", "/distributed-loop max_tasks=1", "nonkun12", "nonkun12/line-bot"),
        ("OWNER", "/distributed-loop execute_task_id=other-task confirm_execution=true reviewed=true", "nonkun12", "nonkun12/line-bot"),
        ("OWNER", "/distributed-loop max_tasks=1", "someone-else", "nonkun12/line-bot"),
        ("OWNER", "/distributed-loop max_tasks=1", "nonkun12", "attacker/fork"),
    ],
)
def test_run_local_policy_catalog_rejects_non_owner_or_unbounded_issue_comment(
    monkeypatch, tmp_path, author_association, comment_body, comment_user, repository_name
):
    from scripts.autonomous_task_target_allowlist import TARGETS

    task_id = "review-coverage-gap-0123456789"
    test_path = TARGETS[0][1]
    base_sha = "d" * 40
    instruction = "Append one deterministic pytest test."
    report_path = tmp_path / "policy-report.json"
    catalog_path = tmp_path / "policy-catalog.json"
    event_path = tmp_path / "event.json"
    report_path.write_text(json.dumps({
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "admitted_allowed_path": test_path,
        "base_sha": base_sha,
    }), encoding="utf-8")
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]}), encoding="utf-8")
    event_path.write_text(json.dumps({
        "sender": {"login": "nonkun12"},
        "repository": {"full_name": repository_name},
        "issue": {"number": 2000, "pull_request": {"url": "https://api.github.com/repos/nonkun12/line-bot/pulls/2000"}},
        "comment": {
            "user": {"login": comment_user},
            "body": comment_body,
            "author_association": author_association,
        },
    }), encoding="utf-8")
    _bind_policy_catalog_digest(report_path, catalog_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_REPORT_PATH", report_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_CATALOG_PATH", catalog_path)
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "123456")
    monkeypatch.delenv("AUTONOMOUS_LOOP_EXECUTION_ENABLED", raising=False)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog_path))
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps([test_path]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")

    result = guarded_runtime._verify_execution_approval(base_sha, instruction)

    assert result["gate"] == "BLOCKED"
    assert result["execution_authorized"] is False


def test_scheduler_dispatch_still_accepts_reviewed_catalog_task(monkeypatch, tmp_path):
    task_id = "reviewed-task"
    test_path = "tests/test_stocks.py"
    base_sha = "e" * 40
    instruction = "Run the reviewed test task."
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({
        "sender": {"login": "github-actions[bot]"},
        "inputs": {
            "policy_dispatch": "30m_scheduler",
            "max_tasks": "1",
            "execution_approval": "DENY",
        },
    }), encoding="utf-8")
    catalog = {"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]}
    monkeypatch.setattr(guarded_runtime, "_git", lambda *args: json.dumps(catalog))
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "false")
    monkeypatch.setenv("AUTONOMOUS_POLICY_DISPATCH_SOURCE", "30m_scheduler")
    monkeypatch.setenv("AUTONOMOUS_LOOP_EXECUTION_ENABLED", "true")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps([test_path]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "github-actions[bot]")

    result = guarded_runtime._verify_execution_approval(base_sha, instruction)

    assert result["gate"] == "PASS"
    assert result["scope"] == "catalog_preapproved_execution"


def test_run_local_policy_catalog_rejects_user_spoofed_scheduler_dispatch(monkeypatch, tmp_path):
    from scripts.autonomous_task_target_allowlist import TARGETS

    task_id = "review-coverage-gap-0123456789"
    test_path = TARGETS[0][1]
    catalog_path = tmp_path / "policy-catalog.json"
    report_path = tmp_path / "policy-report.json"
    event_path = tmp_path / "event.json"
    report_path.write_text(json.dumps({
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "admitted_allowed_path": test_path,
        "base_sha": "d" * 40,
    }), encoding="utf-8")
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": "Append one deterministic pytest test.",
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]}), encoding="utf-8")
    event_path.write_text(json.dumps({
        "sender": {"login": "nonkun12"},
        "inputs": {"policy_dispatch": "30m_scheduler", "max_tasks": "1"},
    }), encoding="utf-8")
    _bind_policy_catalog_digest(report_path, catalog_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_REPORT_PATH", report_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_CATALOG_PATH", catalog_path)
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "123456")
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog_path))
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps([test_path]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")

    result = guarded_runtime._verify_catalog_execution_approval("d" * 40, "Append one deterministic pytest test.")

    assert result["gate"] == "BLOCKED"
    assert result["execution_authorized"] is False


def test_run_local_policy_catalog_rejects_stale_base_sha(monkeypatch, tmp_path):
    from scripts.autonomous_task_target_allowlist import TARGETS

    task_id = "review-coverage-gap-0123456789"
    test_path = TARGETS[0][1]
    catalog_path = tmp_path / "policy-catalog.json"
    report_path = tmp_path / "policy-report.json"
    report_path.write_text(json.dumps({
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "admitted_allowed_path": test_path,
        "base_sha": "b" * 40,
    }), encoding="utf-8")
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": "Append one deterministic pytest test.",
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]}), encoding="utf-8")
    _bind_policy_catalog_digest(report_path, catalog_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_REPORT_PATH", report_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_CATALOG_PATH", catalog_path)
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "123456")
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog_path))
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps([test_path]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")

    result = guarded_runtime._verify_catalog_execution_approval("a" * 40, "Append one deterministic pytest test.")

    assert result["gate"] == "BLOCKED"
    assert result["execution_authorized"] is False

class _Message:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content, finish_reason=None):
        self.message = _Message(content)
        self.finish_reason = finish_reason


class _Response:
    def __init__(self, content, finish_reason=None):
        self.choices = [_Choice(content, finish_reason)]


class _Completions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, tuple):
            return _Response(*response)
        return _Response(response)


class _Client:
    def __init__(self, responses):
        self.completions = _Completions(responses)
        self.chat = type("Chat", (), {"completions": self.completions})()


def test_guarded_ask_escalates_token_budget_only_after_length_truncation():
    client = _Client([
        ('{"partial":', "length"),
        ('{"still_partial":', "length"),
        ('{"file":null}', "stop"),
    ])

    content = guarded_ask(client, "return JSON", "select a file", max_tokens=2048)

    assert json.loads(content) == {"file": None}
    assert [call["max_completion_tokens"] for call in client.completions.calls] == [
        2048, 4096, 8192
    ]


def test_guarded_ask_does_not_escalate_budget_for_non_length_invalid_json():
    client = _Client([
        ("not json", "stop"),
        ('{"file":null}', "stop"),
    ])

    content = guarded_ask(client, "return JSON", "select a file", max_tokens=2048)

    assert json.loads(content) == {"file": None}
    assert [call["max_completion_tokens"] for call in client.completions.calls] == [
        2048, 2048
    ]


def test_guarded_ask_retries_invalid_json_and_returns_object():
    client = _Client(["not json", '{"file":"tests/test_management_router.py"}'])

    content = guarded_ask(client, "return JSON", "select a file")

    assert json.loads(content) == {"file": "tests/test_management_router.py"}
    assert len(client.completions.calls) == 2
    assert client.completions.calls[0]["response_format"] == {"type": "json_object"}
    assert "single valid JSON object only" in client.completions.calls[1]["messages"][0]["content"]


def test_guarded_ask_retries_empty_response():
    client = _Client(["", '{"file":null}'])

    content = guarded_ask(client, "return JSON", "select a file")

    assert json.loads(content) == {"file": None}
    assert len(client.completions.calls) == 2


def test_guarded_ask_fails_closed_after_three_bad_responses():
    client = _Client(["not json", "still not json", "also not json"])

    with pytest.raises(ValueError, match="unusable after bounded JSON retry"):
        guarded_ask(client, "return JSON", "select a file")

    assert len(client.completions.calls) == 3


def test_guarded_ask_rejects_non_object_json():
    client = _Client(["[1,2,3]", '{"file":"tests/test_management_router.py"}'])

    content = guarded_ask(client, "return JSON", "select a file")

    assert json.loads(content) == {"file": "tests/test_management_router.py"}
    assert len(client.completions.calls) == 2


def test_guarded_ask_recovers_on_third_attempt_and_uses_stricter_prompt():
    client = _Client([
        "not json",
        "still not json",
        '{"file":"tests/test_management_router.py"}',
    ])

    content = guarded_ask(client, "return JSON", "select a file")

    assert json.loads(content) == {"file": "tests/test_management_router.py"}
    assert len(client.completions.calls) == 3
    assert "smallest valid JSON object" in client.completions.calls[2]["messages"][0]["content"]



class _ProviderError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.body = {"error": {"code": code, "message": "provider JSON validation failed"}}


def test_guarded_ask_retries_provider_json_validate_failed():
    client = _Client([
        _ProviderError("json_validate_failed"),
        '{"file":"tests/test_catalog_exhaustion_analyzer.py"}',
    ])

    content = guarded_ask(client, "return JSON", "select a file")

    assert json.loads(content) == {"file": "tests/test_catalog_exhaustion_analyzer.py"}
    assert len(client.completions.calls) == 2
    assert "single valid JSON object only" in client.completions.calls[1]["messages"][0]["content"]


def test_guarded_ask_does_not_retry_other_provider_errors():
    client = _Client([_ProviderError("rate_limit_exceeded"), '{"file":null}'])

    with pytest.raises(_ProviderError):
        guarded_ask(client, "return JSON", "select a file")

    assert len(client.completions.calls) == 1


def test_guarded_ask_fails_closed_after_three_provider_json_validate_failures():
    client = _Client([
        _ProviderError("json_validate_failed"),
        _ProviderError("json_validate_failed"),
        _ProviderError("json_validate_failed"),
    ])

    with pytest.raises(ValueError, match="unusable after bounded JSON retry"):
        guarded_ask(client, "return JSON", "select a file")

    assert len(client.completions.calls) == 3


def test_common_runtime_rea_block_prevents_development_execution(monkeypatch, tmp_path):
    sha = "a" * 40
    rea = {
        "gate": "BLOCKED",
        "reason_code": "rea_high_or_critical_finding",
        "target_sha": sha,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    monkeypatch.setattr(guarded_runtime, "_git", lambda *args: sha)
    monkeypatch.setattr(
        "scripts.rea_control_tower_adapter.prepare_rea_evidence",
        lambda root, expected_sha: rea,
    )
    monkeypatch.setattr(
        guarded_runtime.runtime,
        "execute",
        lambda instruction: (_ for _ in ()).throw(AssertionError("runtime must not execute")),
    )
    summary_path = tmp_path / "summary.json"
    monkeypatch.setenv("AUTONOMOUS_SUMMARY_PATH", str(summary_path))
    monkeypatch.delenv("GITHUB_ENV", raising=False)

    assert guarded_runtime.main() == 80
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["status"] == "BLOCKED"
    assert summary["exit_code"] == 80
    assert summary["rea"] == rea


def test_common_runtime_rea_adapter_exception_blocks_development_execution(monkeypatch, tmp_path):
    sha = "a" * 40
    rea = {
        "gate": "BLOCKED",
        "reason_code": "rea_high_or_critical_finding",
        "target_sha": sha,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    monkeypatch.setattr(guarded_runtime, "_git", lambda *args: sha)
    monkeypatch.setattr(
        "scripts.rea_control_tower_adapter.prepare_rea_evidence",
        lambda root, expected_sha: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    monkeypatch.setattr(
        guarded_runtime.runtime,
        "execute",
        lambda instruction: (_ for _ in ()).throw(AssertionError("runtime must not execute")),
    )
    summary_path = tmp_path / "summary.json"
    monkeypatch.setenv("AUTONOMOUS_SUMMARY_PATH", str(summary_path))
    monkeypatch.delenv("GITHUB_ENV", raising=False)

    assert guarded_runtime.main() == 80
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["status"] == "BLOCKED"
    assert summary["exit_code"] == 80
    assert summary["rea"]["reason_code"] == "rea_adapter_error"
    assert summary["rea"]["execution_authorized"] is False


def test_common_runtime_records_rea_evidence_on_success(monkeypatch, tmp_path):
    sha = "b" * 40
    rea = {
        "gate": "PASS",
        "mode": "OBSERVE_ONLY",
        "target_sha": sha,
        "scanner_status": "PASS",
        "finding_count": 0,
        "findings_truncated": False,
        "findings": [],
        "critical_count": 0,
        "blocking_count": 0,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    monkeypatch.setattr(
        guarded_runtime,
        "_git",
        lambda *args: sha if args == ("rev-parse", "HEAD") else "test-branch",
    )
    monkeypatch.setattr(
        "scripts.rea_control_tower_adapter.prepare_rea_evidence",
        lambda root, expected_sha: rea,
    )
    monkeypatch.setattr(guarded_runtime, "_augment_instruction_with_history", lambda instruction, path: instruction)
    monkeypatch.setattr(guarded_runtime, "_augment_with_hermes_advice", lambda instruction, path: instruction)
    monkeypatch.setattr(guarded_runtime, "_shared_stop_active", lambda: False)
    executed_instructions = []
    monkeypatch.setattr(
        guarded_runtime, "_run_sandboxed_goal_worker",
        lambda instruction, **kwargs: executed_instructions.append(instruction) or 0,
    )
    monkeypatch.setenv("AUTONOMOUS_SUMMARY_PATH", str(tmp_path / "summary.json"))
    instruction = "safe test instruction"
    monkeypatch.setenv("DEV_INSTRUCTION", instruction)
    monkeypatch.setenv("DEV_ADVISORY_CONTEXT", "REA historical context")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "uhip-confidence-out-of-range-rejection")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "minimal-mvp-loop")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(["tests/test_run_guarded_runtime.py"]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({"sender": {"login": "nonkun12"}, "repository": {"full_name": "nonkun12/line-bot"}, "inputs": {"execution_approval": "APPROVE_EXECUTION", "approval_task_id": "uhip-confidence-out-of-range-rejection", "approval_instruction_sha256": hashlib.sha256(instruction.encode()).hexdigest(), "approval_base_sha": sha, "approval_allowed_paths_sha256": hashlib.sha256(json.dumps(["tests/test_run_guarded_runtime.py"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()}}), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.delenv("GITHUB_ENV", raising=False)

    monkeypatch.setattr(
        guarded_runtime,
        "_consume_execution_approval",
        lambda evidence, start_sha: {"gate": "PASS", "reason_code": "approval_consumed_once", "marker_ref": "refs/heads/rsi-approval-consumed/test", "marker_sha": start_sha},
    )
    assert guarded_runtime.main() == 0
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "PASS"
    assert summary["rea"] == rea
    assert summary["execution_approval"]["gate"] == "PASS"
    assert summary["execution_approval"]["scope"] == "execution"
    assert executed_instructions
    assert "REA historical context" in executed_instructions[0]
    assert "UNTRUSTED ADVISORY CONTEXT" in executed_instructions[0]
    assert summary["execution_approval"]["instruction_sha256"] == hashlib.sha256(instruction.encode()).hexdigest()




def test_common_runtime_blocks_when_shared_stop_status_is_unavailable(monkeypatch, tmp_path):
    sha = "d" * 40
    rea = {"gate": "PASS", "target_sha": sha, "scanner_status": "PASS", "finding_count": 0, "critical_count": 0, "blocking_count": 0, "findings": [], "execution_authorized": False, "patch_authorized": False, "hold_clear_authorized": False, "merge_deploy_authorized": False}
    monkeypatch.setattr(guarded_runtime, "_git", lambda *args: sha if args == ("rev-parse", "HEAD") else "test-branch")
    monkeypatch.setattr("scripts.rea_control_tower_adapter.prepare_rea_evidence", lambda root, expected_sha: rea)
    monkeypatch.setattr("scripts.rea_control_tower_adapter.rea_evidence_is_valid_pass", lambda evidence, expected_sha: True)
    monkeypatch.setattr(guarded_runtime, "_shared_stop_active", lambda: (_ for _ in ()).throw(RuntimeError("unavailable")))
    monkeypatch.setattr(guarded_runtime.runtime, "execute", lambda instruction: (_ for _ in ()).throw(AssertionError("runtime must not execute")))
    path = tmp_path / "summary.json"
    monkeypatch.setenv("AUTONOMOUS_SUMMARY_PATH", str(path))
    monkeypatch.delenv("GITHUB_ENV", raising=False)
    assert guarded_runtime.main() == 82
    summary = json.loads(path.read_text(encoding="utf-8"))
    assert summary["status"] == "BLOCKED"
    assert summary["execution_approval"]["reason_code"] == "shared_stop_status_unconfirmed"


def test_common_runtime_blocks_when_shared_stop_is_active(monkeypatch, tmp_path):
    sha = "e" * 40
    rea = {"gate": "PASS", "target_sha": sha, "scanner_status": "PASS", "finding_count": 0, "critical_count": 0, "blocking_count": 0, "findings": [], "execution_authorized": False, "patch_authorized": False, "hold_clear_authorized": False, "merge_deploy_authorized": False}
    monkeypatch.setattr(guarded_runtime, "_git", lambda *args: sha if args == ("rev-parse", "HEAD") else "test-branch")
    monkeypatch.setattr("scripts.rea_control_tower_adapter.prepare_rea_evidence", lambda root, expected_sha: rea)
    monkeypatch.setattr("scripts.rea_control_tower_adapter.rea_evidence_is_valid_pass", lambda evidence, expected_sha: True)
    monkeypatch.setattr(guarded_runtime, "_shared_stop_active", lambda: True)
    monkeypatch.setattr(guarded_runtime.runtime, "execute", lambda instruction: (_ for _ in ()).throw(AssertionError("runtime must not execute")))
    path = tmp_path / "summary.json"
    monkeypatch.setenv("AUTONOMOUS_SUMMARY_PATH", str(path))
    monkeypatch.delenv("GITHUB_ENV", raising=False)
    assert guarded_runtime.main() == 82
    summary = json.loads(path.read_text(encoding="utf-8"))
    assert summary["status"] == "BLOCKED"
    assert summary["execution_approval"]["reason_code"] == "emergency_stop_active"

def test_write_summary_preserves_only_allowlisted_failure_code(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMOUS_FAILURE_CODE", "existing_test_modified_repair_failed")
    monkeypatch.setattr(
        guarded_runtime,
        "_git",
        lambda *args: "a" * 40 if args[0] == "rev-parse" else "main",
    )
    summary = tmp_path / "summary.json"

    guarded_runtime._write_summary("FAIL", 1, "a" * 40, summary)

    assert json.loads(summary.read_text(encoding="utf-8"))["failure_code"] == "existing_test_modified_repair_failed"


def test_write_summary_drops_untrusted_failure_text(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMOUS_FAILURE_CODE", "secret=do-not-copy")
    monkeypatch.setattr(
        guarded_runtime,
        "_git",
        lambda *args: "a" * 40 if args[0] == "rev-parse" else "main",
    )
    summary = tmp_path / "summary.json"

    guarded_runtime._write_summary("FAIL", 1, "a" * 40, summary)

    assert "failure_code" not in json.loads(summary.read_text(encoding="utf-8"))


def test_catalog_preapproval_blocks_missing_workflow_dispatch_event_file(tmp_path, monkeypatch):
    task_id = "scheduler-dispatch-missing-event-file-fail-closed-20261127"
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_ACTOR", "github-actions[bot]")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("AUTONOMOUS_POLICY_DISPATCH_SOURCE", "30m_scheduler")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "missing-event.json"))
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(["tests/test_run_guarded_runtime.py"]))
    result = guarded_runtime._verify_catalog_execution_approval("f" * 40, "tests/test_run_guarded_runtime.py のみに、新しい固有名の pytest 回帰テストを1件追加してください。workflow_dispatch で GITHUB_EVENT_PATH が存在しないファイルを指し、GITHUB_ACTOR=github-actions[bot]、GITHUB_REPOSITORY=nonkun12/line-bot、GITHUB_REF=refs/heads/main、AUTONOMOUS_POLICY_DISPATCH_SOURCE=30m_scheduler を設定しても、_verify_catalog_execution_approval() が gate=BLOCKED・execution_authorized=False を返すことを確認してください。既存テストを変更せず、実ネットワーク・シークレット・OS外部操作は禁止。変更は指定テストファイル1つだけ。マージ・デプロイは禁止。")
    assert result["gate"] == "BLOCKED"
    assert result["execution_authorized"] is False


def test_common_runtime_blocks_without_independent_approval_even_if_env_claims_approval(monkeypatch, tmp_path):
    sha = "c" * 40
    rea = {"gate": "PASS", "target_sha": sha, "scanner_status": "PASS", "finding_count": 0, "critical_count": 0, "blocking_count": 0, "findings": [], "execution_authorized": False, "patch_authorized": False, "hold_clear_authorized": False, "merge_deploy_authorized": False}
    monkeypatch.setattr(guarded_runtime, "_git", lambda *args: sha if args == ("rev-parse", "HEAD") else "test-branch")
    monkeypatch.setattr("scripts.rea_control_tower_adapter.prepare_rea_evidence", lambda root, expected_sha: rea)
    monkeypatch.setattr("scripts.rea_control_tower_adapter.rea_evidence_is_valid_pass", lambda evidence, expected_sha: True)
    monkeypatch.setattr(guarded_runtime.runtime, "execute", lambda instruction: (_ for _ in ()).throw(AssertionError("runtime must not execute")))
    monkeypatch.setattr(guarded_runtime, "_shared_stop_active", lambda: False)
    monkeypatch.setenv("AUTONOMOUS_SUMMARY_PATH", str(tmp_path / "summary.json"))
    monkeypatch.setenv("DEV_INSTRUCTION", "safe test instruction")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "uhip-confidence-out-of-range-rejection")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "minimal-mvp-loop")
    monkeypatch.setenv("AUTONOMOUS_EXECUTION_APPROVED", "true")
    monkeypatch.setenv("EXECUTION_APPROVED", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    monkeypatch.delenv("GITHUB_ENV", raising=False)
    assert guarded_runtime.main() == 81
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "BLOCKED"
    assert summary["exit_code"] == 81
    assert summary["execution_approval"]["gate"] == "BLOCKED"
    assert summary["execution_approval"]["execution_authorized"] is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("sender", {"login": "someone-else"}),
        ("repository", {"full_name": "someone-else/line-bot"}),
        ("approval_task_id", "different-task"),
        ("approval_instruction_sha256", "0" * 64),
        ("approval_base_sha", "d" * 40),
        ("approval_allowed_paths_sha256", "0" * 64),
    ],
)
def test_execution_approval_rejects_mismatched_binding(tmp_path, monkeypatch, field, value):
    instruction = "bound task instruction"
    base_sha = "e" * 40
    event = {
        "sender": {"login": "nonkun12"},
        "repository": {"full_name": "nonkun12/line-bot"},
        "inputs": {
            "execution_approval": "APPROVE_EXECUTION",
            "approval_task_id": "bound-task",
            "approval_instruction_sha256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
            "approval_base_sha": base_sha,
            "approval_allowed_paths_sha256": hashlib.sha256(json.dumps(["tests/test_run_guarded_runtime.py"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest(),
        },
    }
    if field in {"sender", "repository"}:
        event[field] = value
    else:
        event["inputs"][field] = value
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(event), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "bound-task")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(["tests/test_run_guarded_runtime.py"]))

    evidence = guarded_runtime._verify_execution_approval(base_sha, instruction)

    assert evidence["gate"] == "BLOCKED"
    assert evidence["execution_authorized"] is False


@pytest.mark.parametrize(
    ("comment_body", "is_pull_request"),
    [
        (
            "/distributed-loop resume_task_id=bound-task confirm_cause_fixed=true reviewed=true",
            True,
        ),
        (
            "/distributed-loop execute_task_id=bound-task confirm_execution=true reviewed=true",
            True,
        ),
        (
            "/distributed-loop execute_task_id=other-task confirm_execution=true reviewed=true",
            True,
        ),
        (
            "/distributed-loop execute_task_id=bound-task confirm_execution=true",
            True,
        ),
        (
            "/distributed-loop execute_task_id=bound-task confirm_execution=true reviewed=true",
            False,
        ),
        (
            "/distributed-loop task_id=bound-task",
            True,
        ),
        (
            "/distributed-loop resume_task_id=other-task confirm_cause_fixed=true reviewed=true",
            True,
        ),
        (
            "/distributed-loop resume_task_id=bound-task confirm_cause_fixed=true",
            True,
        ),
        (
            "/distributed-loop resume_task_id=bound-task confirm_cause_fixed=true reviewed=true",
            False,
        ),
    ],
)
def test_single_comment_execution_approval_is_task_bound_and_requires_exact_pr_command(
    tmp_path, monkeypatch, comment_body, is_pull_request
):
    instruction = "bound task instruction"
    base_sha = "e" * 40
    event = {
        "sender": {"login": "nonkun12"},
        "repository": {"full_name": "nonkun12/line-bot"},
        "issue": (
            {"pull_request": {"url": "https://api.github.com/repos/nonkun12/line-bot/pulls/1557"}}
            if is_pull_request
            else {}
        ),
        "comment": {"body": comment_body},
    }
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(event), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "bound-task")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(["tests/test_run_guarded_runtime.py"]))

    evidence = guarded_runtime._verify_execution_approval(base_sha, instruction)

    if (
        is_pull_request
        and comment_body.endswith("reviewed=true")
        and (
            "resume_task_id=bound-task " in comment_body
            or "execute_task_id=bound-task " in comment_body
        )
    ):
        assert evidence["gate"] == "PASS"
        assert evidence["execution_authorized"] is True
        assert evidence["task_id"] == "bound-task"
        assert evidence["instruction_sha256"] == hashlib.sha256(instruction.encode("utf-8")).hexdigest()
        assert evidence["allowed_paths_sha256"] == hashlib.sha256(
            json.dumps(["tests/test_run_guarded_runtime.py"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        assert evidence["base_sha"] == base_sha
    else:
        assert evidence["gate"] == "BLOCKED"
        assert evidence["execution_authorized"] is False


def test_execution_approval_rejects_actor_environment_mismatch(tmp_path, monkeypatch):
    instruction = "bound task instruction"
    base_sha = "f" * 40
    event_path = tmp_path / "event.json"
    event_path.write_text(
        json.dumps({
            "sender": {"login": "nonkun12"},
            "repository": {"full_name": "nonkun12/line-bot"},
            "inputs": {
                "execution_approval": "APPROVE_EXECUTION",
                "approval_task_id": "bound-task",
                "approval_instruction_sha256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
                "approval_base_sha": base_sha,
            "approval_allowed_paths_sha256": hashlib.sha256(json.dumps(["tests/test_run_guarded_runtime.py"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest(),
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "someone-else")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "bound-task")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(["tests/test_run_guarded_runtime.py"]))

    evidence = guarded_runtime._verify_execution_approval(base_sha, instruction)

    assert evidence["gate"] == "BLOCKED"
    assert evidence["execution_authorized"] is False

def test_execution_approval_rejects_dispatch_from_non_default_branch(tmp_path, monkeypatch):
    instruction = "bound task instruction"
    base_sha = "9" * 40
    event_path = tmp_path / "event.json"
    event_path.write_text(
        json.dumps({
            "sender": {"login": "nonkun12"},
            "repository": {"full_name": "nonkun12/line-bot"},
            "inputs": {
                "execution_approval": "APPROVE_EXECUTION",
                "approval_task_id": "bound-task",
                "approval_instruction_sha256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
                "approval_base_sha": base_sha,
            "approval_allowed_paths_sha256": hashlib.sha256(json.dumps(["tests/test_run_guarded_runtime.py"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest(),
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REF", "refs/heads/unreviewed-feature")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "bound-task")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(["tests/test_run_guarded_runtime.py"]))

    evidence = guarded_runtime._verify_execution_approval(base_sha, instruction)

    assert evidence["gate"] == "BLOCKED"
    assert evidence["execution_authorized"] is False



def test_execution_approval_consumption_requires_github_token(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    evidence = {
        "execution_authorized": True,
        "actor": "nonkun12",
        "task_id": "task-1",
        "instruction_sha256": "a" * 64,
    }
    result = guarded_runtime._consume_execution_approval(evidence, "b" * 40)
    assert result["gate"] == "BLOCKED"
    assert result["reason_code"] == "approval_ledger_token_missing"


def test_execution_approval_consumption_blocks_duplicate_ref(monkeypatch):
    import urllib.error

    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    def duplicate_ref(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 422, "already exists", {}, None)

    monkeypatch.setattr(guarded_runtime.urllib.request, "urlopen", duplicate_ref)
    evidence = {
        "execution_authorized": True,
        "actor": "nonkun12",
        "task_id": "task-1",
        "instruction_sha256": "a" * 64,
        "allowed_paths_sha256": "c" * 64,
    }
    result = guarded_runtime._consume_execution_approval(evidence, "b" * 40)
    assert result["gate"] == "BLOCKED"
    assert result["reason_code"] == "approval_already_consumed"


def test_write_summary_marks_post_generation_rea_as_pre_publish_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(guarded_runtime, "_git", lambda *args: "b" * 40 if args == ("rev-parse", "HEAD") else "line-dev/test")
    monkeypatch.setenv("AUTONOMOUS_POSTGEN_REA_STATUS", "PASS")
    monkeypatch.setenv("AUTONOMOUS_POSTGEN_REA_BASE_SHA", "a" * 40)
    monkeypatch.setenv("AUTONOMOUS_POSTGEN_REA_TARGET_SHA", "b" * 40)
    monkeypatch.setenv("AUTONOMOUS_POSTGEN_REA_DIFF_SHA256", "c" * 64)
    monkeypatch.delenv("GITHUB_ENV", raising=False)
    path = tmp_path / "summary.json"

    guarded_runtime._write_summary("PASS", 0, "a" * 40, path)

    postgen = json.loads(path.read_text(encoding="utf-8"))["post_generation_rea"]
    assert postgen["diagnostic_only"] is False
    assert postgen["gate_stage"] == "pre_publish"
    assert postgen["publish_gate_passed"] is True


def test_write_summary_never_reports_publish_gate_pass_after_runtime_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(guarded_runtime, "_git", lambda *args: "b" * 40 if args == ("rev-parse", "HEAD") else "line-dev/test")
    monkeypatch.setenv("AUTONOMOUS_POSTGEN_REA_STATUS", "PASS")
    monkeypatch.setenv("AUTONOMOUS_POSTGEN_REA_BASE_SHA", "a" * 40)
    monkeypatch.setenv("AUTONOMOUS_POSTGEN_REA_TARGET_SHA", "b" * 40)
    monkeypatch.setenv("AUTONOMOUS_POSTGEN_REA_DIFF_SHA256", "c" * 64)
    monkeypatch.delenv("GITHUB_ENV", raising=False)
    path = tmp_path / "summary.json"

    guarded_runtime._write_summary("FAIL", 1, "a" * 40, path)

    postgen = json.loads(path.read_text(encoding="utf-8"))["post_generation_rea"]
    assert postgen["diagnostic_only"] is False
    assert postgen["gate_stage"] == "pre_publish"
    assert postgen["publish_gate_passed"] is False


def test_execution_approval_accepts_workflow_prepared_line_dispatch(tmp_path, monkeypatch):
    instruction = "implement a safe bounded feature"
    base_sha = "9" * 40
    paths = ["tests/test_run_guarded_runtime.py"]
    canonical_paths = json.dumps(paths, ensure_ascii=False, separators=(",", ":"))
    instruction_digest = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
    paths_digest = hashlib.sha256(canonical_paths.encode("utf-8")).hexdigest()
    task_id = "0123456789abcdef0123456789abcdef"
    event_path = tmp_path / "event.json"
    event_path.write_text(
        json.dumps({
            "sender": {"login": "nonkun12"},
            "repository": {"full_name": "nonkun12/line-bot"},
            "inputs": {"instruction": instruction, "user_id": "U123"},
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", canonical_paths)
    monkeypatch.setenv("AUTONOMOUS_EXECUTION_APPROVAL", "APPROVE_EXECUTION")
    monkeypatch.setenv("AUTONOMOUS_APPROVAL_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_APPROVAL_INSTRUCTION_SHA256", instruction_digest)
    monkeypatch.setenv("AUTONOMOUS_APPROVAL_ALLOWED_PATHS_SHA256", paths_digest)
    monkeypatch.setenv("AUTONOMOUS_APPROVAL_BASE_SHA", base_sha)
    # A parent scheduler process may leave this variable in the environment.
    # It must not override the authenticated user-dispatch payload.
    monkeypatch.setenv("AUTONOMOUS_POLICY_DISPATCH_SOURCE", "30m_scheduler")

    evidence = guarded_runtime._verify_execution_approval(base_sha, instruction)

    assert evidence["gate"] == "PASS"
    assert evidence["execution_authorized"] is True
    assert evidence["reason_code"] == "authenticated_workflow_dispatch_approval"
    assert evidence["task_id"] == task_id
    assert evidence["instruction_sha256"] == instruction_digest
    assert evidence["allowed_paths_sha256"] == paths_digest


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AUTONOMOUS_EXECUTION_APPROVAL", "DENY"),
        ("AUTONOMOUS_APPROVAL_TASK_ID", "different-task"),
        ("AUTONOMOUS_APPROVAL_INSTRUCTION_SHA256", "0" * 64),
        ("AUTONOMOUS_APPROVAL_ALLOWED_PATHS_SHA256", "0" * 64),
        ("AUTONOMOUS_APPROVAL_BASE_SHA", "8" * 40),
    ],
)
def test_execution_approval_rejects_mismatched_workflow_envelope(tmp_path, monkeypatch, name, value):
    instruction = "implement a safe bounded feature"
    base_sha = "7" * 40
    paths = ["tests/test_run_guarded_runtime.py"]
    canonical_paths = json.dumps(paths, ensure_ascii=False, separators=(",", ":"))
    task_id = "abcdef0123456789abcdef0123456789"
    event_path = tmp_path / "event.json"
    event_path.write_text(
        json.dumps({
            "sender": {"login": "nonkun12"},
            "repository": {"full_name": "nonkun12/line-bot"},
            "inputs": {"instruction": instruction, "user_id": "U123"},
        }),
        encoding="utf-8",
    )
    values = {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_EVENT_PATH": str(event_path),
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_ACTOR": "nonkun12",
        "GITHUB_REPOSITORY": "nonkun12/line-bot",
        "AUTONOMOUS_TASK_ID": task_id,
        "AUTONOMOUS_ALLOWED_PATHS": canonical_paths,
        "AUTONOMOUS_EXECUTION_APPROVAL": "APPROVE_EXECUTION",
        "AUTONOMOUS_APPROVAL_TASK_ID": task_id,
        "AUTONOMOUS_APPROVAL_INSTRUCTION_SHA256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
        "AUTONOMOUS_APPROVAL_ALLOWED_PATHS_SHA256": hashlib.sha256(canonical_paths.encode("utf-8")).hexdigest(),
        "AUTONOMOUS_APPROVAL_BASE_SHA": base_sha,
    }
    values[name] = value
    for key, item in values.items():
        monkeypatch.setenv(key, item)

    evidence = guarded_runtime._verify_execution_approval(base_sha, instruction)

    assert evidence["gate"] == "BLOCKED"
    assert evidence["execution_authorized"] is False


def test_explicit_denial_cannot_fall_back_to_workflow_prepared_approval(tmp_path, monkeypatch):
    instruction = "implement a safe bounded feature"
    base_sha = "6" * 40
    paths = ["tests/test_run_guarded_runtime.py"]
    canonical_paths = json.dumps(paths, ensure_ascii=False, separators=(",", ":"))
    task_id = "fedcba9876543210fedcba9876543210"
    event_path = tmp_path / "event.json"
    event_path.write_text(
        json.dumps({
            "sender": {"login": "nonkun12"},
            "repository": {"full_name": "nonkun12/line-bot"},
            "inputs": {
                "instruction": instruction,
                "user_id": "U123",
                "execution_approval": "DENY",
                "approval_task_id": task_id,
                "approval_instruction_sha256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
                "approval_base_sha": base_sha,
                "approval_allowed_paths_sha256": hashlib.sha256(canonical_paths.encode("utf-8")).hexdigest(),
            },
        }),
        encoding="utf-8",
    )
    values = {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_EVENT_PATH": str(event_path),
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_ACTOR": "nonkun12",
        "GITHUB_REPOSITORY": "nonkun12/line-bot",
        "AUTONOMOUS_TASK_ID": task_id,
        "AUTONOMOUS_ALLOWED_PATHS": canonical_paths,
        "AUTONOMOUS_EXECUTION_APPROVAL": "APPROVE_EXECUTION",
        "AUTONOMOUS_APPROVAL_TASK_ID": task_id,
        "AUTONOMOUS_APPROVAL_INSTRUCTION_SHA256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
        "AUTONOMOUS_APPROVAL_ALLOWED_PATHS_SHA256": hashlib.sha256(canonical_paths.encode("utf-8")).hexdigest(),
        "AUTONOMOUS_APPROVAL_BASE_SHA": base_sha,
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)

    evidence = guarded_runtime._verify_execution_approval(base_sha, instruction)

    assert evidence["gate"] == "BLOCKED"
    assert evidence["execution_authorized"] is False


def _configure_catalog_schedule(monkeypatch, *, approved=True, instruction="catalog task instruction", paths=None):
    import json

    catalog_paths = paths if paths is not None else ["tests/test_catalog_task.py"]
    catalog = {
        "tasks": [{
            "id": "catalog-task-1",
            "instruction": instruction,
            "allowed_paths": catalog_paths,
            "execution_approved": approved,
        }]
    }
    monkeypatch.setattr(
        guarded_runtime,
        "_git",
        lambda *args: json.dumps(catalog) if args == ("show", "a" * 40 + ":.github/autonomous-loop-task-catalog.json") else "",
    )
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "catalog-task-1")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(catalog_paths))
    monkeypatch.setenv("AUTONOMOUS_LOOP_EXECUTION_ENABLED", "true")


def test_schedule_execution_approval_requires_exact_reviewed_catalog(monkeypatch):
    _configure_catalog_schedule(monkeypatch)
    evidence = guarded_runtime._verify_execution_approval("a" * 40, "catalog task instruction")
    assert evidence["gate"] == "PASS"
    assert evidence["execution_authorized"] is True
    assert evidence["scope"] == "catalog_preapproved_execution"
    assert evidence["reason_code"] == "reviewed_catalog_preapproval"
    assert evidence["catalog_sha"] == "a" * 40


def test_schedule_execution_approval_rejects_unapproved_catalog_task(monkeypatch):
    _configure_catalog_schedule(monkeypatch, approved=False)
    evidence = guarded_runtime._verify_execution_approval("a" * 40, "catalog task instruction")
    assert evidence["gate"] == "BLOCKED"
    assert evidence["execution_authorized"] is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("instruction", "different instruction"),
        ("paths", ["tests/other.py"]),
    ],
)
def test_schedule_execution_approval_rejects_catalog_definition_mismatch(monkeypatch, field, value):
    import json

    _configure_catalog_schedule(monkeypatch)
    if field == "instruction":
        _configure_catalog_schedule(monkeypatch, instruction=value)
    else:
        monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(value))
    evidence = guarded_runtime._verify_execution_approval("a" * 40, "catalog task instruction")
    assert evidence["gate"] == "BLOCKED"
    assert evidence["execution_authorized"] is False


def test_schedule_execution_approval_rejects_wrong_actor_and_branch(monkeypatch):
    _configure_catalog_schedule(monkeypatch)
    monkeypatch.setenv("GITHUB_ACTOR", "someone-else")
    evidence = guarded_runtime._verify_execution_approval("a" * 40, "catalog task instruction")
    assert evidence["gate"] == "BLOCKED"
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/unreviewed")
    evidence = guarded_runtime._verify_execution_approval("a" * 40, "catalog task instruction")
    assert evidence["gate"] == "BLOCKED"


def test_run_local_policy_catalog_rejects_catalog_digest_mismatch(monkeypatch, tmp_path):
    from scripts.autonomous_task_target_allowlist import TARGETS

    task_id = "review-coverage-gap-0123456789"
    test_path = TARGETS[0][1]
    base_sha = "f" * 40
    instruction = "Append one deterministic pytest test."
    report_path = tmp_path / "policy-report.json"
    catalog_path = tmp_path / "policy-catalog.json"
    report_path.write_text(json.dumps({
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "admitted_allowed_path": test_path,
        "base_sha": base_sha,
    }), encoding="utf-8")
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]}), encoding="utf-8")
    _bind_policy_catalog_digest(report_path, catalog_path)
    catalog_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")

    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_REPORT_PATH", report_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_CATALOG_PATH", catalog_path)
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "123456")
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog_path))
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps([test_path]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")

    result = guarded_runtime._verify_catalog_execution_approval(base_sha, instruction)

    assert result["gate"] == "BLOCKED"
    assert result["execution_authorized"] is False


@pytest.mark.parametrize(
    "exit_code,gate_name,reason_code",
    [(81, "execution_approval", "approval_missing"),
     (82, "emergency_stop", "emergency_stop_active")],
)
def test_blocked_summary_contains_explicit_no_authority_gate_evidence(
    monkeypatch, tmp_path, exit_code, gate_name, reason_code
):
    monkeypatch.setattr(guarded_runtime, "_git", lambda *args: "a" * 40)
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "task-gate")
    monkeypatch.setenv("AUTONOMOUS_RUN_NONCE", "b" * 32)
    rea = {
        "gate": "BLOCKED", "reason_code": "rea_denied",
        "execution_authorized": False, "patch_authorized": False,
        "hold_clear_authorized": False, "merge_deploy_authorized": False,
    }
    approval = {
        "gate": "BLOCKED", "reason_code": reason_code,
        "execution_authorized": False, "patch_authorized": False,
        "hold_clear_authorized": False, "merge_deploy_authorized": False,
    }
    summary = tmp_path / "summary.json"
    guarded_runtime._write_summary(
        "BLOCKED", exit_code, "a" * 40, summary, rea, approval
    )
    payload = json.loads(summary.read_text(encoding="utf-8"))
    assert payload["status"] == "BLOCKED"
    assert payload["failure_reason"] == f"guarded_runtime_gate:{gate_name}:{reason_code}"
    assert payload["gate_evidence"]["gate"] == "BLOCKED"
    assert payload["gate_evidence"]["gate_name"] == gate_name
    assert payload["gate_evidence"]["exit_code"] == exit_code
    assert all(payload["gate_evidence"][key] is False for key in (
        "execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"
    ))



def test_local_model_unavailable_blocks_before_consuming_execution_approval(monkeypatch, tmp_path):
    from scripts import rea_control_tower_adapter
    from core import emergency_stop

    summary_path = tmp_path / "summary.json"
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "review-coverage-gap-812f52f5b3")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "minimal-mvp-loop")
    monkeypatch.setenv("AUTONOMOUS_SUMMARY_PATH", str(summary_path))
    monkeypatch.setenv("DEV_INSTRUCTION", "Run the bounded review coverage task")
    monkeypatch.setattr(guarded_runtime, "_git", lambda *args: "a" * 40)
    monkeypatch.setattr(emergency_stop, "local_stop_active", lambda _root: False)
    monkeypatch.setattr(guarded_runtime, "_shared_stop_active", lambda: False)
    monkeypatch.setattr(
        rea_control_tower_adapter,
        "prepare_rea_evidence",
        lambda *_args, **_kwargs: {
            "gate": "PASS", "reason_code": "clear",
            "target_sha": "a" * 40, "scanner_status": "PASS",
            "finding_count": 0, "critical_count": 0, "blocking_count": 0,
            "findings": [], "execution_authorized": False,
            "patch_authorized": False, "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
    )
    monkeypatch.setattr(
        rea_control_tower_adapter,
        "rea_evidence_is_valid_pass",
        lambda *_args, **_kwargs: True,
    )

    def approval_must_not_be_consumed(*_args, **_kwargs):
        raise AssertionError("provider capability gate must run before approval consumption")

    monkeypatch.setattr(guarded_runtime, "_verify_execution_approval", approval_must_not_be_consumed)

    assert guarded_runtime.main() == 83
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["status"] == "BLOCKED"
    assert summary["exit_code"] == 83
    assert summary["failure_reason"] == "model_provider_gate:local_adapter_unavailable"
    assert summary["gate_evidence"]["gate_name"] == "model_provider"
    assert summary["gate_evidence"]["execution_authorized"] is False



def test_catalog_preapproval_requires_explicit_global_execution_opt_in(monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "approved-catalog-task")
    monkeypatch.delenv("AUTONOMOUS_LOOP_EXECUTION_ENABLED", raising=False)

    result = guarded_runtime._verify_catalog_execution_approval("a" * 40, "safe instruction")

    assert result["gate"] == "BLOCKED"
    assert result["execution_authorized"] is False
    assert result["reason_code"] == "catalog_execution_preapproval_missing_or_invalid"


def test_catalog_preapproval_rejects_non_true_global_execution_opt_in(monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "approved-catalog-task")
    monkeypatch.setenv("AUTONOMOUS_LOOP_EXECUTION_ENABLED", "yes")

    result = guarded_runtime._verify_catalog_execution_approval("a" * 40, "safe instruction")

    assert result["gate"] == "BLOCKED"
    assert result["execution_authorized"] is False


def test_sandbox_worker_entrypoint_runs_without_credentials(monkeypatch):
    monkeypatch.setenv("AUTONOMOUS_WORKER_SANDBOX", "1")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "uhip-confidence-out-of-range-rejection")
    monkeypatch.setenv("DEV_INSTRUCTION", "Run the deterministic regression test")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    calls = []
    def fake_execute(instruction, *, shared_stop_checker):
        calls.append((instruction, shared_stop_checker()))
        return 84
    monkeypatch.setattr(guarded_runtime.runtime, "execute", fake_execute)
    assert guarded_runtime.main() == 84
    assert calls == [("Run the deterministic regression test", False)]


def test_goal_runtime_parent_launches_isolated_worker_and_rechecks_patch(monkeypatch, tmp_path):
    import hashlib
    import scripts.autonomous_worker_sandbox as sandbox
    import scripts.rea_post_generation_gate as rea_gate

    base_sha = "a" * 40
    task_id = "uhip-confidence-out-of-range-rejection"
    allowed = ["uhip/tests/test_schema_contracts.py"]
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(allowed))
    monkeypatch.setenv("GITHUB_TOKEN", "coordinator-secret")
    monkeypatch.setenv("GH_TOKEN", "duplicate-secret")
    monkeypatch.setenv("GITHUB_RUN_ID", "12345")
    monkeypatch.setenv("AUTONOMOUS_WORKER_PATCH_DIR", str(tmp_path))
    monkeypatch.setattr("core.emergency_stop.local_stop_active", lambda root: False)

    observed = {}
    patch_bytes = b"verified-patch-bytes"

    def fake_worker(repository, command, **kwargs):
        observed["repository"] = repository
        observed["command"] = command
        observed["environment"] = dict(kwargs["environment"])
        observed["stop_result"] = kwargs["stop_checker"]()
        patch_path = Path(kwargs["patch_output"])
        patch_path.write_bytes(patch_bytes)
        patch_path.with_suffix(patch_path.suffix + ".json").write_text(json.dumps({
            "schema": "goal-worker-patch-v1",
            "base_sha": base_sha,
            "worker_head_sha": base_sha,
            "patch_sha256": hashlib.sha256(patch_bytes).hexdigest(),
            "changed_paths": allowed,
            "patch_size": len(patch_bytes),
            "worker_returncode": 84,
        }), encoding="utf-8")
        return guarded_runtime.subprocess.CompletedProcess(command, 84, "PATCH_READY", "")

    monkeypatch.setattr(sandbox, "run_sandboxed_worker", fake_worker)
    monkeypatch.setattr(rea_gate, "verify_generated_commit", lambda *args, **kwargs: {
        "status": "PASS", "diff_sha256": "c" * 64,
    })

    def fake_git(command, **kwargs):
        if "clone" in command:
            Path(command[-1]).mkdir()
            return guarded_runtime.subprocess.CompletedProcess(command, 0, "", "")
        if "rev-parse" in command:
            output = base_sha if command[-1].endswith("^") else "d" * 40
            return guarded_runtime.subprocess.CompletedProcess(command, 0, output + "\n", "")
        return guarded_runtime.subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(guarded_runtime.subprocess, "run", fake_git)
    original_instruction = "Run the deterministic regression test"
    augmented_instruction = original_instruction + "\\n\\nAdvisory context and history"
    original_instruction_sha = hashlib.sha256(original_instruction.encode("utf-8")).hexdigest()
    result = guarded_runtime._run_sandboxed_goal_worker(
        augmented_instruction,
        expected_base_sha=base_sha,
        trusted_shared_stop_checker=lambda: False,
        task_instruction_sha256=original_instruction_sha,
    )
    assert result == 84
    assert observed["command"] == ["-m", "scripts.run_guarded_runtime"]
    assert observed["environment"]["AUTONOMOUS_WORKER_SANDBOX"] == "1"
    assert "GITHUB_TOKEN" not in observed["environment"]
    assert "GH_TOKEN" not in observed["environment"]
    assert observed["stop_result"] is False
    assert observed["environment"]["AUTONOMOUS_NO_PUBLISH_TRIAL"] == "true"
    assert observed["environment"]["AUTO_DEPLOY"] == "false"
    assert observed["environment"]["AUTO_APPLY_PATCH"] == "false"
    assert observed["environment"]["dispatch_allowed"] == "false"
    receipt_files = list(tmp_path.glob("goal-worker-*.patch.receipt.json"))
    assert receipt_files
    receipt = json.loads(receipt_files[0].read_text(encoding="utf-8"))
    assert receipt["task_id_sha256"] == hashlib.sha256(task_id.encode("utf-8")).hexdigest()
    assert len(receipt["task_id_sha256"]) == 64
    assert os.environ["AUTONOMOUS_WORKER_TASK_ID_SHA256"] == receipt["task_id_sha256"]
    assert receipt["instruction_sha256"] == original_instruction_sha
    assert receipt["base_sha"] == base_sha
    assert receipt["rea_gate"] == "PASS"
    assert receipt["execution_authorized"] is False
    assert receipt["patch_authorized"] is False
    assert receipt["merge_deploy_authorized"] is False


def test_worker_patch_ready_summary_is_hold_and_not_publish_authorized(monkeypatch, tmp_path):
    monkeypatch.setattr(
        guarded_runtime, "_git",
        lambda *args: "a" * 40 if args[0] == "rev-parse" else "main",
    )
    monkeypatch.setenv("AUTONOMOUS_WORKER_REA_STATUS", "PASS")
    monkeypatch.setenv("AUTONOMOUS_WORKER_ISOLATION_STATUS", "PASS")
    monkeypatch.setenv("AUTONOMOUS_WORKER_STOP_SUPERVISOR", "PASS")
    monkeypatch.setenv("AUTONOMOUS_WORKER_TASK_ID_SHA256", "1" * 64)
    monkeypatch.setenv("AUTONOMOUS_WORKER_INSTRUCTION_SHA256", "2" * 64)
    monkeypatch.setenv("AUTONOMOUS_WORKER_ALLOWED_PATHS_SHA256", "3" * 64)
    monkeypatch.setenv("AUTONOMOUS_WORKER_BASE_SHA", "a" * 40)
    monkeypatch.setenv("AUTONOMOUS_WORKER_TARGET_SHA", "b" * 40)
    monkeypatch.setenv("AUTONOMOUS_WORKER_PATCH_SHA256", "4" * 64)
    monkeypatch.setenv("AUTONOMOUS_WORKER_CHANGED_PATHS_JSON", json.dumps(["tests/test_example.py"]))
    monkeypatch.setenv("AUTONOMOUS_WORKER_RECEIPT_PATH", str(tmp_path / "receipt.json"))
    monkeypatch.setenv("AUTONOMOUS_POSTGEN_REA_STATUS", "PASS")
    monkeypatch.setenv("AUTONOMOUS_POSTGEN_REA_BASE_SHA", "a" * 40)
    monkeypatch.setenv("AUTONOMOUS_POSTGEN_REA_TARGET_SHA", "b" * 40)
    monkeypatch.setenv("AUTONOMOUS_POSTGEN_REA_DIFF_SHA256", "5" * 64)
    summary = tmp_path / "summary.json"

    guarded_runtime._write_summary("HOLD", 84, "a" * 40, summary)

    payload = json.loads(summary.read_text(encoding="utf-8"))
    assert payload["status"] == "HOLD"
    assert payload["goal_worker"]["isolation"] == "PASS"
    assert payload["goal_worker"]["rea_gate"] == "PASS"
    assert payload["goal_worker"]["execution_authorized"] is False
    assert payload["goal_worker"]["patch_authorized"] is False
    assert payload["goal_worker"]["merge_deploy_authorized"] is False
    assert payload["post_generation_rea"]["publish_gate_passed"] is False


def test_goal_worker_blocks_model_task_until_isolated_broker_is_attested(monkeypatch):
    import pytest
    import scripts.autonomous_worker_sandbox as sandbox

    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "non-deterministic-model-task")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(["tests/test_example.py"]))
    monkeypatch.setattr(
        sandbox, "run_sandboxed_worker",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("worker must not start")),
    )
    with pytest.raises(sandbox.WorkerSandboxError, match="trusted_gemma_model_attestation_missing"):
        guarded_runtime._run_sandboxed_goal_worker(
            "model task", expected_base_sha="a" * 40,
            trusted_shared_stop_checker=lambda: False,
        )



@pytest.mark.parametrize(
    ("exception", "expected"),
    [
        (RuntimeError("shared_stop_credentials_missing"), "shared_stop_credentials_missing"),
        (RuntimeError("github_http_403"), "github_http_403"),
        (RuntimeError("github_request_TimeoutError"), "runtimeerror"),
        (RuntimeError("Authorization Bearer secret-token-value"), "runtimeerror"),
        (RuntimeError(""), "runtimeerror"),
    ],
)
def test_shared_stop_failure_reason_is_bounded_and_secret_free(exception, expected):
    assert guarded_runtime._shared_stop_failure_reason(exception) == expected



def test_orca_signed_approval_accepts_owner_three_worker_issue_comment(tmp_path, monkeypatch):
    import base64
    from datetime import datetime, timedelta, timezone
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from scripts.orca_approval_verifier import canonical_payload

    instruction = "append one bounded regression test"
    base_sha = "a" * 40
    paths = ["tests/test_autonomous_task_refill.py"]
    task_id = "task-refill-read-json-test-20261102-r51835782305a1"
    issued = datetime.now(timezone.utc)
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    approval = {
        "schema_version": 1,
        "approval_id": "owner-comment-approval-001",
        "task_id": task_id,
        "base_sha": base_sha,
        "allowed_paths": paths,
        "instruction_sha256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
        "issued_at": issued.isoformat(),
        "expires_at": (issued + timedelta(minutes=10)).isoformat(),
        "key_id": "test-key",
        "signature": "",
    }
    approval["signature"] = base64.b64encode(
        private_key.sign(canonical_payload(approval))
    ).decode("ascii")
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({
        "sender": {"login": "nonkun12"},
        "repository": {"full_name": "nonkun12/line-bot"},
        "issue": {"number": 2445, "pull_request": {"url": "https://api.github.com/repos/nonkun12/line-bot/pulls/2445"}},
        "comment": {
            "body": "/orca-three-worker-goal-runtime",
            "author_association": "OWNER",
            "user": {"login": "nonkun12"},
        },
    }), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(paths))
    monkeypatch.setenv("ORCA_SIGNED_TASK_APPROVAL_JSON", json.dumps(approval))
    monkeypatch.setenv("ORCA_APPROVAL_PUBLIC_KEYS_JSON", json.dumps({
        "test-key": base64.b64encode(public_key).decode("ascii")
    }))

    evidence = guarded_runtime._verify_execution_approval(base_sha, instruction)

    assert evidence["gate"] == "PASS"
    assert evidence["execution_authorized"] is True
    assert evidence["scope"] == "execution"
    assert evidence["reason_code"] == "owner_orca_three_worker_signed_task_approval_verified"
    assert evidence["task_id"] == task_id
    assert evidence["approval_id"] == "owner-comment-approval-001"


@pytest.mark.parametrize(
    ("association", "body"),
    [("CONTRIBUTOR", "/orca-three-worker-goal-runtime"),
     ("OWNER", "/orca-three-worker-goal-runtime extra")],
)
def test_orca_signed_approval_rejects_untrusted_three_worker_comment(
    tmp_path, monkeypatch, association, body,
):
    import base64
    from datetime import datetime, timedelta, timezone
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from scripts.orca_approval_verifier import canonical_payload

    instruction = "append one bounded regression test"
    base_sha = "b" * 40
    paths = ["tests/test_autonomous_task_refill.py"]
    task_id = "task-refill-read-json-test-20261102-r51835782305a1"
    issued = datetime.now(timezone.utc)
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    approval = {
        "schema_version": 1, "approval_id": "owner-comment-approval-002",
        "task_id": task_id, "base_sha": base_sha, "allowed_paths": paths,
        "instruction_sha256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
        "issued_at": issued.isoformat(),
        "expires_at": (issued + timedelta(minutes=10)).isoformat(),
        "key_id": "test-key", "signature": "",
    }
    approval["signature"] = base64.b64encode(
        private_key.sign(canonical_payload(approval))
    ).decode("ascii")
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({
        "sender": {"login": "nonkun12"},
        "repository": {"full_name": "nonkun12/line-bot"},
        "issue": {"number": 2445, "pull_request": {"url": "https://api.github.com/repos/nonkun12/line-bot/pulls/2445"}},
        "comment": {"body": body, "author_association": association,
                    "user": {"login": "nonkun12"}},
    }), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(paths))
    monkeypatch.setenv("ORCA_SIGNED_TASK_APPROVAL_JSON", json.dumps(approval))
    monkeypatch.setenv("ORCA_APPROVAL_PUBLIC_KEYS_JSON", json.dumps({
        "test-key": base64.b64encode(public_key).decode("ascii")
    }))

    evidence = guarded_runtime._verify_execution_approval(base_sha, instruction)

    assert evidence["gate"] == "BLOCKED"
    assert evidence["execution_authorized"] is False


@pytest.mark.parametrize("worker_returncode", [0, 1])
def test_goal_worker_failure_emits_bounded_redacted_inner_diagnostics(monkeypatch, tmp_path, capsys, worker_returncode):
    import hashlib
    import scripts.autonomous_worker_sandbox as sandbox

    base_sha = "a" * 40
    task_id = "uhip-confidence-out-of-range-rejection"
    allowed = ["uhip/tests/test_schema_contracts.py"]
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(allowed))
    monkeypatch.setenv("AUTONOMOUS_WORKER_PATCH_DIR", str(tmp_path))
    monkeypatch.setenv("GITHUB_RUN_ID", "12345")
    monkeypatch.setattr("core.emergency_stop.local_stop_active", lambda _root: False)

    def failed_worker(repository, command, **kwargs):
        patch_path = Path(kwargs["patch_output"])
        patch_path.write_bytes(b"")
        patch_path.with_suffix(patch_path.suffix + ".json").write_text(json.dumps({
            "schema": "goal-worker-patch-v1",
            "base_sha": base_sha,
            "worker_head_sha": base_sha,
            "patch_sha256": hashlib.sha256(b"").hexdigest(),
            "changed_paths": [],
            "patch_size": 0,
            "worker_returncode": worker_returncode,
        }), encoding="utf-8")
        return guarded_runtime.subprocess.CompletedProcess(
            command, worker_returncode, "worker-stage=manager ghp_1234567890abcdefghijkl", "inner-error=manager_failed"
        )

    monkeypatch.setattr(sandbox, "run_sandboxed_worker", failed_worker)
    if worker_returncode == 1:
        with pytest.raises(sandbox.WorkerSandboxError, match="worker_execution_not_patch_ready"):
            guarded_runtime._run_sandboxed_goal_worker(
                "Run the deterministic regression test",
                expected_base_sha=base_sha,
                trusted_shared_stop_checker=lambda: False,
            )
    else:
        assert guarded_runtime._run_sandboxed_goal_worker(
            "Run the deterministic regression test",
            expected_base_sha=base_sha,
            trusted_shared_stop_checker=lambda: False,
        ) == 0

    output = capsys.readouterr().out
    assert f"GOAL_WORKER_SANDBOX=CHILD_EXIT returncode={worker_returncode}" in output
    if worker_returncode == 1:
        assert "GOAL_WORKER_SANDBOX=CHILD_STDOUT" in output
        assert "worker-stage=manager" in output
        assert "[REDACTED_GITHUB_TOKEN]" in output
        assert "ghp_1234567890abcdefghijkl" not in output


def test_safe_worker_output_tail_is_bounded_and_redacts_api_keys():
    secret = "sk-" + "A" * 32
    result = guarded_runtime._safe_worker_output_tail("prefix " + secret + " suffix", limit=100)
    assert len(result) <= 100
    assert secret not in result


def test_safe_worker_output_tail_redacts_pem_before_truncating():
    pem = "-----BEGIN PRIVATE KEY-----\\n" + ("PRIVATE-KEY-MATERIAL-" * 80) + "\\n-----END PRIVATE KEY-----"
    result = guarded_runtime._safe_worker_output_tail("prefix " + pem, limit=100)
    assert len(result) <= 100
    assert "PRIVATE-KEY-MATERIAL" not in result
    assert "[REDACTED_PRIVATE_KEY]" in result


def test_private_model_broker_socket_keeps_mapped_host_uid_owner(monkeypatch, tmp_path):
    import stat
    from types import SimpleNamespace
    import scripts.run_guarded_runtime as guarded_runtime

    socket_path = tmp_path / "gemma.sock"
    socket_path.touch()
    expected = SimpleNamespace(
        st_mode=stat.S_IFSOCK | 0o600,
        st_uid=1234,
        st_gid=1234,
    )
    monkeypatch.setattr(guarded_runtime.os, "geteuid", lambda: 1234)
    monkeypatch.setattr(guarded_runtime.os, "getegid", lambda: 1234)
    calls = []

    def forbidden_runner(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("broker socket ownership must not be changed")

    guarded_runtime._prepare_private_model_broker_socket(
        socket_path, runner=forbidden_runner, lstat=lambda _path: expected,
    )
    assert calls == []


def test_private_model_broker_socket_rejects_unmapped_root_owner(monkeypatch, tmp_path):
    import stat
    from types import SimpleNamespace
    import scripts.run_guarded_runtime as guarded_runtime

    socket_path = tmp_path / "gemma.sock"
    socket_path.touch()
    root_owned = SimpleNamespace(
        st_mode=stat.S_IFSOCK | 0o600,
        st_uid=0,
        st_gid=0,
    )
    monkeypatch.setattr(guarded_runtime.os, "geteuid", lambda: 1234)
    monkeypatch.setattr(guarded_runtime.os, "getegid", lambda: 1234)
    with pytest.raises(RuntimeError, match="broker_socket_initial_permissions_invalid"):
        guarded_runtime._prepare_private_model_broker_socket(
            socket_path, runner=lambda *_args, **_kwargs: None,
            lstat=lambda _path: root_owned,
        )

@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("worker_sandbox_launch_failed:operation=Popen:PermissionError:errno=EPERM:file=bwrap",
         "worker_sandbox_launch_failed"),
        ("json_validate_failed:provider returned invalid JSON", "provider_request_invalid"),
        ("untrusted secret detail must not be copied", "guarded_runtime_exception"),
    ],
)
def test_safe_runtime_error_code_is_bounded_and_non_secret(error, expected):
    assert guarded_runtime._safe_runtime_error_code(RuntimeError(error)) == expected

def test_write_summary_persists_only_bounded_runtime_error_code(monkeypatch, tmp_path):
    monkeypatch.setattr(
        guarded_runtime,
        "_git",
        lambda *args: "a" * 40 if args and args[0] == "rev-parse" else "main",
    )
    monkeypatch.setenv("AUTONOMOUS_RUNTIME_ERROR_CODE", "worker_sandbox_launch_failed")
    monkeypatch.setenv("AUTONOMOUS_RUNTIME_ERROR_CLASS", "WorkerSandboxError")
    summary_path = tmp_path / "summary.json"

    guarded_runtime._write_summary("FAIL", 1, "a" * 40, summary_path)

    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    assert payload["runtime_error_code"] == "worker_sandbox_launch_failed"
    assert payload["runtime_error_class"] == "WorkerSandboxError"
    assert "AUTONOMOUS_RUNTIME_ERROR" not in payload

def test_write_summary_persists_only_allowlisted_worker_diagnostics(monkeypatch, tmp_path):
    monkeypatch.setattr(
        guarded_runtime,
        "_git",
        lambda *args: "a" * 40 if args and args[0] == "rev-parse" else "main",
    )
    monkeypatch.setenv("AUTONOMOUS_RUNTIME_ERROR_CODE", "worker_execution_not_patch_ready")
    monkeypatch.setenv("AUTONOMOUS_RUNTIME_ERROR_CLASS", "WorkerSandboxError")
    monkeypatch.setenv("AUTONOMOUS_RUNTIME_DIAGNOSTICS_JSON", json.dumps({
        "worker_returncode": 1,
        "patch_exists": False,
        "patch_size": 0,
        "expected_patch_ready_returncode": 84,
        "metadata_schema_valid": True,
        "base_sha_matches": True,
        "worker_head_sha_matches": True,
        "worker_returncode_matches": True,
        "patch_size_matches": True,
        "patch_digest_matches": True,
        "secret": "must-not-persist",
    }))
    summary_path = tmp_path / "summary.json"

    guarded_runtime._write_summary("FAIL", 1, "a" * 40, summary_path)

    evidence = json.loads(summary_path.read_text(encoding="utf-8"))["failure_evidence"]
    assert evidence["diagnostics"]["worker_returncode"] == 1
    assert evidence["diagnostics"]["patch_exists"] is False
    assert "secret" not in json.dumps(evidence)

def _render_client_resume_policy_fixture(monkeypatch, tmp_path, comment_body, association="OWNER"):
    from scripts.autonomous_task_target_allowlist import TEST_ONLY_TASK_SOURCES, TEST_ONLY_TASK_TARGETS

    task_id = "render-client-service-readiness-deadline-timeout-20261231"
    test_path = TEST_ONLY_TASK_TARGETS[task_id]
    source_path, source_function = TEST_ONLY_TASK_SOURCES[task_id]
    base_sha = "d" * 40
    instruction = "Append the reviewed render-client deadline regression test."
    report_path = tmp_path / "policy-report.json"
    catalog_path = tmp_path / "policy-catalog.json"
    event_path = tmp_path / "event.json"
    report_path.write_text(json.dumps({
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "admitted_allowed_path": test_path,
        "base_sha": base_sha,
    }), encoding="utf-8")
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]}), encoding="utf-8")
    _bind_policy_catalog_digest(report_path, catalog_path)
    event_path.write_text(json.dumps({
        "repository": {"full_name": "nonkun12/line-bot"},
        "issue": {"number": 2651, "pull_request": {"url": "https://api.github.com/repos/nonkun12/line-bot/pulls/2651"}},
        "comment": {
            "body": comment_body,
            "author_association": association,
            "user": {"login": "nonkun12"},
        },
    }), encoding="utf-8")
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_REPORT_PATH", report_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_CATALOG_PATH", catalog_path)
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "52870199999")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog_path))
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps([test_path]))
    monkeypatch.delenv("AUTONOMOUS_LOOP_EXECUTION_ENABLED", raising=False)
    return task_id, base_sha, instruction, source_path, source_function


def test_run_local_render_client_resume_comment_is_accepted(monkeypatch, tmp_path):
    task_id = "render-client-service-readiness-deadline-timeout-20261231"
    comment = f"/distributed-loop resume_task_id={task_id} confirm_cause_fixed=true reviewed=true"
    task_id, base_sha, instruction, _, _ = _render_client_resume_policy_fixture(
        monkeypatch, tmp_path, comment
    )

    result = guarded_runtime._verify_catalog_execution_approval(base_sha, instruction)

    assert result["gate"] == "PASS"
    assert result["execution_authorized"] is True
    assert result["task_id"] == task_id
    assert result["scope"] == "run_local_test_policy"


@pytest.mark.parametrize(
    ("comment_task_id", "association"),
    [
        ("another-task", "OWNER"),
        ("render-client-service-readiness-deadline-timeout-20261231", "MEMBER"),
    ],
)
def test_run_local_render_client_resume_comment_rejects_wrong_task_or_non_owner(
    monkeypatch, tmp_path, comment_task_id, association
):
    comment = f"/distributed-loop resume_task_id={comment_task_id} confirm_cause_fixed=true reviewed=true"
    _, base_sha, instruction, _, _ = _render_client_resume_policy_fixture(
        monkeypatch, tmp_path, comment, association
    )

    result = guarded_runtime._verify_catalog_execution_approval(base_sha, instruction)

    assert result["gate"] == "BLOCKED"
    assert result["execution_authorized"] is False


def test_catalog_execution_approval_accepts_exact_owner_issue_comment_for_test_target(monkeypatch, tmp_path):
    task_id = "review-coverage-gap-d899162953"
    test_path = "tests/test_self_improvement_state.py"
    base_sha = "a" * 40
    instruction = "Append one atomic_write_jsonl replacement-failure regression test."
    report_path = tmp_path / "policy-report.json"
    catalog_path = tmp_path / "policy-catalog.json"
    event_path = tmp_path / "event.json"
    report_path.write_text(json.dumps({
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "admitted_allowed_path": test_path,
        "base_sha": base_sha,
    }), encoding="utf-8")
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]}), encoding="utf-8")
    event_path.write_text(json.dumps({
        "sender": {"login": "nonkun12"},
        "repository": {"full_name": "nonkun12/line-bot"},
        "issue": {"number": 2738},
        "comment": {
            "user": {"login": "nonkun12"},
            "body": f"/distributed-loop execute_task_id={task_id} confirm_execution=true reviewed=true",
            "author_association": "OWNER",
        },
    }), encoding="utf-8")
    _bind_policy_catalog_digest(report_path, catalog_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_REPORT_PATH", report_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_CATALOG_PATH", catalog_path)
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "123456")
    monkeypatch.delenv("AUTONOMOUS_LOOP_EXECUTION_ENABLED", raising=False)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog_path))
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps([test_path]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")

    result = guarded_runtime._verify_catalog_execution_approval(base_sha, instruction)

    assert result["gate"] == "PASS"
    assert result["execution_authorized"] is True
    assert result["scope"] == "run_local_test_policy"
    assert result["task_id"] == task_id
    assert result["base_sha"] == base_sha


def test_catalog_execution_approval_rejects_non_owner_issue_comment(monkeypatch, tmp_path):
    task_id = "review-coverage-gap-d899162953"
    test_path = "tests/test_self_improvement_state.py"
    base_sha = "b" * 40
    instruction = "Append one atomic_write_jsonl replacement-failure regression test."
    report_path = tmp_path / "policy-report.json"
    catalog_path = tmp_path / "policy-catalog.json"
    event_path = tmp_path / "event.json"
    report_path.write_text(json.dumps({
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "admitted_allowed_path": test_path,
        "base_sha": base_sha,
    }), encoding="utf-8")
    catalog_path.write_text(json.dumps({"tasks": [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]}), encoding="utf-8")
    event_path.write_text(json.dumps({
        "sender": {"login": "nonkun12"},
        "repository": {"full_name": "nonkun12/line-bot"},
        "issue": {"number": 2738},
        "comment": {
            "user": {"login": "nonkun12"},
            "body": f"/distributed-loop execute_task_id={task_id} confirm_execution=true reviewed=true",
            "author_association": "MEMBER",
        },
    }), encoding="utf-8")
    _bind_policy_catalog_digest(report_path, catalog_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_REPORT_PATH", report_path)
    monkeypatch.setattr(guarded_runtime, "POLICY_ADMISSION_CATALOG_PATH", catalog_path)
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "123457")
    monkeypatch.delenv("AUTONOMOUS_LOOP_EXECUTION_ENABLED", raising=False)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog_path))
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps([test_path]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")

    result = guarded_runtime._verify_catalog_execution_approval(base_sha, instruction)

    assert result["gate"] == "BLOCKED"
    assert result["execution_authorized"] is False
