"""Finalize an Orca provisional task into human review after exact independent REA."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

from scripts.orca_state_branch_guard import require_protected_branch


class HandoffFinalizationError(RuntimeError):
    pass


def _api_get(repository: str, run_id: int, token: str) -> dict[str, Any]:
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/actions/runs/{run_id}",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "line-bot-orca-rea-handoff",
        },
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        value = json.loads(response.read(1_000_000).decode("utf-8"))
    if not isinstance(value, dict):
        raise HandoffFinalizationError("workflow_run_metadata_invalid")
    return value


def build_review_handoff(
    *,
    candidate: dict[str, Any],
    candidate_evidence: str,
    receipt: dict[str, Any],
    diff_scan: dict[str, Any],
    verification_run: dict[str, Any],
    source_run: dict[str, Any],
    source_run_id: int,
    source_run_attempt: int,
    expected_repository: str,
    candidate_parent_sha: str,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Build the exact review-only handoff after validating both workflow identities."""
    from scripts.rea_candidate_dispatch_identity import resolve_candidate_dispatch_base
    from scripts.rea_handoff_evidence import validate_independent_diff_evidence, validate_orca_lease_binding

    if type(source_run_id) is not int or source_run_id <= 0:
        raise HandoffFinalizationError("source_run_id_invalid")
    if type(source_run_attempt) is not int or source_run_attempt <= 0:
        raise HandoffFinalizationError("source_run_attempt_invalid")
    branch = f"rea-candidate/{source_run_id}"
    if source_run.get("run_attempt") != source_run_attempt:
        raise HandoffFinalizationError("source_run_attempt_mismatch")
    try:
        base_sha = resolve_candidate_dispatch_base(
            source_run,
            repository=expected_repository,
            branch=branch,
            candidate_sha=candidate.get("produced_sha", ""),
            parent_sha=candidate_parent_sha,
        )
    except Exception as exc:
        raise HandoffFinalizationError("source_run_identity_rejected:" + str(exc)[:80]) from None

    verification_id = verification_run.get("id")
    verification_attempt = verification_run.get("run_attempt")
    produced_sha = candidate.get("produced_sha")
    if (
        verification_run.get("path") != ".github/workflows/rea-independent-verification.yml"
        or verification_run.get("event") != "workflow_dispatch"
        or verification_run.get("head_branch") != branch
        or verification_run.get("head_sha") != produced_sha
        or verification_run.get("status") != "completed"
        or verification_run.get("conclusion") != "success"
        or not isinstance(verification_run.get("repository"), dict)
        or verification_run["repository"].get("full_name") != expected_repository
        or type(verification_id) is not int or verification_id <= 0
        or type(verification_attempt) is not int or verification_attempt <= 0
    ):
        raise HandoffFinalizationError("verification_run_identity_rejected")

    lease_claim = candidate.get("orca_lease")
    if (
        not isinstance(lease_claim, dict)
        or lease_claim.get("run_id") != str(source_run_id)
        or lease_claim.get("source_run_attempt") != source_run_attempt
    ):
        raise HandoffFinalizationError("candidate_source_lease_identity_mismatch")

    verification_digest = validate_independent_diff_evidence(
        receipt,
        diff_scan,
        verification_run,
        expected_run_id=verification_id,
        expected_base_sha=base_sha,
        expected_target_sha=produced_sha,
    )
    candidate_digest = hashlib.sha256(candidate_evidence.encode("utf-8")).hexdigest()
    receipt_digest = hashlib.sha256(
        json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    # The caller supplies the durable queue snapshot so this binding is
    # calculated against the live lease immediately before the CAS transition.
    handoff = {
        "schema_version": 1,
        "gate": "REVIEW_REQUIRED",
        "reason_code": "independent_diff_scan_passed_human_review_required",
        "task_id": candidate.get("task_id"),
        "base_sha": base_sha,
        "produced_sha": produced_sha,
        "run_nonce": candidate.get("run_nonce"),
        "source_run_id": source_run_id,
        "source_run_attempt": source_run_attempt,
        "candidate_branch": branch,
        "verification_run_id": verification_id,
        "verification_run_attempt": verification_attempt,
        "candidate_evidence_sha256": candidate_digest,
        "receipt_sha256": receipt_digest,
        "diff_scan_sha256": verification_digest,
        "diff_sha256": diff_scan.get("diff_sha256"),
        "test_outcome": "SUCCESS",
        "risk": "LOW",
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    return handoff, {}


def finalize(
    *,
    provisional_path: str | Path,
    evidence_dir: str | Path,
    output_path: str | Path,
    repository: str,
    state_branch: str,
    state_path: str,
    owner: str,
    source_run_id: int,
    source_run_attempt: int,
    candidate_parent_sha: str,
    token: str,
    public_keys: dict[str, str],
) -> dict[str, Any]:
    from scripts.orca_approval_verifier import build_ed25519_verifier
    from scripts.orca_github_queue_store import GitHubQueueStateStore
    from scripts.orca_queue_runtime import OrcaQueueRuntime
    from scripts.orca_worker_bridge import OrcaWorkerBridge
    from scripts.rea_handoff_evidence import validate_orca_lease_binding

    raw_candidate = Path(provisional_path).read_text(encoding="utf-8")
    rows = [line for line in raw_candidate.splitlines() if line.strip()]
    if len(rows) != 1:
        raise HandoffFinalizationError("candidate_evidence_not_single_task")
    candidate = json.loads(rows[0])
    if not isinstance(candidate, dict):
        raise HandoffFinalizationError("candidate_evidence_row_invalid")

    directory = Path(evidence_dir)
    receipt = json.loads((directory / "rea-independent-verification.json").read_text(encoding="utf-8"))
    diff_scan = json.loads((directory / "rea-diff-scan.json").read_text(encoding="utf-8"))
    if not isinstance(receipt, dict) or not isinstance(diff_scan, dict):
        raise HandoffFinalizationError("verification_artifacts_invalid")

    source_run = _api_get(repository, source_run_id, token)
    verification_id = receipt.get("run_id")
    if type(verification_id) is not int or verification_id <= 0:
        raise HandoffFinalizationError("verification_run_id_invalid")
    verification_run = _api_get(repository, verification_id, token)
    handoff, _ = build_review_handoff(
        candidate=candidate,
        candidate_evidence=raw_candidate,
        receipt=receipt,
        diff_scan=diff_scan,
        verification_run=verification_run,
        source_run=source_run,
        source_run_id=source_run_id,
        source_run_attempt=source_run_attempt,
        expected_repository=repository,
        candidate_parent_sha=candidate_parent_sha,
    )

    store = GitHubQueueStateStore(
        token=token, repository=repository, branch=state_branch, path=state_path,
    )
    runtime = OrcaQueueRuntime(
        store=store, approval_verifier=build_ed25519_verifier(public_keys),
    )
    _, queue_state = store.load()
    matches = [
        item for item in queue_state.get("tasks", [])
        if isinstance(item, dict) and item.get("task_id") == candidate.get("task_id")
    ]
    if len(matches) != 1:
        raise HandoffFinalizationError("claimed_queue_task_missing_or_ambiguous")
    task = matches[0]
    if task.get("status") != "claimed":
        raise HandoffFinalizationError("claimed_queue_task_state_changed")
    lease_binding = validate_orca_lease_binding(
        {
            **candidate,
            "source_run_id": source_run_id,
            "source_run_attempt": source_run_attempt,
        },
        queue_state,
    )
    handoff["lease_binding"] = lease_binding

    bridge = OrcaWorkerBridge(runtime=runtime, worker=lambda *_: {})
    result = bridge.finalize_verified_handoff_pending_review(
        task=task,
        candidate_evidence=raw_candidate,
        handoff=handoff,
        receipt=receipt,
        diff_scan=diff_scan,
        verification_run=verification_run,
        owner=owner,
        run_id=str(source_run_id),
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provisional", required=True)
    parser.add_argument("--evidence-dir", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--state-branch", default="orca-state")
    parser.add_argument("--state-path", default="state/queue.json")
    parser.add_argument("--owner", required=True)
    parser.add_argument("--source-run-id", type=int, required=True)
    parser.add_argument("--source-run-attempt", type=int, required=True)
    parser.add_argument("--candidate-parent-sha", required=True)
    args = parser.parse_args()
    result: dict[str, Any]
    try:
        token = os.environ.get("GH_TOKEN", "").strip()
        raw_keys = os.environ.get("ORCA_APPROVAL_PUBLIC_KEYS_JSON", "")
        if not token:
            raise HandoffFinalizationError("github_token_missing")
        public_keys = json.loads(raw_keys)
        if not isinstance(public_keys, dict) or not public_keys:
            raise HandoffFinalizationError("approval_public_keys_missing")
        require_protected_branch(
            repository=args.repository, branch=args.state_branch, token=token,
        )
        result = finalize(
            provisional_path=args.provisional,
            evidence_dir=args.evidence_dir,
            output_path=args.output,
            repository=args.repository,
            state_branch=args.state_branch,
            state_path=args.state_path,
            owner=args.owner,
            source_run_id=args.source_run_id,
            source_run_attempt=args.source_run_attempt,
            candidate_parent_sha=args.candidate_parent_sha,
            token=token,
            public_keys=public_keys,
        )
        status = 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, HandoffFinalizationError) else "orca_rea_handoff_finalization_failed"
        result = {
            "status": "BLOCKED",
            "reason_code": reason[:120],
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }
        status = 1
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print("ORCA_REA_HANDOFF=" + str(result.get("status", "BLOCKED")))
    print(json.dumps(result, sort_keys=True))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
