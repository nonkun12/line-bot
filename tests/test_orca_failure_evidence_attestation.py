import hashlib
import json
from pathlib import Path

import pytest

from scripts.orca_failure_evidence_attestation import (
    FailureEvidenceAttestationError,
    validate_evidence_directory,
)


REPOSITORY = "nonkun12/line-bot"
RUN_ID = "50930000000"
RUN_ATTEMPT = 2
BASE_SHA = "a" * 40
TASK_ID = "sample-failed-task"
LEASE_ID = "b" * 64
WORKER_RUN_ID = f"{RUN_ID}:1"
QUEUE_DIGEST = "c" * 64


def _write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _evidence_dir(tmp_path: Path) -> Path:
    root = tmp_path
    row = {
        "task_id": TASK_ID,
        "status": "FAIL",
        "base_sha": BASE_SHA,
        "orca_lease": {"lease_id": LEASE_ID, "run_id": WORKER_RUN_ID},
    }
    (root / "minimal-autonomous-loop.jsonl").write_text(
        json.dumps(row, sort_keys=True) + "\n", encoding="utf-8"
    )
    _write_json(root / "recovery-ai-state.json", {"schema_version": 1, "tasks": {}})
    _write_json(root / "recovery-ai-state-readback.json", {
        "recovery_ai": {
            "schema_version": 1,
            "tasks": {
                TASK_ID: {
                    "held": True,
                    "last_decision_action": "HOLD",
                    "source_failure_evidence": {
                        "lease_id": LEASE_ID,
                        "worker_run_id": WORKER_RUN_ID,
                        "queue_evidence_sha256": QUEUE_DIGEST,
                    }
                }
            },
        }
    })
    _write_json(root / "orca-three-worker-failure-evidence.json", {"schema_version": 1, "source_failures": [], "unbound_failures": []})
    _write_json(root / "orca-multi-lease-queue.json", {
        "results": [{
            "task_id": TASK_ID,
            "status": "failed",
            "lease_id": LEASE_ID,
            "run_id": WORKER_RUN_ID,
            "base_sha": BASE_SHA,
            "evidence_sha256": QUEUE_DIGEST,
        }]
    })
    names = (
        "minimal-autonomous-loop.jsonl",
        "recovery-ai-state.json",
        "recovery-ai-state-readback.json",
        "orca-multi-lease-queue.json",
        "orca-three-worker-failure-evidence.json",
    )
    manifest = {
        "schema_version": 1,
        "source_repository": REPOSITORY,
        "source_run_id": int(RUN_ID),
        "source_run_attempt": RUN_ATTEMPT,
        "source_run_name": "Distributed Autonomous Development Loop",
        "source_workflow_id": 369890295,
        "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
        "source_run_branch": "main",
        "source_run_sha": BASE_SHA,
        "task_ids": [TASK_ID],
        "subjects": {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in names
        },
    }
    _write_json(root / "orca-failure-evidence-manifest.json", manifest)
    return root


def _validate(root: Path):
    return validate_evidence_directory(
        root,
        repository=REPOSITORY,
        source_run_id=RUN_ID,
        source_run_attempt=RUN_ATTEMPT,
        source_run_sha=BASE_SHA,
        task_id=TASK_ID,
        worker_run_id=WORKER_RUN_ID,
        lease_id=LEASE_ID,
        queue_evidence_sha256=QUEUE_DIGEST,
    )


def test_valid_failure_evidence_manifest_and_queue_binding_pass(tmp_path):
    manifest = _validate(_evidence_dir(tmp_path))
    assert manifest["task_ids"] == [TASK_ID]
    assert manifest["source_run_attempt"] == RUN_ATTEMPT


def test_tampered_subject_is_rejected(tmp_path):
    root = _evidence_dir(tmp_path)
    with (root / "minimal-autonomous-loop.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("{}\n")
    with pytest.raises(FailureEvidenceAttestationError, match="subject_digest_mismatch"):
        _validate(root)


def test_wrong_attempt_is_rejected(tmp_path):
    root = _evidence_dir(tmp_path)
    manifest_path = root / "orca-failure-evidence-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["source_run_attempt"] = RUN_ATTEMPT + 1
    _write_json(manifest_path, manifest)
    with pytest.raises(FailureEvidenceAttestationError, match="manifest_binding_mismatch"):
        _validate(root)


def test_queue_receipt_mismatch_is_rejected(tmp_path):
    root = _evidence_dir(tmp_path)
    queue_path = root / "orca-multi-lease-queue.json"
    queue = json.loads(queue_path.read_text(encoding="utf-8"))
    queue["results"][0]["evidence_sha256"] = "d" * 64
    _write_json(queue_path, queue)
    manifest_path = root / "orca-failure-evidence-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["subjects"]["orca-multi-lease-queue.json"] = hashlib.sha256(
        queue_path.read_bytes()
    ).hexdigest()
    _write_json(manifest_path, manifest)
    with pytest.raises(FailureEvidenceAttestationError, match="queue_receipt_mismatch"):
        _validate(root)



def test_retry_admission_verifier_requires_all_sigstore_attestations(tmp_path, monkeypatch):
    import shutil

    import scripts.orca_failure_evidence_attestation as attestation

    evidence = _evidence_dir(tmp_path)
    calls = []

    def fake_run_gh(args, *, env, timeout=120):
        calls.append(args)
        if args[:2] == ["api", "--paginate"]:
            return f"minimal-autonomous-loop-{RUN_ID}-{RUN_ATTEMPT}\n"
        if args[:2] == ["run", "download"]:
            destination = Path(args[args.index("--dir") + 1])
            shutil.copytree(evidence, destination, dirs_exist_ok=True)
            return ""
        if args[:2] == ["attestation", "verify"]:
            return ""
        raise AssertionError(f"unexpected gh command: {args}")

    monkeypatch.setattr(attestation, "_run_gh", fake_run_gh)
    manifest = attestation.verify_source_failure_attestation(
        repository=REPOSITORY,
        worker_run_id=WORKER_RUN_ID,
        task_id=TASK_ID,
        base_sha=BASE_SHA,
        lease_id=LEASE_ID,
        queue_evidence_sha256=QUEUE_DIGEST,
        gh_token="test-token",
    )

    verify_calls = [call for call in calls if call[:2] == ["attestation", "verify"]]
    assert len(verify_calls) == 6
    assert manifest["source_run_attempt"] == RUN_ATTEMPT
    assert all("--signer-workflow" in call for call in verify_calls)
    assert all("--source-ref" in call and "refs/heads/main" in call for call in verify_calls)
    assert all("--deny-self-hosted-runners" in call for call in verify_calls)


def test_retry_admission_verifier_fails_closed_when_sigstore_verification_fails(
    tmp_path, monkeypatch
):
    import shutil

    import scripts.orca_failure_evidence_attestation as attestation

    evidence = _evidence_dir(tmp_path)

    def fake_run_gh(args, *, env, timeout=120):
        if args[:2] == ["api", "--paginate"]:
            return f"minimal-autonomous-loop-{RUN_ID}-{RUN_ATTEMPT}\n"
        if args[:2] == ["run", "download"]:
            destination = Path(args[args.index("--dir") + 1])
            shutil.copytree(evidence, destination, dirs_exist_ok=True)
            return ""
        if args[:2] == ["attestation", "verify"]:
            raise FailureEvidenceAttestationError(
                "failure_evidence_attestation_verification_failed"
            )
        raise AssertionError(f"unexpected gh command: {args}")

    monkeypatch.setattr(attestation, "_run_gh", fake_run_gh)
    with pytest.raises(
        FailureEvidenceAttestationError,
        match="failure_evidence_attestation_missing_or_ambiguous",
    ):
        attestation.verify_source_failure_attestation(
            repository=REPOSITORY,
            worker_run_id=WORKER_RUN_ID,
            task_id=TASK_ID,
            base_sha=BASE_SHA,
            lease_id=LEASE_ID,
            queue_evidence_sha256=QUEUE_DIGEST,
            gh_token="test-token",
        )



def _three_worker_evidence_dir(tmp_path: Path) -> Path:
    root = tmp_path
    binding = {
        "schema_version": 1,
        "repository": REPOSITORY,
        "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
        "source_run_id": RUN_ID,
        "source_run_attempt": RUN_ATTEMPT,
        "source_run_sha": BASE_SHA,
        "task_id": TASK_ID,
        "worker_run_id": WORKER_RUN_ID,
        "lease_id": LEASE_ID,
        "queue_evidence_sha256": QUEUE_DIGEST,
    }
    record = {
        "held": True,
        "last_decision_action": "HOLD",
        "source_failure_evidence": binding,
    }
    _write_json(root / "minimal-autonomous-loop.jsonl", {})  # no legacy FAIL row is consumed
    _write_json(root / "recovery-ai-state.json", {
        "schema_version": 1, "tasks": {TASK_ID: record}, "checkpoint": None,
    })
    _write_json(root / "recovery-ai-state-readback.json", {
        "recovery_ai": {
            "schema_version": 1, "tasks": {TASK_ID: record}, "checkpoint": None,
            "state_updated_at": "2026-12-22T10:00:00+00:00",
        }
    })
    _write_json(root / "orca-multi-lease-queue.json", {"results": [{
        "task_id": TASK_ID, "status": "failed", "lease_id": LEASE_ID,
        "run_id": WORKER_RUN_ID, "base_sha": BASE_SHA,
        "evidence_sha256": QUEUE_DIGEST,
    }]})
    _write_json(root / "orca-three-worker-failure-evidence.json", {
        "schema_version": 1, "source_failures": [binding], "unbound_failures": [],
    })
    names = (
        "minimal-autonomous-loop.jsonl",
        "recovery-ai-state.json",
        "recovery-ai-state-readback.json",
        "orca-multi-lease-queue.json",
        "orca-three-worker-failure-evidence.json",
    )
    manifest = {
        "schema_version": 1,
        "evidence_type": "three_worker_failure_v1",
        "source_repository": REPOSITORY,
        "source_run_id": int(RUN_ID),
        "source_run_attempt": RUN_ATTEMPT,
        "source_run_name": "Distributed Autonomous Development Loop",
        "source_workflow_id": 369890295,
        "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
        "source_run_branch": "main",
        "source_run_sha": BASE_SHA,
        "task_ids": [TASK_ID],
        "subjects": {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in names
        },
    }
    _write_json(root / "orca-failure-evidence-manifest.json", manifest)
    return root


def test_native_three_worker_failure_evidence_is_verified_without_legacy_fail_row(tmp_path):
    root = _three_worker_evidence_dir(tmp_path)
    manifest = validate_evidence_directory(
        root, repository=REPOSITORY, source_run_id=RUN_ID,
        source_run_attempt=RUN_ATTEMPT, source_run_sha=BASE_SHA,
        task_id=TASK_ID, worker_run_id=WORKER_RUN_ID, lease_id=LEASE_ID,
        queue_evidence_sha256=QUEUE_DIGEST,
    )
    assert manifest["evidence_type"] == "three_worker_failure_v1"


def test_native_three_worker_evidence_rejects_missing_durable_hold(tmp_path):
    root = _three_worker_evidence_dir(tmp_path)
    readback = _read_json(root / "recovery-ai-state-readback.json")
    readback["recovery_ai"]["tasks"][TASK_ID]["held"] = False
    _write_json(root / "recovery-ai-state-readback.json", readback)
    manifest_path = root / "orca-failure-evidence-manifest.json"
    manifest = _read_json(manifest_path)
    manifest["subjects"]["recovery-ai-state-readback.json"] = hashlib.sha256(
        (root / "recovery-ai-state-readback.json").read_bytes()
    ).hexdigest()
    _write_json(manifest_path, manifest)
    with pytest.raises(FailureEvidenceAttestationError, match="three_worker_recovery_hold_not_durable"):
        validate_evidence_directory(
            root, repository=REPOSITORY, source_run_id=RUN_ID,
            source_run_attempt=RUN_ATTEMPT, source_run_sha=BASE_SHA,
            task_id=TASK_ID, worker_run_id=WORKER_RUN_ID, lease_id=LEASE_ID,
            queue_evidence_sha256=QUEUE_DIGEST,
        )



def test_native_three_worker_evidence_rejects_durable_binding_with_wrong_attempt(tmp_path):
    root = _three_worker_evidence_dir(tmp_path)
    for filename in ("recovery-ai-state.json", "recovery-ai-state-readback.json"):
        path = root / filename
        value = _read_json(path)
        record = value.get("tasks", {}).get(TASK_ID) if filename == "recovery-ai-state.json" else value["recovery_ai"]["tasks"][TASK_ID]
        record["source_failure_evidence"]["source_run_attempt"] = RUN_ATTEMPT + 1
        _write_json(path, value)
    manifest_path = root / "orca-failure-evidence-manifest.json"
    manifest = _read_json(manifest_path)
    for filename in ("recovery-ai-state.json", "recovery-ai-state-readback.json"):
        manifest["subjects"][filename] = hashlib.sha256((root / filename).read_bytes()).hexdigest()
    _write_json(manifest_path, manifest)
    with pytest.raises(FailureEvidenceAttestationError, match="three_worker_durable_binding_mismatch"):
        validate_evidence_directory(
            root, repository=REPOSITORY, source_run_id=RUN_ID,
            source_run_attempt=RUN_ATTEMPT, source_run_sha=BASE_SHA,
            task_id=TASK_ID, worker_run_id=WORKER_RUN_ID, lease_id=LEASE_ID,
            queue_evidence_sha256=QUEUE_DIGEST,
        )


def test_attestor_inspects_successful_and_failed_parent_runs_without_pr_runs():
    workflow = Path(".github/workflows/orca-failure-evidence-attestor.yml").read_text(encoding="utf-8")
    assert "conclusion == 'success'" in workflow
    assert "conclusion == 'failure'" in workflow
    assert "head_branch == 'main'" in workflow
    assert "event != 'pull_request'" in workflow
