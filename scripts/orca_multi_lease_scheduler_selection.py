"""Read-only selection of one exact, current-SHA signed three-worker batch."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
from typing import Any

from scripts.orca_approval_verifier import ApprovalVerificationError, verify_ed25519_approval
from scripts.orca_multi_lease_queue import MultiLeaseError, validate_state
from scripts.orca_multi_lease_recovery import PARENT_TASK_IDS

BASE_BATCH = frozenset(PARENT_TASK_IDS)
# The protected admission workflow signs this exact legacy trial batch.
# Keep it selectable as a complete atomic batch; otherwise admission succeeds
# but the 30-minute scheduler can never dispatch those approved tasks.
SIGNED_TRIAL_BATCH = frozenset({
    "task-refill-cli-test-20261225",
    "catalog-exhaustion-analyzer-main-fail-closed-20261225",
    "chain-job-ai-rejects-more-than-max-results-20261225",
})
_CHILD = re.compile(
    r"^(task-refill-read-json-test-20261102|"
    r"proposal-generator-unknown-goal-status-exclusion-regression-20261125|"
    r"queue-progress-rejects-whitespace-only-task-id-20261204)"
    r"-r([1-9][0-9]{0,19}a[1-9][0-9]{0,3})$"
)


def select_three_task_ids(
    state: object, *, base_sha: str, public_keys: dict[str, str],
    now: datetime | None = None
) -> list[str] | None:
    """Return exactly one eligible three-task batch; never alter queue state."""
    if not isinstance(base_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", base_sha):
        raise ValueError("base_sha_invalid")
    if not isinstance(public_keys, dict) or not public_keys:
        raise ValueError("approval_public_keys_missing")
    if not isinstance(state, dict):
        return None
    try:
        validate_state(state)
    except MultiLeaseError:
        return None
    if state.get("global_hold") is not False or state.get("emergency_stop") is not False:
        return None
    tasks = state.get("tasks")
    if not isinstance(tasks, list):
        return None
    observed_now = now or datetime.now(timezone.utc)
    eligible: dict[str, dict[str, Any]] = {}
    for row in tasks:
        if not isinstance(row, dict) or row.get("status") != "queued":
            continue
        approval = row.get("approval")
        if (
            row.get("base_sha") != base_sha
            or not isinstance(approval, dict)
            or approval.get("base_sha") != base_sha
            or approval.get("task_id") != row.get("task_id")
        ):
            continue
        try:
            verify_ed25519_approval(approval, row, public_keys, now=observed_now)
        except ApprovalVerificationError:
            continue
        task_id = row.get("task_id")
        if isinstance(task_id, str):
            eligible[task_id] = row

    batches: list[tuple[str, ...]] = []
    base_batch = tuple(sorted(BASE_BATCH))
    if all(task_id in eligible for task_id in base_batch):
        batches.append(base_batch)
    signed_trial_batch = tuple(sorted(SIGNED_TRIAL_BATCH))
    if all(task_id in eligible for task_id in signed_trial_batch):
        batches.append(signed_trial_batch)

    recovery_groups: dict[str, dict[str, str]] = {}
    for task_id in eligible:
        match = _CHILD.fullmatch(task_id)
        if match:
            parent, suffix = match.groups()
            recovery_groups.setdefault(suffix, {})[parent] = task_id
    for by_parent in recovery_groups.values():
        if set(by_parent) == BASE_BATCH:
            batches.append(tuple(sorted(by_parent.values())))

    if len(batches) != 1:
        return None
    return list(batches[0])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True)
    parser.add_argument("--base-sha", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        state = json.loads(Path(args.state).read_text(encoding="utf-8"))
        public_keys = json.loads(os.environ.get("ORCA_APPROVAL_PUBLIC_KEYS_JSON", ""))
        task_ids = select_three_task_ids(state, base_sha=args.base_sha, public_keys=public_keys)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        task_ids = None
        reason = str(exc) if isinstance(exc, ValueError) else "state_unreadable"
    else:
        reason = "exact_current_sha_ed25519_verified_batch_ready" if task_ids else "no_unique_current_sha_ed25519_verified_three_task_batch"
    with Path(args.output).open("a", encoding="utf-8") as output:
        output.write("ready=" + ("true" if task_ids else "false") + "\n")
        if task_ids:
            output.write("task_ids_json=" + json.dumps(task_ids, separators=(",", ":")) + "\n")
        output.write("reason=" + reason + "\n")
    print("ORCA_THREE_WORKER_READINESS=" + ("READY" if task_ids else "BLOCKED") + " reason=" + reason)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
