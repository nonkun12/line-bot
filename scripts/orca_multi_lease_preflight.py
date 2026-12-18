"""Read-only preflight for the signed three-worker Orca queue."""
from __future__ import annotations

import json
import os
from pathlib import Path

from scripts.orca_approval_verifier import build_ed25519_verifier
from scripts.orca_github_multi_lease_store import GitHubMultiLeaseStateStore
from scripts.orca_multi_lease_queue import claim_batch
from scripts.orca_state_branch_guard import require_protected_branch
from scripts.orca_worker_bridge import resolve_claimed_instruction


def run_preflight(env: dict[str, str] | None = None) -> dict:
    values = os.environ if env is None else env
    token = values.get("GITHUB_TOKEN", "").strip()
    repository = values.get("GITHUB_REPOSITORY", "").strip()
    run_id = values.get("GITHUB_RUN_ID", "").strip()
    actor = values.get("GITHUB_ACTOR", "").strip()
    base_sha = values.get("GITHUB_SHA", "").strip()
    if not token or not repository or not run_id or not actor:
        raise RuntimeError("github_runtime_identity_missing")
    if len(base_sha) != 40 or any(c not in "0123456789abcdef" for c in base_sha):
        raise RuntimeError("github_base_sha_invalid")
    try:
        public_keys = json.loads(values.get("ORCA_APPROVAL_PUBLIC_KEYS_JSON", ""))
    except (TypeError, ValueError):
        raise RuntimeError("approval_public_keys_invalid") from None
    if not isinstance(public_keys, dict) or not public_keys:
        raise RuntimeError("approval_public_keys_missing")

    branch = values.get("ORCA_STATE_BRANCH", "orca-state")
    require_protected_branch(repository=repository, branch=branch, token=token)
    store = GitHubMultiLeaseStateStore(
        token=token, repository=repository, branch=branch,
        path=values.get("ORCA_MULTI_LEASE_STATE_PATH", "state/multi-lease-queue.json"),
    )
    ref_sha, state = store.load()
    if state.get("global_hold") is not False or state.get("emergency_stop") is not False:
        raise RuntimeError("multi_lease_safety_hold_active")

    catalog_path = Path(values.get(
        "AUTONOMOUS_LOOP_TASK_CATALOG", ".github/autonomous-loop-task-catalog.json"
    ))
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise RuntimeError("runtime_catalog_unavailable") from None
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise RuntimeError("runtime_catalog_invalid")

    workers = [
        {"owner": f"github-actions:{actor}:preflight-{i}",
         "run_id": f"{run_id}:preflight:{i}"}
        for i in range(1, 4)
    ]

    def validate_task(task: dict) -> bool:
        resolve_claimed_instruction(task, catalog, expected_base_sha=base_sha)
        return True

    # claim_batch validates a copy. Discard its candidate state: no lease is committed.
    candidate, leases = claim_batch(
        state, expected_revision=state["revision"], workers=workers,
        approval_verifier=build_ed25519_verifier(public_keys),
        task_validator=validate_task, max_claims=3, lease_seconds=900,
    )
    if len(leases) != 3 or candidate["revision"] != state["revision"] + 1:
        raise RuntimeError("three_signed_tasks_not_preflighted")
    return {
        "status": "PREFLIGHT_READY", "queued_and_verified": len(leases),
        "queue_revision": state["revision"], "queue_ref_sha": ref_sha,
        "base_sha": base_sha, "workers_started": False, "leases_committed": False,
    }


def main() -> int:
    try:
        result = run_preflight()
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as exc:
        reason = str(exc)[:120] if isinstance(exc, (RuntimeError, ValueError)) else "preflight_failed"
        print(json.dumps({"status": "BLOCKED", "reason_code": reason[:120],
                          "workers_started": False, "leases_committed": False}, sort_keys=True))
        return 80


if __name__ == "__main__":
    raise SystemExit(main())
