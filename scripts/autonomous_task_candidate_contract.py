"""Shared instruction contract for review-only autonomous task candidates."""

def build_review_instruction(test_path: str, source_function: str, evidence: str) -> str:
    """Return the exact, bounded test-only instruction emitted and validated."""
    return (
        f"人手レビュー後に限り、{test_path} に {source_function} ({evidence}) の"
        "境界条件を検証する新しい回帰テストを1件追加してください。"
        "まず既存テストと間接カバレッジを確認し、重複する場合は変更せず理由を報告してください。"
        "既存テスト関数・assert・fixture・parametrize・classは変更、削除、改名、並べ替え禁止。"
        "ファイル末尾に新しいpytest test関数を1つだけ追記し、既存定義を一切変更しないでください。"
        "安全な追記ができなければ変更せず理由を報告してください。"
        "変更は指定テストファイル1つだけ。実装コード・workflow・catalog・stateは変更禁止。"
        "外部通信・シークレット参照・OS操作・マージ・デプロイは禁止。"
    )

import re
from typing import Any

TASK_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{2,99}$")
TEST_PATH = re.compile(r"^(tests|uhip/tests)/test_[A-Za-z0-9_]+\.py$")


def validate_task_fields(task: object, *, instruction_limit: int, max_paths: int) -> dict[str, Any]:
    """Normalize shared task identity/instruction/path fields without granting approval."""
    if not isinstance(task, dict):
        raise ValueError("task must be an object")
    task_id = task.get("id")
    instruction = task.get("instruction")
    paths = task.get("allowed_paths")
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        raise ValueError("invalid task ID")
    if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > instruction_limit:
        raise ValueError("invalid task instruction")
    if not isinstance(paths, list) or not paths or len(paths) > max_paths:
        raise ValueError("invalid allowed_paths")
    if any(not isinstance(path, str) or not TEST_PATH.fullmatch(path) for path in paths):
        raise ValueError("forbidden allowed path")
    return {"id": task_id, "instruction": instruction.strip(), "allowed_paths": list(paths)}
