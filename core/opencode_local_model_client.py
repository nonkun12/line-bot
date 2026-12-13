"""Loopback-only OpenCode CLI adapter for the guarded development worker.

OpenCode is used as a planning/model interface only. Its configured agent is
read-only; the existing Python worker remains the only component that applies
validated changes and runs the guarded test/REA pipeline.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

from .local_model_client import LocalModelError

ALLOWED_BASE_URL = "http://127.0.0.1:11434"
ALLOWED_MODEL = "lfm3:1.7b-qad-q4_0"
ALLOWED_PROTOCOL = "ollama"
MAX_PROMPT_CHARS = 24_000
MAX_OUTPUT_CHARS = 2_000_000


class OpenCodeLocalModelError(LocalModelError):
    """A sanitized OpenCode CLI/provider failure."""


class _Completions:
    def __init__(self, client: "OpenCodeLocalModelClient") -> None:
        self._client = client

    def create(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.0,
        max_completion_tokens: int = 1024,
        max_tokens: int | None = None,
        response_format: dict | None = None,
        **_ignored,
    ):
        if model != self._client.model:
            raise OpenCodeLocalModelError("opencode_local_model_name_mismatch")
        if not isinstance(messages, list) or not messages:
            raise OpenCodeLocalModelError("opencode_messages_invalid")
        if not isinstance(temperature, (int, float)) or isinstance(temperature, bool):
            raise OpenCodeLocalModelError("opencode_temperature_invalid")
        if not math.isfinite(float(temperature)) or not 0 <= float(temperature) <= 2:
            raise OpenCodeLocalModelError("opencode_temperature_invalid")
        token_limit = max_tokens if max_tokens is not None else max_completion_tokens
        if not isinstance(token_limit, int) or isinstance(token_limit, bool) or not 1 <= token_limit <= 8192:
            raise OpenCodeLocalModelError("opencode_token_limit_invalid")
        if response_format is not None:
            raise OpenCodeLocalModelError("opencode_response_format_not_supported")

        sections: list[str] = []
        for item in messages:
            if not isinstance(item, dict):
                raise OpenCodeLocalModelError("opencode_message_invalid")
            role, content = item.get("role"), item.get("content")
            if role not in {"system", "user", "assistant"} or not isinstance(content, str):
                raise OpenCodeLocalModelError("opencode_message_invalid")
            if content:
                sections.append(f"[{role.upper()} MESSAGE]\n{content}")
        prompt = "\n\n".join(sections).strip()
        if not prompt or len(prompt) > MAX_PROMPT_CHARS or len(prompt.encode("utf-8")) > 96_000:
            raise OpenCodeLocalModelError("opencode_prompt_size_invalid")

        binary = shutil.which("opencode")
        if not binary:
            raise OpenCodeLocalModelError("opencode_cli_unavailable")
        config_path = self._client.repo_root / "core" / "opencode.json"
        if not config_path.is_file():
            raise OpenCodeLocalModelError("opencode_guarded_config_missing")
        try:
            config_content = config_path.read_text(encoding="utf-8")
            config = json.loads(config_content)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            raise OpenCodeLocalModelError("opencode_guarded_config_invalid") from None
        if not isinstance(config, dict) or "loop-developer" not in config.get("agents", {}):
            raise OpenCodeLocalModelError("opencode_guarded_agent_missing")

        env = os.environ.copy()
        # Supply the reviewed config as an inline OpenCode v2 runtime override.
        # Prevent OpenCode's free cloud catalog from being used as a fallback.
        env["OPENCODE_CONFIG_CONTENT"] = config_content
        env["OPENCODE_DISABLE_FREE_MODELS"] = "1"
        env["NO_COLOR"] = "1"
        command = [
            binary,
            "run",
            "--standalone",
            "--agent",
            "loop-developer",
            "--model",
            f"ollama/{self._client.model}",
            prompt,
        ]
        try:
            completed = subprocess.run(
                command,
                cwd=self._client.repo_root,
                env=env,
                capture_output=True,
                text=True,
                timeout=self._client.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise OpenCodeLocalModelError("opencode_request_timeout") from None
        except OSError as exc:
            raise OpenCodeLocalModelError(
                f"opencode_process_{type(exc).__name__}"
            ) from None

        output = completed.stdout or ""
        if completed.returncode != 0:
            raise OpenCodeLocalModelError(
                f"opencode_exit_{completed.returncode}"
            )
        if len(output) > MAX_OUTPUT_CHARS:
            raise OpenCodeLocalModelError("opencode_output_too_large")
        if not output.strip():
            raise OpenCodeLocalModelError("opencode_output_empty")
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=output.strip()),
                    finish_reason="stop",
                )
            ]
        )


class _Chat:
    def __init__(self, client: "OpenCodeLocalModelClient") -> None:
        self.completions = _Completions(client)


class OpenCodeLocalModelClient:
    """OpenCode CLI wrapper constrained to the exact runner-local LFM3 lane."""

    def __init__(
        self,
        base_url: str,
        model: str,
        protocol: str,
        timeout: float = 120.0,
        repo_root: Path | None = None,
    ) -> None:
        if (
            base_url != ALLOWED_BASE_URL
            or model != ALLOWED_MODEL
            or protocol != ALLOWED_PROTOCOL
        ):
            raise OpenCodeLocalModelError("opencode_local_configuration_not_allowed")
        if (
            not isinstance(timeout, (int, float))
            or isinstance(timeout, bool)
            or not math.isfinite(float(timeout))
            or not 1 <= float(timeout) <= 120
        ):
            raise OpenCodeLocalModelError("opencode_timeout_invalid")
        self.base_url = base_url
        self.model = model
        self.protocol = "opencode-ollama"
        self.timeout = float(timeout)
        self.repo_root = (repo_root or Path.cwd()).resolve()
        self.chat = _Chat(self)


def create_opencode_local_model_client_from_env():
    base_url = os.environ.get("RSI_LOCAL_MODEL_BASE_URL", "").strip()
    model = os.environ.get("RSI_LOCAL_TASK_MODEL_NAME", "").strip()
    protocol = os.environ.get("RSI_LOCAL_MODEL_PROTOCOL", "").strip().lower()
    try:
        timeout = float(os.environ.get("RSI_LOCAL_MODEL_TIMEOUT", "120"))
    except ValueError:
        raise OpenCodeLocalModelError("opencode_timeout_invalid") from None
    return OpenCodeLocalModelClient(
        base_url,
        model,
        protocol,
        timeout=timeout,
        repo_root=Path(os.environ.get("GITHUB_WORKSPACE", Path.cwd())),
    )
