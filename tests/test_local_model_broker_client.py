from __future__ import annotations

import json
import socket
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from core.local_model_client import LocalModelClient, LocalModelError
from scripts import gemma_model_broker as broker_module
from scripts.autonomous_worker_sandbox import (
    WORKER_ENV_ALLOWLIST,
    WorkerSandboxError,
    build_worker_sandbox_command,
)


def test_local_model_client_uses_unix_socket_without_tcp_fallback(tmp_path, monkeypatch):
    response = {
        "choices": [{"message": {"content": "{\"decision\": \"ok\"}"}, "finish_reason": "stop"}]
    }
    monkeypatch.setattr(
        broker_module, "_proxy",
        lambda raw: (200, json.dumps(response).encode()),
    )
    socket_path = tmp_path / "gemma.sock"
    broker = broker_module.GemmaModelBroker(socket_path).start()
    try:
        client = LocalModelClient(
            "http://127.0.0.1:9379/v1", "gemma4-e2b", "openai-compatible",
            timeout=5, unix_socket_path=str(socket_path),
        )
        result = client.chat.completions.create(
            model="gemma4-e2b",
            messages=[{"role": "user", "content": "Return JSON."}],
            temperature=0,
            max_completion_tokens=64,
            response_format={"type": "json_object"},
        )
        assert result.choices[0].message.content == "{\"decision\": \"ok\"}"
    finally:
        broker.close()


def test_local_model_client_rejects_unix_socket_for_other_model_or_endpoint(tmp_path):
    socket_path = tmp_path / "placeholder.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(socket_path))
    try:
        with pytest.raises(LocalModelError, match="unix_socket_configuration_invalid"):
            LocalModelClient(
                "http://127.0.0.1:9379/v1", "other-model", "openai-compatible",
                unix_socket_path=str(socket_path),
            )
    finally:
        server.close()
        socket_path.unlink(missing_ok=True)


def test_worker_environment_allows_only_bounded_broker_configuration():
    assert "RSI_LOCAL_MODEL_UNIX_SOCKET" in WORKER_ENV_ALLOWLIST
    with pytest.raises(WorkerSandboxError, match="environment_key_not_allowlisted"):
        from scripts.autonomous_worker_sandbox import _worker_environment
        _worker_environment({"GITHUB_TOKEN": "never-forward"})


def test_bubblewrap_mounts_only_the_explicit_broker_socket(tmp_path, monkeypatch):
    import scripts.autonomous_worker_sandbox as sandbox

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    socket_path = tmp_path / "broker.sock"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(socket_path))
    socket_path.chmod(0o600)
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(sandbox, "_runtime_directories", lambda python: [Path(sys.prefix)])
    try:
        command = build_worker_sandbox_command(
            repo, ["-m", "scripts.run_guarded_runtime"],
            environment={"DEV_INSTRUCTION": "test"},
            broker_socket_path=socket_path,
        )
        assert "--unshare-user" in command
        assert "--unshare-net" not in command
        assert "--bind" in command
        bind_index = next(
            index for index, item in enumerate(command[:-2])
            if item == "--bind" and command[index + 1] == str(socket_path)
        )
        assert command[bind_index + 1] == str(socket_path)
        assert command[bind_index + 2] == "/run/gemma-model-broker.sock"
    finally:
        listener.close()
        socket_path.unlink(missing_ok=True)


def test_bubblewrap_rejects_non_socket_broker_path(tmp_path, monkeypatch):
    import scripts.autonomous_worker_sandbox as sandbox

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    regular_file = tmp_path / "not-a-socket"
    regular_file.write_text("no")
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(sandbox, "_runtime_directories", lambda python: [Path(sys.prefix)])
    with pytest.raises(WorkerSandboxError, match="broker_socket_invalid"):
        build_worker_sandbox_command(
            repo, ["-c", "pass"], environment={"DEV_INSTRUCTION": "test"},
            broker_socket_path=regular_file,
        )
