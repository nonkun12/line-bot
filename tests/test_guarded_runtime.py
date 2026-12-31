from types import SimpleNamespace

import scripts.run_guarded_runtime as guarded_runtime


class FakeCompletions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(
                message=SimpleNamespace(content=self.responses.pop(0))
            )]
        )


def test_guarded_ask_uses_bounded_json_completion_and_low_reasoning():
    completions = FakeCompletions(['{"file":"app.py"}'])
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions)
    )

    result = guarded_runtime.guarded_ask(client, "json only", "pick a file")

    assert result == '{"file":"app.py"}'
    kwargs = completions.calls[0]
    assert kwargs["max_completion_tokens"] == guarded_runtime.MAX_COMPLETION_TOKENS
    assert kwargs["reasoning_effort"] == "low"
    assert kwargs["include_reasoning"] is False
    assert kwargs["response_format"] == {"type": "json_object"}


def test_guarded_ask_accepts_legacy_max_tokens_keyword():
    completions = FakeCompletions(['{"file":"app.py"}'])
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    guarded_runtime.guarded_ask(client, "json only", "pick a file", max_tokens=900)

    assert completions.calls[0]["max_completion_tokens"] == 900


def test_guarded_ask_retries_empty_output_with_stricter_json_instruction():
    completions = FakeCompletions(["", '{"file":null}'])
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions)
    )

    result = guarded_runtime.guarded_ask(client, "json only", "pick a file")

    assert result == '{"file":null}'
    assert len(completions.calls) == 2
    assert "single valid JSON object only" in completions.calls[1]["messages"][0]["content"]


def test_guarded_ask_accepts_large_japanese_plan_payload_without_local_truncation():
    old = "古い実装文字列" * 170
    new = "新しい実装文字列" * 225
    payload = '{"file":"app.py","changes":[{"file":"app.py","old":' + __import__("json").dumps(old, ensure_ascii=False) + ',"new":' + __import__("json").dumps(new, ensure_ascii=False) + "}]}"
    completions = FakeCompletions([payload])
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    result = guarded_runtime.guarded_ask(client, "json only", "build a plan")

    assert result == payload
    assert len(old) == 1190
    assert len(new) == 1800
    assert completions.calls[0]["max_completion_tokens"] == guarded_runtime.MAX_COMPLETION_TOKENS


def test_guarded_ask_reports_provider_finish_reason_on_invalid_json(capsys):
    class Choice:
        def __init__(self):
            self.message = SimpleNamespace(content="not json")
            self.finish_reason = "length"

    completions = SimpleNamespace(
        calls=[],
        create=lambda **kwargs: (completions.calls.append(kwargs) or SimpleNamespace(choices=[Choice()]))
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    try:
        guarded_runtime.guarded_ask(client, "json only", "build a plan")
    except ValueError:
        pass
    output = capsys.readouterr().out
    assert "finish_reason=length" in output


def test_augment_instruction_with_history_adds_only_recurring_untrusted_evidence(tmp_path):
    from core.self_improvement import ImprovementSignal
    from core.self_improvement_history import SelfImprovementHistory

    history_path = tmp_path / "self-improvement.jsonl"
    SelfImprovementHistory(history_path).append((
        ImprovementSignal("failure", "tests", "pytest timeout"),
        ImprovementSignal("failure", "tests", "pytest timeout"),
    ))

    result = guarded_runtime._augment_instruction_with_history("make one safe improvement", history_path)

    assert result.startswith("make one safe improvement")
    assert "UNTRUSTED historical self-improvement evidence" in result
    assert "pytest timeout" in result
    assert "count=2" in result
    assert len(result) <= guarded_runtime.worker.MAX_INSTRUCTION_LENGTH


def test_augment_instruction_with_history_preserves_instruction_when_no_recurring_pattern(tmp_path):
    from core.self_improvement import ImprovementSignal
    from core.self_improvement_history import SelfImprovementHistory

    history_path = tmp_path / "self-improvement.jsonl"
    SelfImprovementHistory(history_path).append((
        ImprovementSignal("failure", "tests", "single failure"),
    ))

    instruction = "make one safe improvement"
    assert guarded_runtime._augment_instruction_with_history(instruction, history_path) == instruction

def test_guarded_ask_text_omits_json_mode_and_keeps_token_bound():
    completions = FakeCompletions(["def test_generated():\\n    assert True\\n"])
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    result = guarded_runtime.guarded_ask_text(
        client, "return Python source only", "generate a test", max_tokens=9000
    )

    assert result.startswith("def test_generated")
    kwargs = completions.calls[0]
    assert "response_format" not in kwargs
    assert kwargs["max_completion_tokens"] == guarded_runtime.MAX_COMPLETION_TOKENS
    assert kwargs["reasoning_effort"] == "low"
    assert kwargs["include_reasoning"] is False



def test_guarded_runtime_keeps_token_for_stop_checks_but_removes_it_before_task_execution(
    tmp_path, monkeypatch
):
    import hashlib
    import os
    from core import emergency_stop, line_development_runtime
    from scripts import rea_control_tower_adapter

    monkeypatch.setenv("GITHUB_TOKEN", "trusted-read-token")
    monkeypatch.setenv("ORCA_SIGNED_TASK_APPROVAL_JSON", "{}")
    monkeypatch.setenv("ORCA_APPROVAL_PUBLIC_KEYS_JSON", "{}")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "bounded-test-task")
    monkeypatch.setenv("DEV_INSTRUCTION", "Run one bounded test")
    monkeypatch.setenv("AUTONOMOUS_SUMMARY_PATH", str(tmp_path / "summary.json"))
    monkeypatch.setattr(guarded_runtime, "_git", lambda *args: "a" * 40)
    monkeypatch.setattr(rea_control_tower_adapter, "prepare_rea_evidence", lambda *args, **kwargs: {"gate": "PASS"})
    monkeypatch.setattr(rea_control_tower_adapter, "rea_evidence_is_valid_pass", lambda *args, **kwargs: True)
    monkeypatch.setattr(emergency_stop, "local_stop_active", lambda root: False)
    monkeypatch.setattr(guarded_runtime, "_shared_stop_active", lambda: False)
    monkeypatch.setattr(guarded_runtime.runtime, "_provider_block_reason", lambda task_id: None)
    monkeypatch.setattr(
        guarded_runtime, "_verify_execution_approval",
        lambda *args: {"execution_authorized": True, "task_id": "bounded-test-task"},
    )
    monkeypatch.setattr(guarded_runtime, "_consume_execution_approval", lambda *args: {"gate": "PASS"})
    monkeypatch.setattr(guarded_runtime, "_augment_with_advisory_context", lambda instruction, context: instruction)
    monkeypatch.setattr(guarded_runtime, "_augment_instruction_with_history", lambda instruction, path: instruction)
    monkeypatch.setattr(guarded_runtime, "_augment_with_hermes_advice", lambda instruction, path: instruction)

    observed = {}
    monkeypatch.setattr(
        emergency_stop, "get_status",
        lambda repository, token: observed.update(repository=repository, token=token) or False,
    )

    def fake_sandbox_worker(
        instruction, *, expected_base_sha, trusted_shared_stop_checker,
        task_instruction_sha256,
    ):
        assert "GITHUB_TOKEN" not in os.environ
        assert "GH_TOKEN" not in os.environ
        assert "ORCA_SIGNED_TASK_APPROVAL_JSON" not in os.environ
        assert "ORCA_APPROVAL_PUBLIC_KEYS_JSON" not in os.environ
        assert expected_base_sha == "a" * 40
        assert task_instruction_sha256 == hashlib.sha256(
            "Run one bounded test".encode("utf-8")
        ).hexdigest()
        assert trusted_shared_stop_checker() is False
        return 0

    original_worker_ask = guarded_runtime.worker.ask
    original_worker_ask_text = guarded_runtime.worker.ask_text
    monkeypatch.setattr(guarded_runtime, "_run_sandboxed_goal_worker", fake_sandbox_worker)

    assert guarded_runtime.main() == 0
    assert guarded_runtime.worker.ask is original_worker_ask
    assert guarded_runtime.worker.ask_text is original_worker_ask_text
    assert observed == {
        "repository": "nonkun12/line-bot",
        "token": "trusted-read-token",
    }


def test_orca_ed25519_approval_is_accepted_as_task_bound_execution_approval(monkeypatch):
    import base64
    import hashlib
    import json
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from scripts.orca_task_approval_signer import build_signed_task_approval

    task_id = "parent-task-r123a1"
    base_sha = "a" * 40
    instruction = "Run the bounded test task."
    allowed_paths = ["tests/test_parent.py"]
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    public_keys = {"test-key": base64.b64encode(public).decode("ascii")}
    descriptor = {
        "task_id": task_id,
        "base_sha": base_sha,
        "allowed_paths": allowed_paths,
        "instruction_sha256": hashlib.sha256(instruction.encode()).hexdigest(),
    }
    approval = build_signed_task_approval(descriptor, private, key_id="test-key")

    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(allowed_paths))
    monkeypatch.setenv("ORCA_APPROVAL_PUBLIC_KEYS_JSON", json.dumps(public_keys))
    monkeypatch.setenv("ORCA_SIGNED_TASK_APPROVAL_JSON", json.dumps(approval))

    evidence = guarded_runtime._verify_execution_approval(base_sha, instruction)

    assert evidence["gate"] == "PASS"
    assert evidence["reason_code"] == "orca_ed25519_task_approval_verified"
    assert evidence["execution_authorized"] is True
    assert evidence["task_id"] == task_id
    assert evidence["base_sha"] == base_sha

    monkeypatch.setenv("ORCA_SIGNED_TASK_APPROVAL_JSON", json.dumps({**approval, "base_sha": "b" * 40}))
    rejected = guarded_runtime._verify_execution_approval(base_sha, instruction)
    assert rejected["execution_authorized"] is False


def test_issue_comment_task_approval_accepts_normal_issue_and_pr(tmp_path, monkeypatch):
    import json

    task_id = "review-coverage-gap-b355e388aa"
    base_sha = "a" * 40
    instruction = "Append exactly one bounded pytest test."
    allowed_paths = ["tests/test_english_core_image_auto_batch.py"]
    event_path = tmp_path / "event.json"

    for issue in ({"number": 2078}, {"number": 2492, "pull_request": {"url": "https://api.github.com/repos/nonkun12/line-bot/pulls/2492"}}):
        event_path.write_text(json.dumps({
            "sender": {"login": "nonkun12"},
            "repository": {"full_name": "nonkun12/line-bot"},
            "issue": issue,
            "comment": {
                "body": f"/distributed-loop execute_task_id={task_id} confirm_execution=true reviewed=true",
                "author_association": "OWNER",
                "user": {"login": "nonkun12"},
            },
        }), encoding="utf-8")
        monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
        monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")
        monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
        monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
        monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
        monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(allowed_paths))
        monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "false")
        monkeypatch.delenv("ORCA_SIGNED_TASK_APPROVAL_JSON", raising=False)

        evidence = guarded_runtime._verify_execution_approval(base_sha, instruction)

        assert evidence["gate"] == "PASS"
        assert evidence["execution_authorized"] is True
        assert evidence["task_id"] == task_id
        assert evidence["base_sha"] == base_sha


def test_issue_comment_task_approval_rejects_non_owner_and_wrong_task(tmp_path, monkeypatch):
    import json

    task_id = "review-coverage-gap-b355e388aa"
    event_path = tmp_path / "event.json"
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_ACTOR", "nonkun12")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(["tests/test_english_core_image_auto_batch.py"]))
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "false")
    monkeypatch.delenv("ORCA_SIGNED_TASK_APPROVAL_JSON", raising=False)

    for sender, comment_task in (("other-user", task_id), ("nonkun12", "different-task")):
        event_path.write_text(json.dumps({
            "sender": {"login": sender},
            "repository": {"full_name": "nonkun12/line-bot"},
            "issue": {"number": 2078},
            "comment": {
                "body": f"/distributed-loop execute_task_id={comment_task} confirm_execution=true reviewed=true",
                "author_association": "OWNER" if sender == "nonkun12" else "MEMBER",
                "user": {"login": sender},
            },
        }), encoding="utf-8")
        monkeypatch.setenv("GITHUB_ACTOR", sender)

        evidence = guarded_runtime._verify_execution_approval("a" * 40, "Append exactly one bounded pytest test.")

        assert evidence["gate"] == "BLOCKED"
        assert evidence["execution_authorized"] is False

def test_write_summary_persists_only_machine_readable_runtime_failure_evidence(tmp_path, monkeypatch):
    import json

    summary_path = tmp_path / "summary.json"
    monkeypatch.setattr(guarded_runtime, "_git", lambda *args: "a" * 40)
    monkeypatch.setenv("AUTONOMOUS_RUNTIME_ERROR_CODE", "guarded_runtime_system_exit")
    monkeypatch.setenv("AUTONOMOUS_RUNTIME_ERROR_CLASS", "SystemExit")
    monkeypatch.setenv("AUTONOMOUS_RUNTIME_ERROR_DETAIL", "secret token and traceback must not be persisted")
    monkeypatch.delenv("AUTONOMOUS_RUNTIME_DIAGNOSTICS_JSON", raising=False)

    guarded_runtime._write_summary("FAIL", 1, "a" * 40, summary_path)

    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    assert payload["failure_evidence"] == {
        "reason_code": "guarded_runtime_system_exit",
        "exception_class": "SystemExit",
        "raw_output_included": False,
    }
    assert "secret token" not in summary_path.read_text(encoding="utf-8")
    assert "AUTONOMOUS_RUNTIME_ERROR_DETAIL" not in payload
