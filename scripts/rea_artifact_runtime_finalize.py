"""Finalize runtime REA only after the exact independent verifier has completed."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from scripts.rea_artifact_runtime import evaluate_and_record_runtime_artifact


def finalize(*, summary_path: str, verification_path: str, repo_root: str,
             output_path: str, stop_state: str, hold_state: str) -> dict:
    rows = [
        json.loads(line)
        for line in Path(summary_path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError("single_runtime_summary_required")
    verification = json.loads(Path(verification_path).read_text(encoding="utf-8"))
    if not isinstance(verification, dict) or verification.get("status") != "VERIFIED_PENDING_REVIEW":
        raise ValueError("exact_independent_verification_not_complete")
    receipt = verification.get("independent_receipt")
    metadata = verification.get("independent_run_metadata")
    run_id = verification.get("verification_run_id")
    if (
        not isinstance(receipt, dict)
        or not isinstance(metadata, dict)
        or type(run_id) is not int
        or receipt.get("run_id") != run_id
        or metadata.get("id") != run_id
        or metadata.get("status") != "completed"
        or metadata.get("conclusion") != "success"
        or metadata.get("head_sha") != verification.get("candidate_sha")
        or rows[0].get("produced_sha") != verification.get("candidate_sha")
    ):
        raise ValueError("trusted_verifier_metadata_identity_mismatch")
    result = evaluate_and_record_runtime_artifact(
        rows[0],
        repo_root=repo_root,
        output_path=output_path,
        stop_state=stop_state,
        hold_state=hold_state,
        independent_receipt=receipt,
        independent_run_metadata=metadata,
    )
    # This produces evidence only. The evaluator must never grant execution,
    # patch, HOLD-clear, merge, or deployment authority.
    if (
        result.get("status") != "PASS"
        or result.get("execution_authorized") is not False
        or result.get("patch_authorized") is not False
        or result.get("hold_clear_authorized") is not False
        or result.get("merge_deploy_authorized") is not False
    ):
        raise ValueError("post_verifier_rea_not_pass_or_authority_invalid")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", required=True)
    parser.add_argument("--verification", required=True)
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--stop-state", choices=("INACTIVE", "ACTIVE", "UNKNOWN"), required=True)
    parser.add_argument("--hold-state", choices=("CLEAR", "HOLD", "UNKNOWN"), required=True)
    args = parser.parse_args()
    result = finalize(
        summary_path=args.summary,
        verification_path=args.verification,
        repo_root=args.repo_root,
        output_path=args.output,
        stop_state=args.stop_state,
        hold_state=args.hold_state,
    )
    print("POST_VERIFIER_REA=" + str(result.get("status")))
    print("POST_VERIFIER_REA_REASON=" + str(result.get("reason_code")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
