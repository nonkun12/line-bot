from __future__ import annotations

import inspect
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from urllib.request import ProxyHandler, build_opener

import pytest

from core import creator_critic_runtime as runtime
from core.ai_factory_stage132_local_models import LocalModelConfig, OllamaLoopbackClient


class _FakeRunner:
    def __init__(self, *, stdout="", returncode=0, timeout_error=False):
        self.stdout = stdout
        self.returncode = returncode
        self.timeout_error = timeout_error
        self.commands: list[list[str]] = []
        self.schemas: list[str] = []
        self.inputs: list[str | None] = []

    def __call__(self, command, **kwargs):
        self.commands.append(list(command))
        self.inputs.append(kwargs.get("input"))
        if "--schema" in command:
            schema_path = command[command.index("--schema") + 1]
            self.schemas.append(Path(schema_path).read_text(encoding="utf-8"))
        if self.timeout_error:
            raise subprocess.TimeoutExpired(command, 1)
        return subprocess.CompletedProcess(command, self.returncode, self.stdout, "")


def _fake_critic_client(output="Review notes", digest_ok=True):
    """A real loopback-pinned client with only its network call stubbed out."""
    client = OllamaLoopbackClient(LocalModelConfig(
        "lfm3:1.7b-qad-q4_0", base_url="http://127.0.0.1:11434"
    ))
    calls: list[tuple[str, str]] = []

    def fake_chat(*, system, prompt):
        calls.append((system, prompt))
        return output

    client.chat = fake_chat
    digest_calls: list[str] = []

    def fake_verify(expected_digest):
        digest_calls.append(expected_digest)
        return digest_ok

    client.verify_model_digest = fake_verify
    return client, calls, digest_calls


def test_fm_creator_uses_on_device_model_with_guided_schema():
    runner = _FakeRunner(stdout='{"proposal": "one bounded change"}')

    result = runtime.fm_model_call("propose", executable="/usr/bin/fm", runner=runner)

    assert result == "one bounded change"
    command = runner.commands[0]
    assert command[0] == "/usr/bin/fm"
    assert command[1] == "respond"
    assert command.count("--model") == 1
    assert command[command.index("--model") + 1] == "system"
    assert "--no-stream" in command and "--greedy" in command
    # The prompt is stdin-only: it is never a CLI token.
    assert runner.inputs[0] == "propose"
    assert "propose" not in command
    # No cloud or remote escape hatch is passed to the on-device binary.
    assert "pcc" not in command
    assert not any("--model-provider" in part or "--tool" in part for part in command)
    schema = json.loads(runner.schemas[0])
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["proposal"]
    assert schema["x-order"] == ["proposal"]


@pytest.mark.parametrize("injected", [
    "--model=pcc",
    "--model=cloud",
    "--model=pcc --model-provider http://evil.example",
    "--model=cloud --model-provider http://evil.example",
    "--definitely-not-an-option",
    "--schema /etc/passwd",
    "--model=pcc\n--greedy",
])
def test_fm_creator_prompt_cannot_become_a_cli_option(injected):
    """A hostile prompt stays in stdin; the CLI model binding is immutable."""

    def reject_cloud_switch(command, **kwargs):
        argv = " ".join(command)
        assert "pcc" not in argv
        assert "cloud" not in argv
        assert "--model-provider" not in argv
        assert injected not in command
        assert command.count("--model") == 1
        assert command[command.index("--model") + 1] == "system"
        assert kwargs["input"] == injected
        return subprocess.CompletedProcess(
            command, 0, '{"proposal": "treated as untrusted text"}', ""
        )

    result = runtime.fm_model_call(
        injected, executable="/usr/bin/fm", runner=reject_cloud_switch
    )

    assert result == "treated as untrusted text"


def test_fm_creator_uses_private_on_device_constant_even_if_public_alias_changes(monkeypatch):
    runner = _FakeRunner(stdout='{"proposal": "still on device"}')
    monkeypatch.setattr(runtime, "FM_MODEL", "pcc")

    result = runtime.fm_model_call("propose", executable="/usr/bin/fm", runner=runner)

    assert result == "still on device"
    assert runner.commands[0][runner.commands[0].index("--model") + 1] == "system"


@pytest.mark.parametrize(
    "stdout",
    ["", "not json", '{"proposal": ""}', '{"other": "x"}', '{"proposal": 7}'],
)
def test_fm_creator_fails_closed_on_invalid_output(stdout):
    with pytest.raises(runtime.LocalCreatorError):
        runtime.fm_model_call("propose", executable="/usr/bin/fm", runner=_FakeRunner(stdout=stdout))


def test_fm_creator_fails_closed_when_binary_is_missing(monkeypatch):
    monkeypatch.setattr(runtime.shutil, "which", lambda _name: None)
    with pytest.raises(runtime.LocalCreatorError, match="binary_missing"):
        runtime.fm_model_call("propose", executable=None, runner=_FakeRunner())


def test_fm_timeout_kills_entire_process_group_and_reaps_process(monkeypatch):
    events = []
    communicate_calls = []

    class FakeProcess:
        pid = 4242
        returncode = None

        def communicate(self, *, input=None, timeout=None):
            communicate_calls.append({"input": input, "timeout": timeout})
            if timeout is not None:
                raise subprocess.TimeoutExpired(["fm"], timeout)
            self.returncode = -9
            events.append(("reaped", self.returncode))
            return ("", "")

        def kill(self):
            events.append(("fallback_kill", self.pid))

    captured = {}

    def fake_popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(runtime.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        runtime.os, "killpg",
        lambda pid, sig: events.append(("killpg", pid, sig)),
    )

    with pytest.raises(runtime.LocalCreatorError, match="fm_creator_timeout"):
        runtime.fm_model_call("propose", executable="/usr/bin/fm", timeout=1)

    assert captured["kwargs"]["start_new_session"] is True
    assert communicate_calls == [
        {"input": "propose", "timeout": 1},
        {"input": None, "timeout": None},
    ]
    assert events == [
        ("killpg", 4242, runtime.signal.SIGKILL),
        ("reaped", -9),
    ]


def test_fm_creator_fails_closed_on_nonzero_exit_and_timeout():
    with pytest.raises(runtime.LocalCreatorError):
        runtime.fm_model_call("propose", executable="/usr/bin/fm", runner=_FakeRunner(returncode=2))
    with pytest.raises(runtime.LocalCreatorError):
        runtime.fm_model_call("propose", executable="/usr/bin/fm", runner=_FakeRunner(timeout_error=True))


def test_lfm3_critic_verifies_digest_before_using_injected_loopback_client(monkeypatch):
    monkeypatch.setenv("RSI_LFM3_MODEL_DIGEST", "7" * 64)
    client, calls, digest_calls = _fake_critic_client("HOLD: supply failing test output")

    result = runtime.lfm3_model_call("Candidate: x", client=client)

    assert result == "HOLD: supply failing test output"
    assert len(calls) == 1
    assert digest_calls == ["7" * 64]
    assert "Critic" in calls[0][0]
    assert calls[0][1] == "Candidate: x"


def test_lfm3_critic_fails_closed_without_expected_digest(monkeypatch):
    monkeypatch.delenv("RSI_LFM3_MODEL_DIGEST", raising=False)
    client, calls, digest_calls = _fake_critic_client()
    with pytest.raises(runtime.LocalCriticError, match="expected_digest_required"):
        runtime.lfm3_model_call("candidate", client=client)
    assert calls == []
    assert digest_calls == []


def test_lfm3_critic_fails_closed_on_digest_mismatch(monkeypatch):
    monkeypatch.setenv("RSI_LFM3_MODEL_DIGEST", "7" * 64)
    client, calls, digest_calls = _fake_critic_client(digest_ok=False)
    with pytest.raises(runtime.LocalCriticError, match="identity_unverified"):
        runtime.lfm3_model_call("candidate", client=client)
    assert calls == []
    assert digest_calls == ["7" * 64]


@pytest.mark.parametrize("model", [
    "lfm3:arbitrary-model",
    "lfm3:1.7b-qad-q4_0:latest",
    "lfm3:1.7b-qad-q4_0-malicious",
])
def test_lfm3_critic_rejects_unapproved_local_model_tags(model):
    with pytest.raises(runtime.LocalCriticError, match="model_not_allowed"):
        runtime.lfm3_model_call("candidate", model=model)


def test_lfm3_critic_rejects_non_local_model_names_and_empty_output(monkeypatch):
    monkeypatch.setenv("RSI_LFM3_MODEL_DIGEST", "7" * 64)
    with pytest.raises(runtime.LocalCriticError):
        runtime.lfm3_model_call("x", model="https://remote.example/model")
    client, _, _ = _fake_critic_client("")
    with pytest.raises(runtime.LocalCriticError):
        runtime.lfm3_model_call("x", client=client)


def test_lfm3_critic_rejects_injected_clients_that_can_bypass_loopback():
    with pytest.raises(runtime.LocalCriticError, match="injected_client_rejected"):
        runtime.lfm3_model_call("x", client=SimpleNamespace(chat=lambda **_k: "notes"))

    remote, _, _ = _fake_critic_client()
    remote.config = SimpleNamespace(
        base_url="http://remote.example:11434", model="lfm3:1.7b-qad-q4_0"
    )
    with pytest.raises(runtime.LocalCriticError, match="injected_client_remote_endpoint"):
        runtime.lfm3_model_call("x", client=remote)

    redirectable, _, _ = _fake_critic_client()
    redirectable._opener = build_opener(ProxyHandler({}))
    with pytest.raises(runtime.LocalCriticError, match="redirects_allowed"):
        runtime.lfm3_model_call("x", client=redirectable)

    mismatched, _, _ = _fake_critic_client()
    with pytest.raises(runtime.LocalCriticError, match="model_client_mismatch"):
        runtime.lfm3_model_call("x", client=mismatched, model="lfm3:other")


def test_builder_rejects_unverified_injected_critic_client():
    with pytest.raises(runtime.LocalCriticError, match="injected_client_rejected"):
        runtime.build_creator_critic_loop(
            critic_client=SimpleNamespace(chat=lambda **_k: "notes"), max_iterations=1
        )


def test_default_loop_binds_distinct_on_device_creator_and_lfm3_critic(monkeypatch):
    creator_calls: list[str] = []
    critic_calls: list[str] = []

    def fake_fm(prompt):
        creator_calls.append(prompt)
        return "bounded FM proposal"

    def fake_lfm3(prompt):
        critic_calls.append(prompt)
        return "LFM3 review notes"

    monkeypatch.setattr(runtime, "fm_model_call", fake_fm)
    monkeypatch.setattr(runtime, "lfm3_model_call", fake_lfm3)

    loop = runtime.build_creator_critic_loop(max_iterations=1)
    assert loop.creator._model is not loop.critic._model
    results = loop.run(
        "improve reliability",
        lambda _candidate: {
            "accuracy": 1.0, "stability": 1.0, "efficiency": 1.0, "safety": 1.0,
        },
    )

    assert len(results) == 1 and results[0].evaluation.passed is True
    assert len(creator_calls) == 1 and "CREATOR" in creator_calls[0]
    assert len(critic_calls) == 1 and "CRITIC" in critic_calls[0]


def test_explicit_local_builder_uses_the_same_defaults(monkeypatch):
    monkeypatch.setattr(runtime, "fm_model_call", lambda prompt: "FM proposal")
    monkeypatch.setattr(runtime, "lfm3_model_call", lambda prompt: "LFM3 notes")

    loop = runtime.build_local_creator_critic_loop(max_iterations=1)
    results = loop.run("objective", lambda _c: {
        "accuracy": 1.0, "stability": 1.0, "efficiency": 1.0, "safety": 1.0,
    })

    assert results[0].evaluation.passed is True
    assert results[0].candidate.proposal == "FM proposal"
    assert "LFM3 notes" in results[0].evaluation.feedback


def test_external_provider_is_never_constructed(monkeypatch):
    source = inspect.getsource(runtime.groq_model_call)
    assert "Groq(" not in source
    assert "GROQ_API_KEY" not in source
    assert not hasattr(runtime, "Groq")

    monkeypatch.setenv("GROQ_API_KEY", "test-only-secret")
    with pytest.raises(RuntimeError, match="external model providers are disabled"):
        runtime.groq_model_call("hello")

    class GroqLike:
        pass

    GroqLike.__module__ = "groq"
    with pytest.raises(RuntimeError, match="injected Groq clients are rejected"):
        runtime.groq_model_call("hello", client=GroqLike())


def test_groq_shim_keeps_injected_client_compatibility():
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(choices=[
                SimpleNamespace(message=SimpleNamespace(content="model output"))
            ])

    client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    assert runtime.groq_model_call("hello", client=client) == "model output"
    assert calls[0]["messages"] == [{"role": "user", "content": "hello"}]
    assert calls[0]["temperature"] == 0.2
