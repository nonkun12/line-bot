"""Read-only preflight for the durable, signed Orca execution queue."""
from __future__ import annotations

import json
import os
from typing import Any

from scripts.orca_github_queue_store import GitHubQueueStateStore, QueueStoreError


def inspect_queue_state(state: dict[str, Any]) -> dict[str, Any]:
    """Classify durable queue availability without claiming or mutating work."""
    if not isinstance(state, dict) or not isinstance(state.get("tasks"), list):
        raise QueueStoreError("queue_state_document_invalid")
    queued = [
        task for task in state["tasks"]
        if isinstance(task, dict) and task.get("status") == "queued"
    ]
    return {
        "status": "READY" if queued else "NO_TASK",
        "reason": "" if queued else "signed_orca_queue_empty",
        "queued_task_count": len(queued),
        "queue_revision": state.get("revision"),
        "execution_authorized": False,
        "claim_performed": False,
        "queue_modified": False,
    }


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not token or repository.count("/") != 1:
        print(json.dumps({
            "status": "BLOCKED",
            "reason": "github_runtime_identity_missing",
            "execution_authorized": False,
            "claim_performed": False,
            "queue_modified": False,
        }, sort_keys=True))
        return 2
    try:
        store = GitHubQueueStateStore(
            token=token,
            repository=repository,
            branch=os.environ.get("ORCA_STATE_BRANCH", "orca-state"),
            path=os.environ.get("ORCA_STATE_PATH", "state/queue.json"),
        )
        _, state = store.load()
        result = inspect_queue_state(state)
    except Exception:
        result = {
            "status": "BLOCKED",
            "reason": "signed_orca_queue_unavailable_or_invalid",
            "execution_authorized": False,
            "claim_performed": False,
            "queue_modified": False,
        }
        print(json.dumps(result, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
