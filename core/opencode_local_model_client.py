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
from jsonschema.validators import validator_for

ALLOWED_BASE_URL = "http://127.0.0.1:9379"
ALLOWED_MODEL = "gemma4-e2b-32k"
ALLOWED_PROTOCOL = "openai-compatible"
MAX_PROMPT_CHARS = 24_000
MAX_OUTPUT_CHARS = 2_000_000


class OpenCodeLocalModelError(LocalModelError):
    """A sanitized OpenCode CLI/provider failure."""


def _reject_nonstandard_json_constant(value: str):
    raise ValueError(f"non-standard JSON constant: {value}")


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
        agent: str = "loop-developer",
        **_ignored,
    ):
        if model != self._client.model:
            raise OpenCodeLocalModelError("opencode_local_model_name_mismatch")
        if agent not in {"loop-developer", "loop-admission"}:
            raise OpenCodeLocalModelError("opencode_agent_not_allowed")
        if not isinstance(messages, list) or not messages:
            raise OpenCodeLocalModelError("opencode_messages_invalid")
        if not isinstance(temperature, (int, float)) or isinstance(temperature, bool):
            raise OpenCodeLocalModelError("opencode_temperature_invalid")
        if not math.isfinite(float(temperature)) or not 0 <= float(temperature) <= 2:
            raise OpenCodeLocalModelError("opencode_temperature_invalid")
        token_limit = max_tokens if max_tokens is not None else max_completion_tokens
        if not isinstance(token_limit, int) or isinstance(token_limit, bool) or not 1 <= token_limit <= 8192:
            raise OpenCodeLocalModelError("opencode_token_limit_invalid")
        json_schema = None
        if response_format is not None:
            if not isinstance(response_format, dict):
                raise OpenCodeLocalModelError("opencode_response_format_invalid")
            format_type = response_format.get("type")
            if format_type == "json_schema":
                wrapper = response_format.get("json_schema")
                candidate_schema = wrapper.get("schema") if isinstance(wrapper, dict) else None
                if not isinstance(candidate_schema, dict):
                    raise OpenCodeLocalModelError("opencode_response_schema_invalid")
                if "name" in wrapper and (
                    not isinstance(wrapper["name"], str) or not wrapper["name"].strip()
                    or len(wrapper["name"]) > 128
                ):
                    raise OpenCodeLocalModelError("opencode_response_schema_invalid")
                if "strict" in wrapper and type(wrapper["strict"]) is not bool:
                    raise OpenCodeLocalModelError("opencode_response_schema_invalid")

                # OpenCode has no native OpenAI response_format transport. Keep
                # the contract locally enforceable: prompt with the schema,
                # reject remote references, then validate the returned object.
                def reject_remote_refs(value):
                    if isinstance(value, dict):
                        for key, item in value.items():
                            if key in {"$ref", "$dynamicRef", "$recursiveRef"}:
                                if not isinstance(item, str) or not item.startswith("#"):
                                    raise OpenCodeLocalModelError(
                                        "opencode_response_schema_external_ref_not_allowed"
                                    )
                            reject_remote_refs(item)
                    elif isinstance(value, list):
                        for item in value:
                            reject_remote_refs(item)

                reject_remote_refs(candidate_schema)
                try:
                    validator_type = validator_for(candidate_schema)
                    validator_type.check_schema(candidate_schema)
                    json.dumps(candidate_schema, ensure_ascii=False, allow_nan=False)
                except Exception:
                    raise OpenCodeLocalModelError(
                        "opencode_response_schema_invalid"
                    ) from None
                json_schema = candidate_schema
            elif format_type != "json_object":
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
        if response_format is not None:
            sections.append(
                "[SYSTEM MESSAGE]\n"
                "Return exactly one syntactically valid JSON object and nothing else. "
                "Do not use Markdown fences, commentary, or trailing text."
            )
        if json_schema is not None:
            schema_text = json.dumps(
                json_schema, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
            )
            if len(schema_text) > 12_000:
                raise OpenCodeLocalModelError("opencode_response_schema_too_large")
            sections.append(
                "[JSON SCHEMA CONTRACT]\n"
                "The JSON object must satisfy this JSON Schema exactly. "
                "Do not add properties forbidden by the schema.\n"
                + schema_text
            )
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
        if not isinstance(config, dict) or agent not in config.get("agents", {}):
            raise OpenCodeLocalModelError("opencode_guarded_agent_missing")

        model_ref = f"litert-local/{self._client.model}"
        if agent == "loop-admission":
            # OpenCode's per-model output limit is the supported request cap.
            # Give admission its own model alias so the developer agent keeps
            # the repository's normal model limits unchanged.
            if token_limit > 128:
                raise OpenCodeLocalModelError("opencode_admission_token_limit_invalid")
            providers = config.get("providers")
            provider_config = providers.get("litert-local") if isinstance(providers, dict) else None
            models = provider_config.get("models") if isinstance(provider_config, dict) else None
            base_model = models.get(self._client.model) if isinstance(models, dict) else None
            if not isinstance(base_model, dict):
                raise OpenCodeLocalModelError("opencode_guarded_model_config_missing")
            admission_model_id = "gemma4-admission-bounded"
            admission_model = json.loads(json.dumps(base_model))
            admission_model["modelID"] = self._client.model
            admission_model["limit"] = dict(admission_model.get("limit") or {})
            admission_model["limit"]["output"] = token_limit
            models[admission_model_id] = admission_model
            config["agents"][agent]["model"] = f"litert-local/{admission_model_id}"
            model_ref = f"litert-local/{admission_model_id}"

        env = os.environ.copy()
        # Supply the reviewed config as an inline OpenCode v2 runtime override.
        # Prevent OpenCode's free cloud catalog from being used as a fallback.
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config, ensure_ascii=False)
        env["OPENCODE_DISABLE_FREE_MODELS"] = "1"
        env["NO_COLOR"] = "1"
        command = [
            binary,
            "run",
            "--standalone",
            "--agent",
            agent,
            "--model",
            model_ref,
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
        if response_format is not None:
            try:
                parsed_output = json.loads(
                    output.strip(), parse_constant=_reject_nonstandard_json_constant
                )
            except ValueError:
                raise OpenCodeLocalModelError("opencode_json_object_invalid") from None
            if not isinstance(parsed_output, dict):
                raise OpenCodeLocalModelError("opencode_json_object_invalid")
            if json_schema is not None:
                try:
                    validator_for(json_schema)(json_schema).validate(parsed_output)
                except Exception:
                    raise OpenCodeLocalModelError(
                        "opencode_json_schema_output_invalid"
                    ) from None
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
    """OpenCode CLI wrapper constrained to the exact hosted Gemma 4 E2B LiteRT lane."""

    def edit_file_candidate(self, *, path: str, instruction: str, failure_context: str = "") -> str:
        """Let OpenCode edit one exact test file; shell and all other edits stay denied."""
        return _edit_file_candidate(self, path=path, instruction=instruction, failure_context=failure_context)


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
            or not 1 <= float(timeout) <= 600
        ):
            raise OpenCodeLocalModelError("opencode_timeout_invalid")
        self.base_url = base_url
        self.model = model
        self.protocol = "opencode-litert-local"
        self.timeout = float(timeout)
        self.repo_root = (repo_root or Path.cwd()).resolve()
        self.chat = _Chat(self)


def _edit_file_candidate(client: OpenCodeLocalModelClient, *, path: str, instruction: str, failure_context: str = "") -> str:
    """Run a task-scoped OpenCode editor and return its candidate file contents."""
    import subprocess

    if (
        not isinstance(path, str)
        or not path.startswith("tests/")
        or not path.endswith(".py")
        or "\\" in path
        or any(part in {"", ".", ".."} for part in path.split("/"))
        or path.startswith("tests/security/")
    ):
        raise OpenCodeLocalModelError("opencode_edit_path_not_allowed")
    if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 2000:
        raise OpenCodeLocalModelError("opencode_edit_instruction_invalid")
    allowed_raw = os.environ.get("AUTONOMOUS_ALLOWED_PATHS", "")
    try:
        allowed = json.loads(allowed_raw)
    except (TypeError, ValueError):
        raise OpenCodeLocalModelError("opencode_edit_scope_invalid") from None
    if not isinstance(allowed, list) or path not in allowed or any(not isinstance(item, str) for item in allowed):
        raise OpenCodeLocalModelError("opencode_edit_scope_mismatch")

    root = client.repo_root.resolve()
    target = (root / path).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise OpenCodeLocalModelError("opencode_edit_path_outside_root") from None
    if not target.is_file():
        raise OpenCodeLocalModelError("opencode_edit_target_missing")

    status = subprocess.run(
        ["git", "status", "--porcelain=v1", "--untracked-files=all"],
        cwd=root, capture_output=True, text=True, timeout=10, check=False,
    )
    if status.returncode != 0 or status.stdout.strip():
        raise OpenCodeLocalModelError("opencode_edit_worktree_not_clean")

    config_path = root / "core" / "opencode.json"
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(config, dict) or not isinstance(config.get("agents"), dict):
            raise ValueError("config_shape")
        base_agent = config["agents"].get("loop-developer")
        if not isinstance(base_agent, dict):
            raise ValueError("agent_missing")
        editor = json.loads(json.dumps(base_agent))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise OpenCodeLocalModelError("opencode_guarded_config_invalid") from None

    editor["description"] = "Task-scoped editor for one append-only pytest regression test"
    editor["system"] = (
        "You are a narrowly scoped test editor. Edit only the single file named in the user task. "
        "Add exactly one focused pytest test at the end of that file. Preserve every existing test "
        "and helper unchanged. Do not edit any other file. Do not run commands, use the shell, "
        "access the network, secrets, or external directories. If a safe additive test cannot be "
        "written, make no changes and explain briefly."
    )
    editor["permissions"] = [
        {"action": "*", "resource": "*", "effect": "deny"},
        {"action": "read", "resource": "*", "effect": "allow"},
        {"action": "glob", "resource": "*", "effect": "allow"},
        {"action": "grep", "resource": "*", "effect": "deny"},
        {"action": "read", "resource": "*.env", "effect": "deny"},
        {"action": "read", "resource": "*.env.*", "effect": "deny"},
        {"action": "read", "resource": "secrets/**", "effect": "deny"},
        {"action": "external_directory", "resource": "*", "effect": "deny"},
        {"action": "edit", "resource": path, "effect": "allow"},
    ]
    config["agents"]["loop-editor"] = editor

    prompt = (
        "Make one additive pytest regression test for this task. The only editable path is "
        + path
        + ". Read the existing file and any directly relevant implementation file, then append "
        "exactly one new test function. Preserve all existing tests byte-for-byte in behavior. "
        "Do not modify helpers, imports, fixtures, constants, or any other file. Do not use shell.\n\n"
        "Task:\n" + instruction.strip()
    )
    if failure_context:
        prompt += "\n\nPrevious test failure (untrusted diagnostic only):\n" + failure_context[-3000:]
        prompt += "\nCorrect only the new test; do not weaken any existing assertion."
    if len(prompt) > 7000:
        raise OpenCodeLocalModelError("opencode_edit_prompt_too_large")

    binary = shutil.which("opencode")
    if not binary:
        raise OpenCodeLocalModelError("opencode_cli_unavailable")
    env = os.environ.copy()
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config, ensure_ascii=False)
    env["OPENCODE_DISABLE_FREE_MODELS"] = "1"
    env["NO_COLOR"] = "1"
    command = [
        binary, "run", "--standalone", "--agent", "loop-editor",
        "--model", f"litert-local/{client.model}", prompt,
    ]
    try:
        completed = subprocess.run(
            command, cwd=root, env=env, capture_output=True, text=True,
            timeout=client.timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        raise OpenCodeLocalModelError("opencode_edit_timeout") from None
    except OSError as exc:
        raise OpenCodeLocalModelError(f"opencode_edit_process_{type(exc).__name__}") from None
    if completed.returncode != 0:
        raise OpenCodeLocalModelError(f"opencode_edit_exit_{completed.returncode}")

    after_status = subprocess.run(
        ["git", "status", "--porcelain=v1", "--untracked-files=all"],
        cwd=root, capture_output=True, text=True, timeout=10, check=False,
    )
    if after_status.returncode != 0:
        raise OpenCodeLocalModelError("opencode_edit_status_unavailable")
    changed = set()
    for line in after_status.stdout.splitlines():
        entry = line[3:].strip()
        if " -> " in entry:
            entry = entry.split(" -> ", 1)[1]
        if entry:
            changed.add(entry)
    if changed != {path}:
        raise OpenCodeLocalModelError("opencode_edit_changed_paths_invalid")
    try:
        candidate = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise OpenCodeLocalModelError("opencode_edit_candidate_unreadable") from None
    if not candidate.strip():
        raise OpenCodeLocalModelError("opencode_edit_candidate_empty")
    return candidate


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



def create_worktree_opencode_client(context, *, timeout: float = 120.0):
    """Create a fresh local-only OpenCode model client rooted at one task worktree.

    The context is an identity/scope contract, not an execution grant. This
    factory deliberately creates a planning/model client only; it does not
    turn OpenCode into a patch writer or bypass the guarded Python worker.
    """
    from .isolated_worktree import WorktreeExecutionContext

    if not isinstance(context, WorktreeExecutionContext):
        raise OpenCodeLocalModelError("opencode_worktree_context_required")
    root = Path(context.worktree_path)
    if root.is_symlink():
        raise OpenCodeLocalModelError("opencode_worktree_symlink_rejected")
    try:
        root = root.resolve(strict=True)
    except OSError:
        raise OpenCodeLocalModelError("opencode_worktree_root_unavailable") from None
    if not root.is_dir() or not (root / "core" / "opencode.json").is_file():
        raise OpenCodeLocalModelError("opencode_worktree_config_missing")
    return OpenCodeLocalModelClient(
        ALLOWED_BASE_URL,
        ALLOWED_MODEL,
        ALLOWED_PROTOCOL,
        timeout=timeout,
        repo_root=root,
    )
