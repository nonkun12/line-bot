import json
import subprocess

import pytest

from core.opencode_local_model_client import (
    OpenCodeLocalModelClient,
    OpenCodeLocalModelError,
)


def _client(tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "core" / "opencode.json").write_text(
        json.dumps({
            "agents": {
                "loop-developer": {
                    "description": "read only",
                    "mode": "primary",
                    "system": "planner",
                    "permissions": [{"action": "*", "resource": "*", "effect": "deny"}],
                }
            }
        }),
        encoding="utf-8",
    )
    target = tmp_path / "tests" / "test_sample.py"
    target.write_text("def test_existing():\n    assert True\n", encoding="utf-8")
    return OpenCodeLocalModelClient(
        "http://127.0.0.1:9379",
        "gemma4-e2b-32k",
        "openai-compatible",
        repo_root=tmp_path,
    ), target


def test_editor_uses_exact_file_permission_and_never_grants_shell(monkeypatch, tmp_path):
    import core.opencode_local_model_client as module

    client, target = _client(tmp_path)
    candidate = target.read_text(encoding="utf-8") + "\n\ndef test_new_boundary():\n    assert 1 == 1\n"
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_sample.py"]')
    monkeypatch.setattr(module.shutil, "which", lambda _name: "/usr/bin/opencode")
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        if command[:3] == ["git", "status", "--porcelain=v1"]:
            if len(calls) == 1:
                return subprocess.CompletedProcess(command, 0, "", "")
            return subprocess.CompletedProcess(command, 0, " M tests/test_sample.py\n", "")
        assert command[0] == "/usr/bin/opencode"
        config = json.loads(kwargs["env"]["OPENCODE_CONFIG_CONTENT"])
        permissions = config["agents"]["loop-editor"]["permissions"]
        assert {"action": "edit", "resource": "tests/test_sample.py", "effect": "allow"} in permissions
        assert {"action": "*", "resource": "*", "effect": "deny"} in permissions
        assert {"action": "read", "resource": "*.env", "effect": "deny"} in permissions
        assert {"action": "read", "resource": "*.env.*", "effect": "deny"} in permissions
        assert {"action": "read", "resource": "secrets/**", "effect": "deny"} in permissions
        assert {"action": "external_directory", "resource": "*", "effect": "deny"} in permissions
        assert {"action": "grep", "resource": "*", "effect": "deny"} in permissions
        assert not any(item.get("action") == "shell" and item.get("effect") == "allow" for item in permissions)
        assert "--agent" in command and "loop-editor" in command
        target.write_text(candidate, encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "edited", "")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    result = client.edit_file_candidate(
        path="tests/test_sample.py",
        instruction="Add one boundary test for the empty input case.",
    )
    assert result == candidate
    assert len(calls) == 3


def test_editor_rejects_path_not_in_task_manifest_before_process_start(monkeypatch, tmp_path):
    import core.opencode_local_model_client as module

    client, _target = _client(tmp_path)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_other.py"]')
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("process must not start"),
    )
    with pytest.raises(OpenCodeLocalModelError, match="scope_mismatch"):
        client.edit_file_candidate(
            path="tests/test_sample.py",
            instruction="Add one test.",
        )


def test_editor_rejects_any_second_changed_path(monkeypatch, tmp_path):
    import core.opencode_local_model_client as module

    client, target = _client(tmp_path)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_sample.py"]')
    monkeypatch.setattr(module.shutil, "which", lambda _name: "/usr/bin/opencode")
    calls = 0

    def fake_run(command, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[0] == "/usr/bin/opencode":
            target.write_text("def test_candidate():\n    assert True\n", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, "edited", "")
        return subprocess.CompletedProcess(
            command, 0, " M tests/test_sample.py\n M tests/test_other.py\n", ""
        )

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    with pytest.raises(OpenCodeLocalModelError, match="changed_paths_invalid"):
        client.edit_file_candidate(
            path="tests/test_sample.py",
            instruction="Add one test.",
        )


def test_review_gap_runtime_uses_opencode_candidate_then_safe_append_only_apply(monkeypatch, tmp_path):
    import core.line_development_runtime as runtime
    import scripts.line_development_worker_v2 as worker
    from core.multi_agent import AgentRole, AgentTask

    path = "tests/test_sample.py"
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    original = "def test_existing():\n    assert True\n"
    candidate = original + "\n\ndef test_empty_boundary():\n    assert not ''.strip()\n"
    expected_applied = original + "\ndef test_empty_boundary():\n    assert not ''.strip()\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "_is_shared_policy_autonomous", lambda _path: True)
    monkeypatch.setattr(worker, "restore", lambda _paths: target.write_text(original, encoding="utf-8"))
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_sample.py"]')

    class FakeEditor:
        protocol = "opencode-litert-local"

        def edit_file_candidate(self, *, path, instruction, failure_context=""):
            assert path == "tests/test_sample.py"
            assert instruction
            assert failure_context == ""
            target.write_text(candidate, encoding="utf-8")
            return candidate

    state = runtime.DevelopmentState(
        client=FakeEditor(),
        instruction="新しい回帰テストを1件追加してください。変更は指定テストファイル1つだけです。",
        autonomous_task_id="review-coverage-gap-0123456789",
    )
    state.chosen = path
    assert runtime._is_review_coverage_gap_task(state, state.autonomous_task_id)
    executor = runtime.DevelopmentExecutor(state)
    result = executor.execute(
        AgentTask("implementer", AgentRole.IMPLEMENTER, "Add the regression test.")
    )

    assert result.success is True
    assert "OpenCode authored" in result.summary
    assert target.read_text(encoding="utf-8") == expected_applied
    assert state.touched == [path]



def test_runtime_restores_partial_edit_when_opencode_raises(monkeypatch, tmp_path):
    import core.line_development_runtime as runtime
    import scripts.line_development_worker_v2 as worker
    from core.multi_agent import AgentRole, AgentTask

    path = "tests/test_sample.py"
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    original = "def test_existing():\\n    assert True\\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "_is_shared_policy_autonomous", lambda _path: True)
    restore_calls = []

    def restore(paths):
        restore_calls.append(list(paths))
        target.write_text(original, encoding="utf-8")

    monkeypatch.setattr(worker, "restore", restore)
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_sample.py"]')

    class FailingEditor:
        protocol = "opencode-ollama"

        def edit_file_candidate(self, *, path, instruction, failure_context=""):
            target.write_text("partial unsafe edit\\n", encoding="utf-8")
            raise RuntimeError("simulated OpenCode failure")

    state = runtime.DevelopmentState(
        client=FailingEditor(),
        instruction="Add one bounded regression test.",
        autonomous_task_id="review-coverage-gap-0123456789",
    )
    state.chosen = path
    executor = runtime.DevelopmentExecutor(state)
    result = executor._apply_opencode_append_only_test(
        AgentTask("implementer", AgentRole.IMPLEMENTER, "Add the regression test."),
        "Add one bounded regression test.",
    )

    assert result.success is False
    assert "rollback=verified" in result.summary
    assert restore_calls == [[path]]
    assert target.read_text(encoding="utf-8") == original
    assert state.touched in (None, [])
