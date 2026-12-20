"""Run the non-authorizing iPhone risk assessment against a local diff file.

Example:
  RSI_IPHONE_API_KEY=... PYTHONPATH=. python scripts/iphone_assess_diff.py \
    --task-id PR-2326 --base-sha <40-char-base-sha> --diff-file /tmp/change.diff
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core.iphone_model_client import create_iphone_model_client_from_env
from core.iphone_risk_assessment_client import assess_change_with_iphone


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--base-sha", required=True)
    parser.add_argument("--diff-file", required=True)
    parser.add_argument("--acceptance-criteria", default="")
    args = parser.parse_args()

    try:
        diff = Path(args.diff_file).read_text(encoding="utf-8")
        if not diff or len(diff) > 30000:
            raise ValueError("diff_file_size_invalid")
        client = create_iphone_model_client_from_env()
        result = assess_change_with_iphone(
            client=client,
            task_id=args.task_id,
            base_sha=args.base_sha,
            diff=diff,
            acceptance_criteria=args.acceptance_criteria,
        )
    except Exception as exc:
        # Fail closed and emit only a stable error class/code, never endpoint or secrets.
        print(json.dumps({
            "status": "HOLD",
            "error": type(exc).__name__,
            "authorizes_execution": False,
            "authorizes_patch": False,
            "authorizes_merge": False,
            "authorizes_deploy": False,
        }, ensure_ascii=False))
        return 2

    print(json.dumps({"status": "ASSESSED", **result}, ensure_ascii=False, sort_keys=True))
    return 0 if result["control_tower_recommendation"] == "HUMAN_REVIEW_REQUIRED" else 3


if __name__ == "__main__":
    raise SystemExit(main())
