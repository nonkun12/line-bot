"""Guard the runner-local attestation value consumed by the three-worker runtime.

The budget attestation script and the explicit gate step both require the exact
value ``true``.  The verify step writes the value through ``$GITHUB_ENV``, so the
line it appends must be terminated with a real newline -- not a literal ``\\n``
(two characters), which would survive ``.strip()`` and fail both consumers.
"""
from __future__ import annotations

import re
from pathlib import Path

WORKFLOW = Path(".github/workflows/orca-three-worker-goal-runtime.yml")
VERIFY_MARKER = "- name: Install LiteRT-LM and verify loopback-only Gemma 4 E2B inference"
ATTESTATION_MARKER = "- name: Build and verify run-bound free-only budget attestation"


def _verify_step() -> str:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    start = workflow.index(VERIFY_MARKER)
    end = workflow.index(ATTESTATION_MARKER)
    assert start < end
    return workflow[start:end]


def _github_env_writes(step: str) -> str:
    """Evaluate the step's GITHUB_ENV writes exactly as Python would emit them."""
    writes = re.findall(r'env\.write\((.+)\)', step)
    assert writes, "verification step must append an attestation to $GITHUB_ENV"
    emitted = []
    for expression in writes:
        # The expression is a Python string expression from a trusted workflow
        # file; only chr() is needed to build the terminating newline.
        emitted.append(eval(expression, {"__builtins__": {"chr": chr}}))  # noqa: S307
    return "".join(emitted)


def _github_env_value(step: str) -> str:
    """Parse the emitted content the way GitHub's env file parser sees it."""
    parsed = dict(
        line.split("=", 1)
        for line in _github_env_writes(step).splitlines()
        if "=" in line
    )
    return parsed.get("LOCAL_MODEL_INFERENCE_VERIFIED", "")


def test_github_env_write_is_terminated_by_a_real_newline():
    raw = _github_env_writes(_verify_step())
    assert raw.endswith(chr(10))
    assert "\\n" not in raw  # never the two characters backslash + "n"
    assert raw == "LOCAL_MODEL_INFERENCE_VERIFIED=true" + chr(10)


def test_verified_inference_is_exported_as_exact_true():
    assert _github_env_value(_verify_step()) == "true"


def test_verification_step_does_not_write_literal_backslash_n():
    step = _verify_step()
    assert r"LOCAL_MODEL_INFERENCE_VERIFIED=true\n" not in step
    assert 'env.write("LOCAL_MODEL_INFERENCE_VERIFIED=true" + chr(10))' in step


def test_attestation_script_and_gate_both_require_exact_true():
    """Keep the consumers strict; the fix belongs in the producer, not here."""
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert 'test "$LOCAL_MODEL_INFERENCE_VERIFIED" = true' in workflow
    assert "LOCAL_MODEL_PROVIDER: litert-lm" in workflow
    assert "RSI_LOCAL_TASK_MODEL_NAME: gemma4-e2b" in workflow
    assert "RSI_LOCAL_MODEL_BASE_URL: http://127.0.0.1:9379/v1" in workflow
    assert "litert-lm==0.21.0" in workflow
    assert "litert-lm serve --host 127.0.0.1 --port 9379" in workflow
    assert "ollama" not in workflow.lower()
    attestation = Path("scripts/orca_budget_attestation.py").read_text(encoding="utf-8")
    assert 'inference_verified.strip().lower() != "true"' in attestation
