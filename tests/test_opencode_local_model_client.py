from __future__ import annotations

import json
import subprocess

import pytest

from core.opencode_local_model_client import (
    OpenCodeLocalModelClient,
    OpenCodeLocalModelError,
)


def _configured_root(tmp_path):
    core_dir = tmp_path / "core"
    core_dir.mkdir(parents=True)
    config = {
        "default_agent": "loop-developer",
        "providers": {
            "litert-local": {
                "models": {
                    "gemma4-e2b-32k": {
                        "limit": {"context": 32768, "output": 2500}
                    }
                }
            }
        },
        "agents": {"loop-developer": {"mode": "primary"}, "loop-admission": {"mode": "primary"}},
    }
    (core_dir / "opencode.json").write_text(json.dumps(config), encoding="utf-8")
    return tmp_path


def test_opencode_client_invokes_only_the_configured_local_agent(monkeypatch, tmp_path):
    import core.opencode_local_model_client as module

    root = _configured_root(tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, stdout="PLAN_OK\n", stderr="")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379",
        "gemma4-e2b-32k",
        "openai-compatible",
        timeout=90,
        repo_root=root,
    )
    response = client.chat.completions.create(
        model=client.model,
        messages=[
            {"role": "system", "content": "Return a plan."},
            {"role": "user", "content": "Inspect the test boundary."},
        ],
        temperature=0,
        max_completion_tokens=200,
    )

    assert response.choices[0].message.content == "PLAN_OK"
    assert response.choices[0].finish_reason == "stop"
    assert captured["command"][1:5] == [
        "run", "--standalone", "--agent", "loop-developer"
    ]
    assert captured["command"][5:7] == [
        "--model", "litert-local/gemma4-e2b-32k"
    ]
    prompt = captured["command"][-1]
    assert "[SYSTEM MESSAGE]\nReturn a plan." in prompt
    assert "[USER MESSAGE]\nInspect the test boundary." in prompt
    assert captured["kwargs"]["cwd"] == root
    assert captured["kwargs"]["timeout"] == 90
    assert captured["kwargs"]["env"]["OPENCODE_DISABLE_FREE_MODELS"] == "1"
    assert '"loop-developer"' in captured["kwargs"]["env"]["OPENCODE_CONFIG_CONTENT"]
    config = json.loads(captured["kwargs"]["env"]["OPENCODE_CONFIG_CONTENT"])
    assert config["providers"]["litert-local"]["models"]["gemma4-e2b-32k"]["limit"]["output"] == 2500


@pytest.mark.parametrize(
    "base_url,model,protocol",
    [
        ("https://remote.example/v1", "gemma4-e2b-32k", "openai-compatible"),
        ("http://127.0.0.1:9379", "unapproved-model", "openai-compatible"),
        ("http://127.0.0.1:9379", "gemma4-e2b-32k", "ollama"),
    ],
)
def test_opencode_client_rejects_non_allowlisted_model_or_endpoint(
    base_url, model, protocol
):
    with pytest.raises(OpenCodeLocalModelError, match="configuration_not_allowed"):
        OpenCodeLocalModelClient(base_url, model, protocol)


def test_opencode_client_requires_guarded_project_configuration(tmp_path, monkeypatch):
    import core.opencode_local_model_client as module

    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379",
        "gemma4-e2b-32k",
        "openai-compatible",
        repo_root=tmp_path,
    )
    with pytest.raises(OpenCodeLocalModelError, match="guarded_config_missing"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
        )


def test_opencode_client_enforces_json_object_response_mode(tmp_path, monkeypatch):
    import core.opencode_local_model_client as module

    root = _configured_root(tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        return subprocess.CompletedProcess(
            command, 0, stdout='{"decision":"REJECT"}', stderr=""
        )

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379",
        "gemma4-e2b-32k",
        "openai-compatible",
        repo_root=root,
    )
    response = client.chat.completions.create(
        model=client.model,
        messages=[{"role": "user", "content": "Classify this task."}],
        response_format={"type": "json_object"},
    )

    assert response.choices[0].message.content == '{"decision":"REJECT"}'
    assert "Return exactly one syntactically valid JSON object" in captured["command"][-1]


def test_opencode_client_rejects_invalid_json_object_output(tmp_path, monkeypatch):
    import core.opencode_local_model_client as module

    _configured_root(tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(
            command, 0, stdout="not-json", stderr=""
        ),
    )
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379",
        "gemma4-e2b-32k",
        "openai-compatible",
        repo_root=tmp_path,
    )
    with pytest.raises(OpenCodeLocalModelError, match="json_object_invalid"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
            response_format={"type": "json_object"},
        )


def test_opencode_client_enforces_json_schema_response_mode(tmp_path, monkeypatch):
    import core.opencode_local_model_client as module

    root = _configured_root(tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        return subprocess.CompletedProcess(
            command, 0, stdout='{"decision":"REJECT","reason":"not approved"}', stderr=""
        )

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379",
        "gemma4-e2b-32k",
        "openai-compatible",
        repo_root=root,
    )
    response = client.chat.completions.create(
        model=client.model,
        messages=[{"role": "user", "content": "Classify this task."}],
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "admission",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "decision": {"type": "string", "enum": ["APPROVE", "REJECT"]},
                        "reason": {"type": "string"},
                    },
                    "required": ["decision", "reason"],
                    "additionalProperties": False,
                },
            },
        },
    )

    assert json.loads(response.choices[0].message.content)["decision"] == "REJECT"
    assert "[JSON SCHEMA CONTRACT]" in captured["command"][-1]
    assert '"additionalProperties":false' in captured["command"][-1]


def test_opencode_client_rejects_json_schema_output_that_violates_contract(
    tmp_path, monkeypatch
):
    import core.opencode_local_model_client as module

    _configured_root(tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(
            command, 0, stdout='{"decision":"MAYBE","extra":true}', stderr=""
        ),
    )
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379",
        "gemma4-e2b-32k",
        "openai-compatible",
        repo_root=tmp_path,
    )
    with pytest.raises(OpenCodeLocalModelError, match="json_schema_output_invalid"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "schema": {
                        "type": "object",
                        "properties": {"decision": {"type": "string", "enum": ["APPROVE", "REJECT"]}},
                        "required": ["decision"],
                        "additionalProperties": False,
                    }
                },
            },
        )


def test_opencode_client_rejects_external_json_schema_refs(tmp_path, monkeypatch):
    import core.opencode_local_model_client as module

    _configured_root(tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379",
        "gemma4-e2b-32k",
        "openai-compatible",
        repo_root=tmp_path,
    )
    with pytest.raises(OpenCodeLocalModelError, match="external_ref_not_allowed"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
            response_format={
                "type": "json_schema",
                "json_schema": {"schema": {"$ref": "https://example.invalid/schema.json"}},
            },
        )


def test_opencode_client_sanitizes_process_failure(tmp_path, monkeypatch):
    import core.opencode_local_model_client as module

    _configured_root(tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")

    def fail(command, **kwargs):
        return subprocess.CompletedProcess(command, 17, stdout="", stderr="secret output")

    monkeypatch.setattr(module.subprocess, "run", fail)
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379",
        "gemma4-e2b-32k",
        "openai-compatible",
        repo_root=tmp_path,
    )
    with pytest.raises(OpenCodeLocalModelError, match="opencode_exit_17"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
        )



def test_opencode_client_accepts_bounded_600_second_timeout(tmp_path):
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379",
        "gemma4-e2b-32k",
        "openai-compatible",
        timeout=600,
        repo_root=tmp_path,
    )
    assert client.timeout == 600


def test_opencode_client_rejects_timeout_above_600_second_limit(tmp_path):
    with pytest.raises(OpenCodeLocalModelError, match="timeout_invalid"):
        OpenCodeLocalModelClient(
            "http://127.0.0.1:9379",
            "gemma4-e2b-32k",
            "openai-compatible",
            timeout=601,
            repo_root=tmp_path,
        )


def test_opencode_client_reports_timeout_as_sanitized_reason_code(tmp_path, monkeypatch):
    import core.opencode_local_model_client as module

    _configured_root(tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")

    def timeout(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"], output="private prompt", stderr="private stderr")

    monkeypatch.setattr(module.subprocess, "run", timeout)
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379",
        "gemma4-e2b-32k",
        "openai-compatible",
        timeout=240,
        repo_root=tmp_path,
    )
    with pytest.raises(OpenCodeLocalModelError, match="opencode_request_timeout"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
        )

def test_opencode_client_can_use_tool_free_admission_agent(tmp_path, monkeypatch):
    import core.opencode_local_model_client as module

    root = _configured_root(tmp_path)
    config_path = root / "core" / "opencode.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["agents"]["loop-admission"] = {"mode": "primary"}
    config_path.write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, stdout='{"decision":"REJECT","reason_code":"uncertain"}', stderr="")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379", "gemma4-e2b-32k", "openai-compatible",
        timeout=240, repo_root=root,
    )
    client.chat.completions.create(
        model=client.model,
        messages=[{"role": "user", "content": "Classify this task."}],
        agent="loop-admission",
        max_completion_tokens=96,
    )
    assert captured["command"][1:5] == ["run", "--standalone", "--agent", "loop-admission"]
    assert captured["command"][5:7] == ["--model", "litert-local/gemma4-admission-bounded"]
    config = json.loads(captured["kwargs"]["env"]["OPENCODE_CONFIG_CONTENT"])
    bounded = config["providers"]["litert-local"]["models"]["gemma4-admission-bounded"]
    assert bounded["modelID"] == "gemma4-e2b-32k"
    assert bounded["limit"]["output"] == 96
    assert config["agents"]["loop-admission"]["model"] == "litert-local/gemma4-admission-bounded"
    assert config["providers"]["litert-local"]["models"]["gemma4-e2b-32k"]["limit"]["output"] == 2500


def test_opencode_client_rejects_unapproved_agent(tmp_path):
    root = _configured_root(tmp_path)
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379", "gemma4-e2b-32k", "openai-compatible",
        repo_root=root,
    )
    with pytest.raises(OpenCodeLocalModelError, match="agent_not_allowed"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
            agent="arbitrary-agent",
        )


def test_repository_opencode_config_denies_grep_and_sensitive_reads():
    from pathlib import Path

    config = json.loads((Path(__file__).resolve().parents[1] / "core" / "opencode.json").read_text(encoding="utf-8"))
    permissions = config["permissions"]
    assert {"action": "grep", "resource": "*", "effect": "deny"} in permissions
    assert {"action": "read", "resource": "*.env", "effect": "deny"} in permissions
    assert {"action": "read", "resource": "*.env.*", "effect": "deny"} in permissions
    assert {"action": "read", "resource": "secrets/**", "effect": "deny"} in permissions



def test_worktree_opencode_client_factory_pins_distinct_roots(tmp_path):
    from core.isolated_worktree import WorktreeExecutionContext
    from core.opencode_local_model_client import create_worktree_opencode_client

    roots = [_configured_root(tmp_path / "worker-a"), _configured_root(tmp_path / "worker-b")]
    clients = [
        create_worktree_opencode_client(
            WorktreeExecutionContext(
                run_id="run-1",
                task_id=f"task-{index}",
                base_sha="a" * 40,
                worktree_path=str(root),
                allowed_paths=("core",),
            )
        )
        for index, root in enumerate(roots)
    ]
    assert clients[0] is not clients[1]
    assert clients[0].repo_root == roots[0].resolve()
    assert clients[1].repo_root == roots[1].resolve()
    assert clients[0].repo_root != clients[1].repo_root


def test_worktree_opencode_client_factory_rejects_missing_guarded_config(tmp_path):
    from core.isolated_worktree import WorktreeExecutionContext
    from core.opencode_local_model_client import create_worktree_opencode_client

    root = tmp_path / "worktree"
    root.mkdir()
    context = WorktreeExecutionContext(
        run_id="run-1",
        task_id="task-1",
        base_sha="a" * 40,
        worktree_path=str(root),
        allowed_paths=("core",),
    )
    with pytest.raises(OpenCodeLocalModelError, match="worktree_config_missing"):
        create_worktree_opencode_client(context)


def test_worktree_opencode_client_factory_rejects_symlink_root(tmp_path):
    from core.isolated_worktree import WorktreeExecutionContext
    from core.opencode_local_model_client import create_worktree_opencode_client

    real = _configured_root(tmp_path / "real")
    link = tmp_path / "linked"
    link.symlink_to(real, target_is_directory=True)
    context = WorktreeExecutionContext(
        run_id="run-1",
        task_id="task-1",
        base_sha="a" * 40,
        worktree_path=str(link),
        allowed_paths=("core",),
    )
    with pytest.raises(OpenCodeLocalModelError, match="worktree_symlink_rejected"):
        create_worktree_opencode_client(context)


@pytest.mark.parametrize(
    "bad_output",
    [
        '["array"]',
        '"string"',
        "42",
        "null",
        "true",
        "false",
        ' ```json\n{"a":1}\n``` ',
        '{"a":1} trailing text',
        "NaN",
        "Infinity",
        "-Infinity",
    ],
)
def test_opencode_client_rejects_non_object_or_nonstandard_json_output(
    tmp_path, monkeypatch, bad_output
):
    import core.opencode_local_model_client as module

    _configured_root(tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(
            command, 0, stdout=bad_output, stderr=""
        ),
    )
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379",
        "gemma4-e2b-32k",
        "openai-compatible",
        repo_root=tmp_path,
    )
    with pytest.raises(OpenCodeLocalModelError, match="json_object_invalid"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
            response_format={"type": "json_object"},
        )


def test_opencode_client_rejects_empty_json_object_output(tmp_path, monkeypatch):
    import core.opencode_local_model_client as module

    _configured_root(tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(
            command, 0, stdout="", stderr=""
        ),
    )
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:9379",
        "gemma4-e2b-32k",
        "openai-compatible",
        repo_root=tmp_path,
    )
    with pytest.raises(OpenCodeLocalModelError, match="opencode_output_empty"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
            response_format={"type": "json_object"},
        )
