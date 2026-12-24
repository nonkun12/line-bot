import hashlib
import json
from datetime import datetime, timezone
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


def _evidence_dir(tmp_path: Path, worker_run_id: str = WORKER_RUN_ID) -> Path:
    root = tmp_path
    row = {
        "task_id": TASK_ID,
        "status": "FAIL",
        "base_sha": BASE_SHA,
        "orca_lease": {"lease_id": LEASE_ID, "run_id": worker_run_id},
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
                    "source_failure_evidence": {
                        "lease_id": LEASE_ID,
                        "run_id": worker_run_id,
                        "queue_evidence_sha256": QUEUE_DIGEST,
                    }
                }
            },
        }
    })
    _write_json(root / "orca-multi-lease-queue.json", {
        "results": [{
            "task_id": TASK_ID,
            "status": "failed",
            "lease_id": LEASE_ID,
            "run_id": worker_run_id,
            "base_sha": BASE_SHA,
            "evidence_sha256": QUEUE_DIGEST,
        }]
    })
    names = (
        "minimal-autonomous-loop.jsonl",
        "recovery-ai-state.json",
        "recovery-ai-state-readback.json",
        "orca-multi-lease-queue.json",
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
        "source_task_job_name": "minimal-loop",
        "source_task_step_name": "Run one bounded autonomous task",
        "source_task_step_number": 29,
        "source_task_step_conclusion": "failure",
        "task_ids": [TASK_ID],
        "subjects": {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in names
        },
    }
    _write_json(root / "orca-failure-evidence-manifest.json", manifest)
    return root


def _validate(root: Path, worker_run_id: str = WORKER_RUN_ID):
    return validate_evidence_directory(
        root,
        repository=REPOSITORY,
        source_run_id=RUN_ID,
        source_run_attempt=RUN_ATTEMPT,
        source_run_sha=BASE_SHA,
        task_id=TASK_ID,
        worker_run_id=worker_run_id,
        lease_id=LEASE_ID,
        queue_evidence_sha256=QUEUE_DIGEST,
    )


def test_valid_failure_evidence_manifest_and_queue_binding_pass(tmp_path):
    manifest = _validate(_evidence_dir(tmp_path))
    assert manifest["task_ids"] == [TASK_ID]
    assert manifest["source_run_attempt"] == RUN_ATTEMPT



def test_numeric_github_child_run_id_is_accepted_and_bound(tmp_path):
    worker_run_id = "50930000001"
    manifest = _validate(_evidence_dir(tmp_path, worker_run_id), worker_run_id)
    assert manifest["task_ids"] == [TASK_ID]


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
    downloaded_artifacts = []

    def fake_run_gh(args, *, env, timeout=120):
        calls.append(args)
        if args == ["--version"]:
            return "gh version 2.102.0 (2026-09-30)"
        if args[:2] == ["api", "repos/nonkun12/line-bot"]:
            return "123456789"
        if args[:2] == ["api", "repos/" + REPOSITORY + "/actions/runs/" + RUN_ID]:
            return json.dumps({
                "run_attempt": RUN_ATTEMPT, "head_sha": BASE_SHA, "status": "completed",
                "run_started_at": "2026-12-23T00:00:00Z",
                "updated_at": "2026-12-23T00:10:00Z",
            })
        if args[:2] == ["api", "--paginate"]:
            return f"minimal-autonomous-loop-{RUN_ID}-{RUN_ATTEMPT - 1}\nminimal-autonomous-loop-{RUN_ID}-{RUN_ATTEMPT}\n"
        if args[:2] == ["run", "download"]:
            downloaded_artifacts.append(args[args.index("--name") + 1])
            destination = Path(args[args.index("--dir") + 1])
            shutil.copytree(evidence, destination, dirs_exist_ok=True)
            return ""
        if args[:2] == ["attestation", "verify"]:
            import hashlib
            subject_path = Path(args[2])
            certificate = {
                "subjectAlternativeName": {"type": "URI", "value": (
                    "https://github.com/nonkun12/line-bot/"
                    ".github/workflows/orca-failure-evidence-attestor.yml@refs/heads/main"
                )},
                "issuer": "https://token.actions.githubusercontent.com",
                "sourceRepositoryURI": "https://github.com/nonkun12/line-bot",
                "sourceRepositoryIdentifier": "123456789",
                "sourceRepositoryDigest": BASE_SHA,
                "sourceRepositoryRef": "refs/heads/main",
            }
            return json.dumps([{"verificationResult": {
                "signature": {"certificate": certificate},
                "verifiedTimestamps": [{"type": "Tlog", "timestamp": "2026-12-23T00:05:00Z"}],
                "statement": {"subject": [{
                    "name": subject_path.name,
                    "digest": {"sha256": hashlib.sha256(subject_path.read_bytes()).hexdigest()},
                }]},
            }}])
        raise AssertionError(f"unexpected gh command: {args}")

    monkeypatch.setattr(attestation, "_run_gh", fake_run_gh)
    manifest = attestation.verify_source_failure_attestation(
        repository=REPOSITORY,
        worker_run_id=WORKER_RUN_ID,
        source_run_attempt=RUN_ATTEMPT,
        task_id=TASK_ID,
        base_sha=BASE_SHA,
        lease_id=LEASE_ID,
        queue_evidence_sha256=QUEUE_DIGEST,
        gh_token="test-token",
    )

    assert downloaded_artifacts == [f"minimal-autonomous-loop-{RUN_ID}-{RUN_ATTEMPT}"]
    verify_calls = [call for call in calls if call[:2] == ["attestation", "verify"]]
    assert len(verify_calls) == 5
    assert manifest["source_run_attempt"] == RUN_ATTEMPT
    assert all("--cert-identity" in call for call in verify_calls)
    assert all("--cert-oidc-issuer" in call for call in verify_calls)
    assert all("--format" in call and "json" in call for call in verify_calls)
    assert all("--source-ref" in call and "refs/heads/main" in call for call in verify_calls)
    assert all("--source-digest" in call and BASE_SHA in call for call in verify_calls)
    assert all("--deny-self-hosted-runners" in call for call in verify_calls)


def test_retry_admission_verifier_fails_closed_when_sigstore_verification_fails(
    tmp_path, monkeypatch
):
    import shutil

    import scripts.orca_failure_evidence_attestation as attestation

    evidence = _evidence_dir(tmp_path)

    def fake_run_gh(args, *, env, timeout=120):
        if args == ["--version"]:
            return "gh version 2.102.0 (2026-09-30)"
        if args[:2] == ["api", "repos/nonkun12/line-bot"]:
            return "123456789"
        if args[:2] == ["api", "repos/" + REPOSITORY + "/actions/runs/" + RUN_ID]:
            return json.dumps({
                "run_attempt": RUN_ATTEMPT, "head_sha": BASE_SHA, "status": "completed",
                "run_started_at": "2026-12-23T00:00:00Z",
                "updated_at": "2026-12-23T00:10:00Z",
            })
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
            source_run_attempt=RUN_ATTEMPT,
            task_id=TASK_ID,
            base_sha=BASE_SHA,
            lease_id=LEASE_ID,
            queue_evidence_sha256=QUEUE_DIGEST,
            gh_token="test-token",
        )



def test_attestation_json_rejects_prefix_or_wrong_signer_identity():
    from scripts.orca_failure_evidence_attestation import _verify_attestation_json

    payload = [{
        "verificationResult": {
            "signature": {"certificate": {
                "subjectAlternativeName": {"type": "URI", "value": (
                    "https://github.com/nonkun12/line-bot/"
                    ".github/workflows/orca-failure-evidence-attestor.yml-malicious@refs/heads/main"
                )},
                "issuer": "https://token.actions.githubusercontent.com",
                "sourceRepositoryURI": "https://github.com/nonkun12/line-bot",
                "sourceRepositoryIdentifier": "123456789",
                "sourceRepositoryDigest": BASE_SHA,
                "sourceRepositoryRef": "refs/heads/main",
            }},
            "statement": {"subject": [{
                "name": "minimal-autonomous-loop.jsonl",
                "digest": {"sha256": "a" * 64},
            }]},
        }
    }]
    with pytest.raises(FailureEvidenceAttestationError, match="certificate_or_subject_mismatch"):
        _verify_attestation_json(
            json.dumps(payload),
            expected_name="minimal-autonomous-loop.jsonl",
            expected_sha256="a" * 64,
            repository=REPOSITORY,
            repository_id="123456789",
            source_sha=BASE_SHA,
            source_run_started_at=datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc),
            source_run_completed_at=datetime(2026, 12, 23, 0, 10, tzinfo=timezone.utc),
        )


def test_attestation_json_rejects_wrong_subject_digest():
    from scripts.orca_failure_evidence_attestation import _verify_attestation_json

    payload = [{
        "verificationResult": {
            "signature": {"certificate": {
                "subjectAlternativeName": {"type": "URI", "value": (
                    "https://github.com/nonkun12/line-bot/"
                    ".github/workflows/orca-failure-evidence-attestor.yml@refs/heads/main"
                )},
                "issuer": "https://token.actions.githubusercontent.com",
                "sourceRepositoryURI": "https://github.com/nonkun12/line-bot",
                "sourceRepositoryIdentifier": "123456789",
                "sourceRepositoryDigest": BASE_SHA,
                "sourceRepositoryRef": "refs/heads/main",
            }},
            "statement": {"subject": [{
                "name": "minimal-autonomous-loop.jsonl",
                "digest": {"sha256": "b" * 64},
            }]},
        }
    }]
    with pytest.raises(FailureEvidenceAttestationError, match="certificate_or_subject_mismatch"):
        _verify_attestation_json(
            json.dumps(payload),
            expected_name="minimal-autonomous-loop.jsonl",
            expected_sha256="a" * 64,
            repository=REPOSITORY,
            repository_id="123456789",
            source_sha=BASE_SHA,
            source_run_started_at=datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc),
            source_run_completed_at=datetime(2026, 12, 23, 0, 10, tzinfo=timezone.utc),
        )


def test_retry_admission_verifier_rejects_vulnerable_gh_cli(tmp_path, monkeypatch):
    import scripts.orca_failure_evidence_attestation as attestation

    calls = []

    def fake_run_gh(args, *, env, timeout=120):
        calls.append(args)
        if args == ["--version"]:
            return "gh version 2.101.0 (2026-09-01)"
        raise AssertionError("artifact API must not run with vulnerable gh")

    monkeypatch.setattr(attestation, "_run_gh", fake_run_gh)
    with pytest.raises(FailureEvidenceAttestationError, match="gh_version_vulnerable"):
        attestation.verify_source_failure_attestation(
            repository=REPOSITORY,
            worker_run_id=WORKER_RUN_ID,
            source_run_attempt=RUN_ATTEMPT,
            task_id=TASK_ID,
            base_sha=BASE_SHA,
            lease_id=LEASE_ID,
            queue_evidence_sha256=QUEUE_DIGEST,
            gh_token="test-token",
        )
    assert calls == [["--version"]]



def test_attestation_json_rejects_wrong_repository_identity_or_source_revision():
    from scripts.orca_failure_evidence_attestation import _verify_attestation_json

    certificate = {
        "subjectAlternativeName": {"type": "URI", "value": (
            "https://github.com/nonkun12/line-bot/"
            ".github/workflows/orca-failure-evidence-attestor.yml@refs/heads/main"
        )},
        "issuer": "https://token.actions.githubusercontent.com",
        "sourceRepositoryURI": "https://github.com/nonkun12/line-bot",
        "sourceRepositoryIdentifier": "123456789",
        "sourceRepositoryDigest": BASE_SHA,
        "sourceRepositoryRef": "refs/heads/main",
    }
    payload = [{
        "verificationResult": {
            "signature": {"certificate": certificate},
            "statement": {"subject": [{
                "name": "minimal-autonomous-loop.jsonl",
                "digest": {"sha256": "a" * 64},
            }]},
        }
    }]
    for key, wrong_value in (
        ("sourceRepositoryIdentifier", "987654321"),
        ("sourceRepositoryDigest", "f" * 40),
    ):
        certificate[key] = wrong_value
        with pytest.raises(FailureEvidenceAttestationError, match="certificate_or_subject_mismatch"):
            _verify_attestation_json(
                json.dumps(payload),
                expected_name="minimal-autonomous-loop.jsonl",
                expected_sha256="a" * 64,
                repository=REPOSITORY,
                repository_id="123456789",
                source_sha=BASE_SHA,
                source_run_started_at=datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc),
                source_run_completed_at=datetime(2026, 12, 23, 0, 10, tzinfo=timezone.utc),
            )
        certificate[key] = "123456789" if key == "sourceRepositoryIdentifier" else BASE_SHA


def test_attestor_workflow_requires_actual_github_task_step_failure():
    workflow = Path(".github/workflows/orca-failure-evidence-attestor.yml").read_text(
        encoding="utf-8"
    )
    assert "actions/runs/$SOURCE_RUN_ID/jobs?per_page=100" in workflow
    assert 'job.get("name") == "minimal-loop"' in workflow
    assert 'step.get("name") == "Run one bounded autonomous task"' in workflow
    assert 'steps[0].get("conclusion") != "failure"' in workflow
    assert "SOURCE_TASK_STEP_NUMBER" in workflow
    assert 'handle.write("SOURCE_TASK_JOB_NAME=minimal-loop\\n")' in workflow
    assert 'handle.write("SOURCE_TASK_JOB_NAME=minimal-loop\\\\n")' not in workflow


def test_sigstore_verification_rejects_unpinned_gh_cli_version(monkeypatch):
    import scripts.orca_failure_evidence_attestation as attestation

    monkeypatch.setattr(
        attestation, "_run_gh",
        lambda args, *, env, timeout=120: "gh version 2.103.0" if args == ["--version"] else "",
    )
    attestation._require_hardened_gh_cli(env={"GH_TOKEN": "test-token"})


def test_gh_cli_rejects_unreviewed_major_version(monkeypatch):
    import scripts.orca_failure_evidence_attestation as attestation

    monkeypatch.setattr(
        attestation, "_run_gh",
        lambda args, *, env, timeout=120: "gh version 3.0.0" if args == ["--version"] else "",
    )
    with pytest.raises(
        FailureEvidenceAttestationError, match="failure_evidence_gh_version_major_unsupported"
    ):
        attestation._require_hardened_gh_cli(env={"GH_TOKEN": "test-token"})
