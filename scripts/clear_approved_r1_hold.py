"""Apply the one pre-authorized r1 HOLD-only clear after verifying its GitHub receipt."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from scripts.recovery_ai import RecoveryStore


REPOSITORY = "nonkun12/line-bot"
COMMENT_ID = 8233742553
TASK_ID = "agent-events-empty-payload-immutable-20261230-r1"


def verified_approval() -> dict:
    result = subprocess.run(
        ["gh", "api", f"repos/{REPOSITORY}/issues/comments/{COMMENT_ID}"],
        check=True, capture_output=True, text=True,
    )
    comment = json.loads(result.stdout)
    user = comment.get("user") or {}
    approval = {
        "repository": REPOSITORY,
        "issue_number": 2615,
        "comment_id": comment.get("id"),
        "author_login": user.get("login"),
        "author_association": comment.get("author_association"),
        "body": comment.get("body", ""),
        "created_at": comment.get("created_at"),
    }
    # The RecoveryStore performs the exact task, body, identity, association,
    # timestamp, and immutable comment-ID checks before changing any state.
    return approval


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--durable-state", required=True)
    args = parser.parse_args()
    state_path = Path(args.durable_state)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    recovery = state.get("recovery_ai")
    if not isinstance(recovery, dict):
        raise SystemExit("durable Recovery AI state is missing")
    original_tasks = recovery.get("tasks")
    if not isinstance(original_tasks, dict):
        raise SystemExit("durable Recovery AI task map is missing")
    before_other_tasks = {
        task_id: value for task_id, value in original_tasks.items() if task_id != TASK_ID
    }
    with tempfile.TemporaryDirectory(prefix="r1-hold-clear-") as temp_dir:
        recovery_path = Path(temp_dir) / "recovery.json"
        recovery_path.write_text(json.dumps(recovery, sort_keys=True), encoding="utf-8")
        store = RecoveryStore(recovery_path)
        store.clear_approved_r1_hold_only(TASK_ID, approval_record=verified_approval())
        updated_recovery = json.loads(recovery_path.read_text(encoding="utf-8"))
        updated_tasks = updated_recovery.get("tasks")
        if not isinstance(updated_tasks, dict):
            raise SystemExit("updated Recovery AI task map is missing")
        after_other_tasks = {
            task_id: value for task_id, value in updated_tasks.items() if task_id != TASK_ID
        }
        if before_other_tasks != after_other_tasks:
            raise SystemExit("non-r1 task state changed during r1-only HOLD clear")
        state["recovery_ai"] = updated_recovery
    fd, temp_name = tempfile.mkstemp(prefix=".autonomous-loop-state.", dir=state_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            handle.write("\\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, state_path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    print("R1_HOLD_CLEAR_ONLY=SUCCESS task_id=" + TASK_ID)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
