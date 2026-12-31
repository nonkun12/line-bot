from __future__ import annotations

import json

import pytest

from scripts import rea_artifact_runtime_finalize as finalize_module


def _files(tmp_path, *, candidate_sha="b" * 40, run_id=987):
    summary = tmp_path / "summary.jsonl"
    summary.write_text(json.dumps({
        "task_id": "test-only-task",
        "base_sha": "a" * 40,
        "produced_sha": candidate_sha,
        "post_generation_rea": {
            "status": "PASS",
            "base_sha": "a" * 40,
            "target_sha": candidate_sha,
        },
    }) + "\n", encoding="utf-8")
    verification = tmp_path / "verification.json"
    receipt = {
        "schema_version": 1,
        "run_id": run_id,
        "verified_sha": candidate_sha,
        "test_outcome": "SUCCESS",
        "identity_outcome": "SUCCESS",
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    metadata = {
        "id": run_id,
        "status": "completed",
        "conclusion": "success",
        "repository": {"full_name": "nonkun12/line-bot"},
        "path": ".github/workflows/rea-independent-verification.yml",
        "event": "workflow_dispatch",
        "head_branch": "rea-candidate/123",
        "head_sha": candidate_sha,
    }
    verification.write_text(json.dumps({
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_sha": candidate_sha,
        "verification_run_id": run_id,
        "independent_receipt": receipt,
        "independent_run_metadata": metadata,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }), encoding="utf-8")
    return summary, verification, receipt, metadata


def test_finalize_passes_exact_receipt_and_run_metadata_only_after_verifier(tmp_path, monkeypatch):
    summary, verification, receipt, metadata = _files(tmp_path)
    observed = {}

    def evaluate(row, **kwargs):
        observed["row"] = row
        observed.update(kwargs)
        return {
            "status": "PASS",
            "reason_code": "artifact_evidence_verified",
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }

    monkeypatch.setattr(finalize_module, "evaluate_and_record_runtime_artifact", evaluate)
    result = finalize_module.finalize(
        summary_path=str(summary),
        verification_path=str(verification),
        repo_root=str(tmp_path),
        output_path=str(tmp_path / "rea.jsonl"),
        stop_state="INACTIVE",
        hold_state="CLEAR",
    )
    assert result["status"] == "PASS"
    assert observed["independent_receipt"] == receipt
    assert observed["independent_run_metadata"] == metadata
    assert observed["stop_state"] == "INACTIVE"
    assert observed["hold_state"] == "CLEAR"


@pytest.mark.parametrize("mutation", ["run_id", "sha", "status"])
def test_finalize_rejects_mismatched_or_incomplete_verifier_identity(tmp_path, mutation):
    summary, verification, _, _ = _files(tmp_path)
    payload = json.loads(verification.read_text(encoding="utf-8"))
    if mutation == "run_id":
        payload["independent_run_metadata"]["id"] = 988
    elif mutation == "sha":
        payload["independent_run_metadata"]["head_sha"] = "c" * 40
    else:
        payload["independent_run_metadata"]["status"] = "in_progress"
    verification.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="trusted_verifier_metadata_identity_mismatch"):
        finalize_module.finalize(
            summary_path=str(summary),
            verification_path=str(verification),
            repo_root=str(tmp_path),
            output_path=str(tmp_path / "rea.jsonl"),
            stop_state="INACTIVE",
            hold_state="CLEAR",
        )


def test_finalize_rejects_any_authority_grant(tmp_path, monkeypatch):
    summary, verification, _, _ = _files(tmp_path)
    monkeypatch.setattr(
        finalize_module,
        "evaluate_and_record_runtime_artifact",
        lambda *args, **kwargs: {
            "status": "PASS",
            "execution_authorized": False,
            "patch_authorized": True,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
    )
    with pytest.raises(ValueError, match="post_verifier_rea_not_pass_or_authority_invalid"):
        finalize_module.finalize(
            summary_path=str(summary),
            verification_path=str(verification),
            repo_root=str(tmp_path),
            output_path=str(tmp_path / "rea.jsonl"),
            stop_state="INACTIVE",
            hold_state="CLEAR",
        )
