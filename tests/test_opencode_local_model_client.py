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
    core_dir.mkdir()
    config = {
        "default_agent": "loop-developer",
        "providers": {
            "ollama": {
                "models": {
                    "lfm3:1.7b-qad-q4_0": {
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
        "http://127.0.0.1:11434",
        "lfm3:1.7b-qad-q4_0",
        "ollama",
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
        "--model", "ollama/lfm3:1.7b-qad-q4_0"
    ]
    prompt = captured["command"][-1]
    assert "[SYSTEM MESSAGE]\nReturn a plan." in prompt
    assert "[USER MESSAGE]\nInspect the test boundary." in prompt
    assert captured["kwargs"]["cwd"] == root
    assert captured["kwargs"]["timeout"] == 90
    assert captured["kwargs"]["env"]["OPENCODE_DISABLE_FREE_MODELS"] == "1"
    assert '"loop-developer"' in captured["kwargs"]["env"]["OPENCODE_CONFIG_CONTENT"]
    config = json.loads(captured["kwargs"]["env"]["OPENCODE_CONFIG_CONTENT"])
    assert config["providers"]["ollama"]["models"]["lfm3:1.7b-qad-q4_0"]["limit"]["output"] == 2500


@pytest.mark.parametrize(
    "base_url,model,protocol",
    [
        ("https://remote.example/v1", "lfm3:1.7b-qad-q4_0", "ollama"),
        ("http://127.0.0.1:11434", "unapproved-model", "ollama"),
        ("http://127.0.0.1:11434", "lfm3:1.7b-qad-q4_0", "openai-compatible"),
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
        "http://127.0.0.1:11434",
        "lfm3:1.7b-qad-q4_0",
        "ollama",
        repo_root=tmp_path,
    )
    with pytest.raises(OpenCodeLocalModelError, match="guarded_config_missing"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
        )


def test_opencode_client_rejects_unsupported_response_schema(tmp_path, monkeypatch):
    import core.opencode_local_model_client as module

    _configured_root(tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:11434",
        "lfm3:1.7b-qad-q4_0",
        "ollama",
        repo_root=tmp_path,
    )
    with pytest.raises(OpenCodeLocalModelError, match="response_format_not_supported"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
            response_format={"type": "json_object"},
        )


def test_opencode_client_sanitizes_process_failure(tmp_path, monkeypatch):
    import core.opencode_local_model_client as module

    _configured_root(tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")

    def fail(command, **kwargs):
        return subprocess.CompletedProcess(command, 17, stdout="", stderr="secret output")

    monkeypatch.setattr(module.subprocess, "run", fail)
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:11434",
        "lfm3:1.7b-qad-q4_0",
        "ollama",
        repo_root=tmp_path,
    )
    with pytest.raises(OpenCodeLocalModelError, match="opencode_exit_17"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
        )



def test_opencode_client_accepts_bounded_600_second_timeout(tmp_path):
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:11434",
        "lfm3:1.7b-qad-q4_0",
        "ollama",
        timeout=600,
        repo_root=tmp_path,
    )
    assert client.timeout == 600


def test_opencode_client_rejects_timeout_above_600_second_limit(tmp_path):
    with pytest.raises(OpenCodeLocalModelError, match="timeout_invalid"):
        OpenCodeLocalModelClient(
            "http://127.0.0.1:11434",
            "lfm3:1.7b-qad-q4_0",
            "ollama",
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
        "http://127.0.0.1:11434",
        "lfm3:1.7b-qad-q4_0",
        "ollama",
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
        "http://127.0.0.1:11434", "lfm3:1.7b-qad-q4_0", "ollama",
        timeout=240, repo_root=root,
    )
    client.chat.completions.create(
        model=client.model,
        messages=[{"role": "user", "content": "Classify this task."}],
        agent="loop-admission",
        max_completion_tokens=512,
    )
    assert captured["command"][1:5] == ["run", "--standalone", "--agent", "loop-admission"]
    assert captured["command"][5:7] == ["--model", "ollama/lfm3-admission-bounded"]
    config = json.loads(captured["kwargs"]["env"]["OPENCODE_CONFIG_CONTENT"])
    bounded = config["providers"]["ollama"]["models"]["lfm3-admission-bounded"]
    assert bounded["modelID"] == "lfm3:1.7b-qad-q4_0"
    assert bounded["limit"]["output"] == 512
    assert config["agents"]["loop-admission"]["model"] == "ollama/lfm3-admission-bounded"
    assert config["providers"]["ollama"]["models"]["lfm3:1.7b-qad-q4_0"]["limit"]["output"] == 2500


def test_opencode_client_rejects_unapproved_agent(tmp_path):
    root = _configured_root(tmp_path)
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:11434", "lfm3:1.7b-qad-q4_0", "ollama",
        repo_root=root,
    )
    with pytest.raises(OpenCodeLocalModelError, match="agent_not_allowed"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
            agent="arbitrary-agent",
        )


def test_opencode_client_rejects_admission_output_limit_above_512(tmp_path, monkeypatch):
    import core.opencode_local_model_client as module

    root = _configured_root(tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/opencode")
    client = OpenCodeLocalModelClient(
        "http://127.0.0.1:11434", "lfm3:1.7b-qad-q4_0", "ollama", repo_root=root,
    )
    with pytest.raises(OpenCodeLocalModelError, match="admission_token_limit_invalid"):
        client.chat.completions.create(
            model=client.model,
            messages=[{"role": "user", "content": "test"}],
            agent="loop-admission",
            max_completion_tokens=513,
        )
