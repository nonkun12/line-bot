from __future__ import annotations

import pytest

from scripts.ci_failure_repair_instruction import build_repair_instruction


def test_build_instruction_includes_failed_test_and_bounded_log():
    log = (
        "FAILED tests/test_example.py::test_boundary - AssertionError\n"
        + ("trace detail\n" * 500)
    )
    instruction = build_repair_instruction(log)
    assert "tests/test_example.py::test_boundary" in instruction
    assert "Failure log excerpt:" in instruction
    assert len(instruction) <= 1900


def test_build_instruction_rejects_logs_without_failure_identity():
    with pytest.raises(ValueError, match="pytest_failure_identity_not_found"):
        build_repair_instruction("pytest completed: 200 passed")
