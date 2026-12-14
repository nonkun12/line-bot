"""Launch one guarded autonomous development cycle from a local Mac.

The launcher intentionally reuses core.line_development_runtime so local
development gets the same worktree safety, tests, rollback, and audit logging
as the hosted autonomous worker.
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INSTRUCTION = (
    "Perform one bounded autonomous development cycle. "
    "Improve the existing Control Tower, AIGateway, AgentRegistry, "
    "Supervisor, or Router foundations only when a safe, test-backed "
    "improvement is identified. Preserve existing behavior and safety gates."
)
_TRUE_VALUES = {"1", "true", "yes", "on"}


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=ROOT, text=True, capture_output=True)


def _configure_mac_models(env: dict[str, str]) -> str | None:
    """Use explicit Groq only when selected; Ollama defaults to the approved Qwen/LFM pair."""
    provider = env.get("RSI_MODEL_PROVIDER", "groq").strip().lower()
    if provider == "groq":
        if env.get("RSI_GROQ_FREE_TIER_CONFIRMED", "").strip().lower() not in _TRUE_VALUES:
            return "GROQ_FREE_TIER_NOT_CONFIRMED"
        if not env.get("GROQ_API_KEY", "").strip():
            return "GROQ_API_KEY_MISSING"
        env.setdefault("RSI_GROQ_MODEL", "openai/gpt-oss-20b")
    elif provider == "ollama":
        # Explicit local-only alternative; never silently switch providers.
        task_model = env.setdefault("RSI_LOCAL_TASK_MODEL_NAME", "qwen2.5vl:7b")
        reviewer_default = (
            "lfm3:1.7b-qad-q4_0"
            if task_model == "qwen2.5vl:7b"
            else "qwen2.5vl:7b"
        )
    else:
        return "UNSUPPORTED_MAC_DEVELOPMENT_PROVIDER"

    env["RSI_MODEL_PROVIDER"] = provider
    env.setdefault("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    if provider == "ollama":
        env.setdefault("RSI_LOCAL_MODEL_NAME", reviewer_default)
    else:
        env.setdefault("RSI_LOCAL_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    env.setdefault("RSI_LOCAL_MODEL_PROTOCOL", "ollama")
    env.setdefault(
        "MAC_LOCAL_REVIEW_REPORT_PATH",
        f"/tmp/mac-local-independent-review-{env.get('GITHUB_RUN_ID', 'manual')}.txt",
    )
    return None


def main() -> int:
    status = run(["git", "status", "--porcelain=v1", "--untracked-files=all"])
    if status.returncode != 0:
        print(status.stderr[-3000:], flush=True)
        return 1
    if status.stdout.strip():
        print("LOCAL_AUTONOMOUS_DEV=BLOCKED: worktree is not clean", flush=True)
        print(status.stdout[-3000:], flush=True)
        return 1

    run_id = datetime.now(timezone.utc).strftime("local-%Y%m%dT%H%M%SZ")
    env = os.environ.copy()
    env["GITHUB_RUN_ID"] = run_id
    env["AUTONOMOUS_RUN_SOURCE"] = "mac-local"
    config_error = _configure_mac_models(env)
    if config_error:
        print(f"LOCAL_AUTONOMOUS_DEV=BLOCKED: {config_error}", flush=True)
        return 1

    env["DEV_INSTRUCTION"] = os.environ.get(
        "DEV_INSTRUCTION", DEFAULT_INSTRUCTION
    )[:8000]

    print(
        f"LOCAL_AUTONOMOUS_DEV=START provider={env['RSI_MODEL_PROVIDER']} "
        f"task_model={env.get('RSI_LOCAL_TASK_MODEL_NAME', env.get('RSI_GROQ_MODEL', ''))} "
        f"reviewer=ollama/{env['RSI_LOCAL_MODEL_NAME']} run_id={run_id}",
        flush=True,
    )
    result = subprocess.run(
        [sys.executable, "-m", "core.line_development_runtime"],
        cwd=ROOT,
        env=env,
        text=True,
    )
    print(
        f"LOCAL_AUTONOMOUS_DEV={'PASS' if result.returncode == 0 else 'FAIL'} "
        f"run_id={run_id}",
        flush=True,
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
