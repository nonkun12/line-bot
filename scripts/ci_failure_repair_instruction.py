"""Build a bounded, deterministic repair instruction from a failed pytest log.

This module only extracts failure evidence. It does not modify files, run commands,
or grant authority; the guarded worker remains responsible for proposing and testing
a single-file change.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

MAX_INSTRUCTION_CHARS = 1900


def build_repair_instruction(log_text: str) -> str:
    """Return a bounded instruction, or fail closed when no pytest failure is clear."""
    text = str(log_text or "")
    failed = list(dict.fromkeys(re.findall(r"^FAILED (\S+)", text, re.MULTILINE)))
    errors = list(dict.fromkeys(re.findall(r"^ERROR (\S+)", text, re.MULTILINE)))
    if not failed and not errors:
        raise ValueError("pytest_failure_identity_not_found")

    identities = [item[:160] for item in (failed + errors)[:3]]
    header = (
        "GitHub Actions の pytest が失敗しました。失敗テストとログを根拠に根本原因を特定し、"
        "最小の安全な1ファイル修正を提案してください。推測で変更せず、対象実装とテストを確認し、"
        "保護対象・パス制限・テスト・ロールバック規則を回避しないでください。"
        "修正後は worker の全 pytest を通してください。安全な修正ができない場合は変更せず終了してください。\n"
        "Failed test identifiers:\n- "
        + "\n- ".join(identities)
        + "\nFailure log excerpt:\n"
    )
    excerpt_budget = max(0, MAX_INSTRUCTION_CHARS - len(header))
    excerpt = text[-excerpt_budget:] if excerpt_budget else ""
    instruction = header + excerpt
    return instruction[:MAX_INSTRUCTION_CHARS]


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: ci_failure_repair_instruction.py <pytest_output.log>", file=sys.stderr)
        return 2
    try:
        log_text = Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace")
        print(build_repair_instruction(log_text))
    except (OSError, ValueError) as exc:
        print(f"repair_instruction_blocked:{exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
