"""Regression coverage for the bounded autonomous candidate contract."""

import pytest

from scripts.autonomous_task_candidate_contract import build_review_instruction, validate_task_fields


def test_review_instruction_requires_exactly_one_new_test_in_one_test_file():
    instruction = build_review_instruction(
        "tests/test_example.py", "target_function", "edge-case boundary"
    )

    assert "回帰テストを1件追加" in instruction
    assert "ファイル末尾に新しいpytest test関数を1つだけ追記" in instruction
    assert "変更は指定テストファイル1つだけ" in instruction
    assert "実装コード・workflow・catalog・stateは変更禁止" in instruction


def test_candidate_validator_rejects_path_count_over_the_task_granularity_limit():
    task = {
        "id": "granularity-task",
        "instruction": "Add one focused regression test.",
        "allowed_paths": ["tests/test_first.py", "tests/test_second.py"],
    }

    with pytest.raises(ValueError, match="invalid allowed_paths"):
        validate_task_fields(task, instruction_limit=5000, max_paths=1)


def test_candidate_validator_accepts_one_test_file_within_granularity_limit():
    task = {
        "id": "granularity-task",
        "instruction": "Add one focused regression test.",
        "allowed_paths": ["tests/test_first.py"],
    }

    normalized = validate_task_fields(task, instruction_limit=5000, max_paths=1)

    assert normalized["allowed_paths"] == ["tests/test_first.py"]
