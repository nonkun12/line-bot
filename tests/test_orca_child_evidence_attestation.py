from __future__ import annotations

import hashlib
import json
import subprocess

import pytest

from scripts.orca_child_evidence_bundle import build_child_evidence_bundle
from scripts.orca_budget_attestation import build_attestation
from scripts.orca_child_evidence_attestation import (
    ChildEvidenceAttestationError, validate_child_evidence_archive,
    verify_child_evidence_attestation,
)


REPO = "nonkun12/line-bot"
REPO_ID = 1287811740
CHILD = "7001"
PARENT = "6001"
SHA = "a" * 40
NONCE = "b" * 32
SLOT = "2"


def _env():
    return {
        "GITHUB_REPOSITORY": REPO, "GITHUB_REPOSITORY_ID": str(REPO_ID),
        "GITHUB_RUN_ID": CHILD, "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_SHA": SHA,
        "GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/orca-independent-worker.yml@refs/heads/main",
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
        "ORCA_PARENT_RUN_ID": PARENT, "ORCA_CORRELATION_ID": NONCE,
        "ORCA_WORKER_SLOT": SLOT,
    }


def _write_budget_attestation(evidence):
    budget = build_attestation(
        repository=REPO, repository_private=False, runner_label="ubuntu-24.04",
        owner_confirmed="true", run_id=CHILD, run_attempt="1", base_sha=SHA,
        provider="litert-lm", model="gemma4-e2b",
        endpoint="http://127.0.0.1:9379/v1", inference_verified="true",
    )
    (evidence / "orca-budget-attestation.json").write_text(json.dumps(budget))


def _archive(tmp_path):
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    worker_receipt = {"task_id": "task-a", "base_sha": SHA, "result": {"status": "PASS"}}
    receipt_digest = hashlib.sha256(json.dumps(
        worker_receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    (evidence / "orca-child-worker-results.json").write_text(json.dumps({
        "status": "FINISHED_WITH_ISOLATED_RESULTS", "claimed": 1,
        "workers": {"task-a": {"status": "REVIEW_PENDING", "lease_id": "c" * 64,
                               "evidence_sha256": receipt_digest,
                               "worker_receipt": worker_receipt}},
    }))
    (evidence / "orca-multi-lease-queue.json").write_text(json.dumps({
        "results": [{
            "task_id": "task-a", "lease_id": "c" * 64, "run_id": CHILD,
            "base_sha": SHA, "status": "completed", "evidence_sha256": receipt_digest,
        }],
    }))
    (evidence / "recovery-ai-state.json").write_text(json.dumps({
        "schema_version": 1, "tasks": {}, "checkpoint": None,
    }))
    _write_budget_attestation(evidence)
    out = tmp_path / "orca-child-evidence.tar.gz"
    build_child_evidence_bundle(evidence_dir=evidence, output_path=out, env=_env())
    return out


def _expected(path):
    return {
        "repository": REPO, "repository_id": REPO_ID,
        "child_run_id": CHILD, "child_run_attempt": 1, "child_sha": SHA,
        "parent_run_id": PARENT, "correlation_id": NONCE, "slot": SLOT,
    }


def test_validates_child_archive_and_receipt_binding(tmp_path):
    archive = _archive(tmp_path)
    result = validate_child_evidence_archive(
        archive, **_expected(archive),
    )
    assert result["task_id"] == "task-a"
    assert result["worker_status"] == "REVIEW_PENDING"
    assert result["queue_receipt"]["run_id"] == CHILD


def test_rejects_manifest_child_run_id_mismatch(tmp_path):
    archive = _archive(tmp_path)
    with pytest.raises(ChildEvidenceAttestationError, match="manifest_binding_mismatch"):
        validate_child_evidence_archive(
            archive, **(_expected(archive) | {"child_run_id": "7002"}),
        )


def test_rejects_tar_path_traversal(tmp_path):
    import io
    import tarfile
    archive = tmp_path / "bad.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        data = b"bad"
        info = tarfile.TarInfo("../manifest.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    with pytest.raises(ChildEvidenceAttestationError, match="archive_invalid"):
        validate_child_evidence_archive(archive, **_expected(archive))


def test_verifies_sigstore_identity_digest_and_subject(tmp_path):
    archive = _archive(tmp_path)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    output = [{
        "verificationResult": {
            "signature": {"certificate": {
                "subjectAlternativeName": {
                    "value": "https://github.com/nonkun12/line-bot/.github/workflows/orca-independent-worker.yml@refs/heads/main"
                },
                "issuer": "https://token.actions.githubusercontent.com",
                "sourceRepositoryURI": "https://github.com/nonkun12/line-bot",
                "sourceRepositoryIdentifier": str(REPO_ID),
                "sourceRepositoryDigest": SHA,
                "sourceRepositoryRef": "refs/heads/main",
            }},
            "statement": {"subject": [{
                "name": archive.name, "digest": {"sha256": digest},
            }]},
            "verifiedTimestamps": [{
                "type": "Tlog", "timestamp": "2026-12-23T13:40:00Z",
            }],
        },
    }]
    def runner(args, **kwargs):
        assert args[0:3] == ["gh", "attestation", "verify"]
        return subprocess.CompletedProcess(args, 0, json.dumps(output), "")
    result = verify_child_evidence_attestation(
        archive, **_expected(archive),
        started_at="2026-12-23T13:30:00Z",
        completed_at="2026-12-23T13:50:00Z",
        token="test-token", runner=runner,
    )
    assert result["task_id"] == "task-a"


def test_rejects_wrong_sigstore_signer(tmp_path):
    archive = _archive(tmp_path)
    output = [{
        "verificationResult": {
            "signature": {"certificate": {
                "subjectAlternativeName": "https://github.com/attacker/workflow.yml@refs/heads/main",
                "issuer": "https://token.actions.githubusercontent.com",
                "sourceRepositoryURI": "https://github.com/nonkun12/line-bot",
                "sourceRepositoryIdentifier": str(REPO_ID),
                "sourceRepositoryDigest": SHA,
                "sourceRepositoryRef": "refs/heads/main",
            }},
            "statement": {"subject": [{
                "name": archive.name,
                "digest": {"sha256": hashlib.sha256(archive.read_bytes()).hexdigest()},
            }]},
            "verifiedTimestamps": [{"type": "Tlog", "timestamp": "2026-12-23T13:40:00Z"}],
        },
    }]
    def runner(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, json.dumps(output), "")
    with pytest.raises(ChildEvidenceAttestationError, match="signer_or_subject_mismatch"):
        verify_child_evidence_attestation(
            archive, **_expected(archive),
            started_at="2026-12-23T13:30:00Z",
            completed_at="2026-12-23T13:50:00Z",
            token="test-token", runner=runner,
        )


def test_validates_failed_child_receipt_and_exact_recovery_record(tmp_path):
    evidence = tmp_path / "failed-evidence"
    evidence.mkdir()
    worker_receipt = {"task_id": "task-a", "base_sha": SHA, "result": {"status": "FAIL"}}
    digest = hashlib.sha256(json.dumps(
        worker_receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    worker_result = {
        "task_id": "task-a", "status": "FAIL",
        "orca_lease": {"run_id": CHILD, "lease_id": "c" * 64},
    }
    (evidence / "orca-child-worker-results.json").write_text(json.dumps({
        "status": "FINISHED_WITH_ISOLATED_RESULTS", "claimed": 1,
        "workers": {"task-a": {
            "status": "FAILED", "lease_id": "c" * 64,
            "worker_result": worker_result, "worker_receipt": worker_receipt,
        }},
    }))
    (evidence / "orca-multi-lease-queue.json").write_text(json.dumps({
        "results": [{
            "task_id": "task-a", "lease_id": "c" * 64, "run_id": CHILD,
            "base_sha": SHA, "status": "failed", "evidence_sha256": digest,
        }],
    }))
    (evidence / "recovery-ai-state.json").write_text(json.dumps({
        "schema_version": 1, "tasks": {"task-a": {"held": True}}, "checkpoint": None,
    }))
    _write_budget_attestation(evidence)
    archive = tmp_path / "failed.tar.gz"
    build_child_evidence_bundle(evidence_dir=evidence, output_path=archive, env=_env())
    result = validate_child_evidence_archive(archive, **_expected(archive))
    assert result["worker_status"] == "FAILED"
    assert result["task_id"] == "task-a"
    assert result["queue_receipt"]["evidence_sha256"] == digest


def test_rejects_failed_child_receipt_digest_mismatch(tmp_path):
    evidence = tmp_path / "failed-evidence"
    evidence.mkdir()
    worker_receipt = {"task_id": "task-a", "base_sha": SHA, "result": {"status": "FAIL"}}
    worker_result = {
        "task_id": "task-a", "status": "FAIL",
        "orca_lease": {"run_id": CHILD, "lease_id": "c" * 64},
    }
    (evidence / "orca-child-worker-results.json").write_text(json.dumps({
        "status": "FINISHED_WITH_ISOLATED_RESULTS", "claimed": 1,
        "workers": {"task-a": {
            "status": "FAILED", "lease_id": "c" * 64,
            "worker_result": worker_result, "worker_receipt": worker_receipt,
        }},
    }))
    (evidence / "orca-multi-lease-queue.json").write_text(json.dumps({
        "results": [{
            "task_id": "task-a", "lease_id": "c" * 64, "run_id": CHILD,
            "base_sha": SHA, "status": "failed", "evidence_sha256": "f" * 64,
        }],
    }))
    (evidence / "recovery-ai-state.json").write_text(json.dumps({
        "schema_version": 1, "tasks": {"task-a": {"held": True}}, "checkpoint": None,
    }))
    _write_budget_attestation(evidence)
    archive = tmp_path / "failed-bad.tar.gz"
    build_child_evidence_bundle(evidence_dir=evidence, output_path=archive, env=_env())
    with pytest.raises(ChildEvidenceAttestationError, match="failure_digest_mismatch"):
        validate_child_evidence_archive(archive, **_expected(archive))
