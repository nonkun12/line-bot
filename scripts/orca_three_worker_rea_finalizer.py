"""Dispatch exact task-scoped REA runs and persist their evidence in Recovery AI."""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.recovery_ai import RecoveryStore


class ThreeWorkerFinalizationError(RuntimeError):
    pass


def finalize_three_worker_candidates(
    *, candidates_path: str, recovery_state_path: str, output_path: str,
    repo_root: str = ".", token: str | None = None, run_id: str | None = None,
) -> dict[str, Any]:
    candidates_doc = json.loads(Path(candidates_path).read_text(encoding="utf-8"))
    candidates = candidates_doc.get("candidates")
    if candidates_doc.get("status") != "THREE_CANDIDATES_PUBLISHED_PENDING_REA" or not isinstance(candidates, list) or len(candidates) != 3:
        raise ThreeWorkerFinalizationError("published_candidate_set_invalid")
    if any(candidates_doc.get(flag) is not False for flag in ("execution_authorized", "patch_authorized", "merge_deploy_authorized")):
        raise ThreeWorkerFinalizationError("publication_authority_escalation")
    env = os.environ.copy()
    if token:
        env["GH_TOKEN"] = token
    if run_id:
        env["GITHUB_RUN_ID"] = run_id
    if not env.get("GH_TOKEN") or not env.get("GITHUB_RUN_ID"):
        raise ThreeWorkerFinalizationError("github_identity_missing")
    store = RecoveryStore(recovery_state_path)
    results = []
    for row in candidates:
        branch = row.get("candidate_branch")
        sha = row.get("candidate_sha")
        if not isinstance(branch, str) or not isinstance(sha, str):
            raise ThreeWorkerFinalizationError("candidate_identity_missing")
        dispatched_after = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        dispatch = subprocess.run(
            ["gh", "workflow", "run", "rea-independent-verification.yml", "--ref", "main",
             "-f", "expected_sha=" + sha, "-f", "candidate_branch=" + branch],
            cwd=repo_root, env=env, capture_output=True, text=True,
        )
        if dispatch.returncode:
            raise ThreeWorkerFinalizationError("rea_dispatch_failed:" + row["task_id"])
        receipt_path = Path(output_path).with_name("rea-" + row["task_id"] + ".json")
        wait = subprocess.run(
            ["python", "-m", "scripts.rea_verification_wait", "--sha", sha, "--branch", branch,
             "--dispatched-after", dispatched_after, "--output", str(receipt_path), "--timeout-seconds", "900"],
            cwd=repo_root, env=env, capture_output=True, text=True,
        )
        if wait.returncode or not receipt_path.is_file():
            raise ThreeWorkerFinalizationError("rea_verification_blocked:" + row["task_id"])
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if (receipt.get("status") != "VERIFIED_PENDING_REVIEW"
                or receipt.get("candidate_sha") != sha
                or receipt.get("candidate_branch") != branch
                or receipt.get("base_sha") != row.get("base_sha")):
            raise ThreeWorkerFinalizationError("rea_receipt_identity_mismatch:" + row["task_id"])
        evidence = {
            "status": "VERIFIED_PENDING_REVIEW",
            "candidate_sha": sha,
            "candidate_branch": branch,
            "verification_run_id": receipt.get("verification_run_id"),
            "base_sha": row["base_sha"],
            "lease_id": row["lease_id"],
            "run_nonce": row["run_nonce"],
            "patch_sha256": row["patch_sha256"],
            "worker_produced_sha": row["worker_produced_sha"],
            "test_outcome": receipt.get("test_outcome"),
            "identity_outcome": receipt.get("identity_outcome"),
            "risk": receipt.get("risk"),
            "rea_diff_sha256": receipt.get("rea_diff_sha256"),
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "recovery_ai_resume_authorized": False,
            "merge_deploy_authorized": False,
        }
        recovery = store.record_independent_verification_pending_review(row["task_id"], evidence=evidence)
        results.append({"task_id": row["task_id"], "candidate_sha": sha,
                        "candidate_branch": branch, "verification_run_id": receipt["verification_run_id"],
                        "recovery_ai": recovery})
    if len(results) != 3:
        raise ThreeWorkerFinalizationError("three_task_recovery_record_incomplete")
    output = {
        "status": "THREE_TASKS_VERIFIED_PENDING_HUMAN_REVIEW",
        "results": results,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }
    Path(output_path).write_text(json.dumps(output, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return output


def main() -> int:
    result = finalize_three_worker_candidates(
        candidates_path="/tmp/orca-three-worker-published-candidates.json",
        recovery_state_path="/tmp/orca-three-worker-recovery-ai.json",
        output_path="/tmp/orca-three-worker-rea-recovery.json",
        token=os.environ.get("GITHUB_TOKEN"),
        run_id=os.environ.get("GITHUB_RUN_ID"),
    )
    print("THREE_WORKER_RECOVERY_AI=" + result["status"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
