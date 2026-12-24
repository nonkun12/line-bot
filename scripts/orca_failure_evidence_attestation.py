"""Verify GitHub OIDC/Sigstore provenance for the exact Orca failure evidence."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

_EVIDENCE_FILES = (
    "minimal-autonomous-loop.jsonl",
    "recovery-ai-state.json",
    "recovery-ai-state-readback.json",
    "orca-multi-lease-queue.json",
)
_MANIFEST = "orca-failure-evidence-manifest.json"
_SIGNER = "nonkun12/line-bot/.github/workflows/orca-failure-evidence-attestor.yml"


class FailureEvidenceAttestationError(ValueError):
    """The original failure evidence lacks trusted workflow provenance."""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise FailureEvidenceAttestationError("failure_evidence_json_invalid") from None
    if not isinstance(value, dict):
        raise FailureEvidenceAttestationError("failure_evidence_json_root_invalid")
    return value


def validate_evidence_directory(
    root: Path, *, repository: str, source_run_id: str, source_run_attempt: int,
    source_run_sha: str, task_id: str, worker_run_id: str, lease_id: str,
    queue_evidence_sha256: str,
) -> dict[str, Any]:
    """Validate manifest hashes and bind one exact failed task to its queue receipt."""
    manifest = _read_json(root / _MANIFEST)
    expected_manifest = {
        "schema_version": 1,
        "source_repository": repository,
        "source_run_id": int(source_run_id),
        "source_run_attempt": source_run_attempt,
        "source_run_name": "Distributed Autonomous Development Loop",
        "source_workflow_id": 369890295,
        "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
        "source_run_branch": "main",
        "source_run_sha": source_run_sha,
        "source_task_job_name": "minimal-loop",
        "source_task_step_name": "Run one bounded autonomous task",
        "source_task_step_conclusion": "failure",
    }
    for key, expected in expected_manifest.items():
        if manifest.get(key) != expected:
            raise FailureEvidenceAttestationError("failure_evidence_manifest_binding_mismatch")
    step_number = manifest.get("source_task_step_number")
    if type(step_number) is not int or step_number <= 0:
        raise FailureEvidenceAttestationError("failure_evidence_task_step_number_invalid")
    task_ids = manifest.get("task_ids")
    if (not isinstance(task_ids, list) or not task_ids
            or any(not isinstance(value, str) or not value for value in task_ids)
            or len(task_ids) != len(set(task_ids)) or task_id not in task_ids):
        raise FailureEvidenceAttestationError("failure_evidence_task_not_in_manifest")

    subjects = manifest.get("subjects")
    if not isinstance(subjects, dict) or set(subjects) != set(_EVIDENCE_FILES):
        raise FailureEvidenceAttestationError("failure_evidence_subject_manifest_invalid")
    for name in _EVIDENCE_FILES:
        path = root / name
        if not path.is_file():
            raise FailureEvidenceAttestationError("failure_evidence_subject_missing")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if subjects.get(name) != digest:
            raise FailureEvidenceAttestationError("failure_evidence_subject_digest_mismatch")

    rows = []
    try:
        rows = [
            json.loads(line)
            for line in (root / "minimal-autonomous-loop.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise FailureEvidenceAttestationError("failure_evidence_results_invalid") from None
    matching_rows = [
        row for row in rows
        if isinstance(row, dict) and row.get("task_id") == task_id
        and row.get("status") in {"FAIL", "TIMEOUT"}
    ]
    if len(matching_rows) != 1:
        raise FailureEvidenceAttestationError("failure_evidence_task_result_ambiguous")
    row = matching_rows[0]
    if row.get("base_sha") != source_run_sha:
        raise FailureEvidenceAttestationError("failure_evidence_source_sha_mismatch")
    lease = row.get("orca_lease")
    if (not isinstance(lease, dict) or lease.get("lease_id") != lease_id
            or lease.get("run_id") != worker_run_id):
        raise FailureEvidenceAttestationError("failure_evidence_lease_binding_mismatch")
    # Current Orca queue receipts store the actual numeric GitHub Actions child
    # run ID. Keep accepting the legacy parent:slot form only for old evidence;
    # both forms remain bound exactly to the task row, queue receipt and ledger.
    if not (
        re.fullmatch(r"[1-9][0-9]{0,19}", worker_run_id)
        and worker_run_id != source_run_id
    ) and not re.fullmatch(re.escape(source_run_id) + r":[1-3]", worker_run_id):
        raise FailureEvidenceAttestationError("failure_evidence_run_id_mismatch")

    queue = _read_json(root / "orca-multi-lease-queue.json")
    queue_results = queue.get("results")
    if not isinstance(queue_results, list):
        raise FailureEvidenceAttestationError("failure_evidence_queue_results_invalid")
    receipts = [
        receipt for receipt in queue_results
        if isinstance(receipt, dict) and receipt.get("task_id") == task_id
        and receipt.get("status") == "failed" and receipt.get("lease_id") == lease_id
        and receipt.get("run_id") == worker_run_id and receipt.get("base_sha") == source_run_sha
        and receipt.get("evidence_sha256") == queue_evidence_sha256
    ]
    if (not isinstance(queue_evidence_sha256, str)
            or len(receipts) != 1 or not re.fullmatch(r"[0-9a-f]{64}", queue_evidence_sha256)):
        raise FailureEvidenceAttestationError("failure_evidence_queue_receipt_mismatch")

    durable = _read_json(root / "recovery-ai-state-readback.json")
    recovery = durable.get("recovery_ai")
    if not isinstance(recovery, dict):
        recovery = durable
    tasks = recovery.get("tasks") if isinstance(recovery, dict) else None
    record = tasks.get(task_id) if isinstance(tasks, dict) else None
    if not isinstance(record, dict):
        raise FailureEvidenceAttestationError("failure_evidence_durable_recovery_record_missing")
    binding = record.get("source_failure_evidence")
    if (not isinstance(binding, dict) or binding.get("lease_id") != lease_id
            or binding.get("run_id") != worker_run_id
            or binding.get("queue_evidence_sha256") != queue_evidence_sha256):
        raise FailureEvidenceAttestationError("failure_evidence_durable_recovery_binding_mismatch")
    return manifest


def _run_gh(args: list[str], *, env: dict[str, str], timeout: int = 120) -> str:
    try:
        result = subprocess.run(
            ["gh", *args], capture_output=True, text=True, check=False,
            timeout=timeout, env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise FailureEvidenceAttestationError("failure_evidence_gh_unavailable") from None
    if result.returncode:
        raise FailureEvidenceAttestationError("failure_evidence_attestation_verification_failed")
    return result.stdout


_MINIMUM_GH_VERSION = (2, 102, 0)
_SUPPORTED_GH_MAJOR = 2
_SIGNER_CERT_IDENTITY = (
    "https://github.com/nonkun12/line-bot/"
    ".github/workflows/orca-failure-evidence-attestor.yml@refs/heads/main"
)
_OIDC_ISSUER = "https://token.actions.githubusercontent.com"


def _require_hardened_gh_cli(*, env: dict[str, str]) -> None:
    output = _run_gh(["--version"], env=env)
    match = re.search(r"gh version (\d+)\.(\d+)\.(\d+)", output)
    if not match:
        raise FailureEvidenceAttestationError("failure_evidence_gh_version_unparseable")
    version = tuple(int(part) for part in match.groups())
    if version < _MINIMUM_GH_VERSION:
        raise FailureEvidenceAttestationError("failure_evidence_gh_version_vulnerable")
    # gh 2.x is semver-compatible for the attestation CLI contract used here.
    # Major-version changes require an explicit security review and pin update.
    if version[0] != _SUPPORTED_GH_MAJOR:
        raise FailureEvidenceAttestationError("failure_evidence_gh_version_major_unsupported")


def _verify_attestation_json(
    output: str, *, expected_name: str, expected_sha256: str,
    repository: str, repository_id: str, source_sha: str,
    source_run_started_at: datetime, source_run_completed_at: datetime,
    signer_identity: str = _SIGNER_CERT_IDENTITY,
) -> None:
    try:
        entries = json.loads(output)
    except json.JSONDecodeError:
        raise FailureEvidenceAttestationError("failure_evidence_attestation_json_invalid") from None
    if not isinstance(entries, list) or not entries:
        raise FailureEvidenceAttestationError("failure_evidence_attestation_result_empty")
    valid = 0
    expected_repository_url = f"https://github.com/{repository}"
    for entry in entries:
        result = entry.get("verificationResult") if isinstance(entry, dict) else None
        if not isinstance(result, dict):
            continue
        signature = result.get("signature")
        certificate = signature.get("certificate") if isinstance(signature, dict) else None
        statement = result.get("statement")
        if not isinstance(certificate, dict) or not isinstance(statement, dict):
            continue
        timestamps = result.get("verifiedTimestamps")
        if not isinstance(timestamps, list):
            continue
        lower = source_run_started_at - timedelta(minutes=5)
        upper = source_run_completed_at + timedelta(minutes=5)
        valid_tlog_time = False
        for witnessed in timestamps:
            if not isinstance(witnessed, dict) or witnessed.get("type") != "Tlog":
                continue
            raw_timestamp = witnessed.get("timestamp")
            if not isinstance(raw_timestamp, str):
                continue
            try:
                witnessed_at = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
            except ValueError:
                continue
            if witnessed_at.tzinfo is None:
                continue
            if lower <= witnessed_at.astimezone(timezone.utc) <= upper:
                valid_tlog_time = True
                break
        if not valid_tlog_time:
            continue
        # These certificate fields are populated from GitHub's signed OIDC token.
        san = certificate.get("subjectAlternativeName")
        san_value = san.get("value") if isinstance(san, dict) else san
        if san_value != signer_identity:
            continue
        if certificate.get("issuer") != _OIDC_ISSUER:
            continue
        if certificate.get("sourceRepositoryURI") != expected_repository_url:
            continue
        if certificate.get("sourceRepositoryIdentifier") != repository_id:
            continue
        if certificate.get("sourceRepositoryDigest") != source_sha:
            continue
        if certificate.get("sourceRepositoryRef") != "refs/heads/main":
            continue
        subjects = statement.get("subject")
        if not isinstance(subjects, list):
            continue
        matches = [
            subject for subject in subjects
            if isinstance(subject, dict)
            and subject.get("name") == expected_name
            and isinstance(subject.get("digest"), dict)
            and subject["digest"].get("sha256") == expected_sha256
        ]
        if len(matches) == 1:
            valid += 1
    if valid != 1:
        raise FailureEvidenceAttestationError("failure_evidence_attestation_certificate_or_subject_mismatch")


def verify_source_three_worker_failure_attestation(
    *, repository: str, source_run_id: str, source_run_attempt: int,
    source_run_sha: str, worker_run_id: str, task_id: str, base_sha: str,
    lease_id: str, queue_evidence_sha256: str, gh_token: str,
) -> dict[str, Any]:
    """Verify a child failure against its parent batch, child API identity and attestor provenance."""
    if (not re.fullmatch(r"[1-9][0-9]{0,19}", source_run_id)
            or type(source_run_attempt) is not int or source_run_attempt < 1
            or not re.fullmatch(r"[0-9a-f]{40}", source_run_sha)
            or not re.fullmatch(r"[1-9][0-9]{0,19}", worker_run_id)
            or not task_id or not re.fullmatch(r"[0-9a-f]{64}", lease_id)
            or not re.fullmatch(r"[0-9a-f]{64}", queue_evidence_sha256)
            or base_sha != source_run_sha or not gh_token):
        raise FailureEvidenceAttestationError("three_worker_retry_source_identity_invalid")

    env = dict(os.environ)
    env["GH_TOKEN"] = gh_token
    _require_hardened_gh_cli(env=env)

    def gh_json(endpoint: str) -> dict[str, Any]:
        try:
            value = json.loads(_run_gh(["api", endpoint], env=env))
        except json.JSONDecodeError:
            raise FailureEvidenceAttestationError("three_worker_retry_api_json_invalid") from None
        if not isinstance(value, dict):
            raise FailureEvidenceAttestationError("three_worker_retry_api_shape_invalid")
        return value

    parent = gh_json(f"repos/{repository}/actions/runs/{source_run_id}")
    if (str(parent.get("id")) != source_run_id
            or parent.get("run_attempt") != source_run_attempt
            or parent.get("name") != "Orca Three-Worker Goal Runtime"
            or parent.get("path") != ".github/workflows/orca-three-worker-goal-runtime.yml"
            or parent.get("event") != "workflow_dispatch"
            or parent.get("head_branch") != "main"
            or parent.get("head_sha") != source_run_sha
            or parent.get("status") != "completed" or parent.get("conclusion") != "success"
            or not isinstance(parent.get("repository"), dict)
            or parent["repository"].get("full_name") != repository):
        raise FailureEvidenceAttestationError("three_worker_retry_parent_run_mismatch")
    parent_started = parent.get("run_started_at")
    parent_completed = parent.get("updated_at")
    if not isinstance(parent_started, str) or not isinstance(parent_completed, str):
        raise FailureEvidenceAttestationError("three_worker_retry_parent_time_missing")

    attestor_title = (
        f"Orca three-worker evidence attestor parent={source_run_id} "
        f"attempt={source_run_attempt}"
    )
    runs_payload = gh_json(
        f"repos/{repository}/actions/runs?branch=main&event=workflow_run&per_page=100"
    )
    runs = runs_payload.get("workflow_runs")
    matches = [
        row for row in runs if isinstance(row, dict)
        and row.get("display_title") == attestor_title
    ] if isinstance(runs, list) else []
    if len(matches) != 1:
        raise FailureEvidenceAttestationError("three_worker_retry_attestor_run_missing_or_ambiguous")
    attestor = matches[0]
    if (attestor.get("path") != ".github/workflows/orca-three-worker-failure-attestor.yml"
            or attestor.get("event") != "workflow_run"
            or attestor.get("head_branch") != "main"
            or attestor.get("status") != "completed" or attestor.get("conclusion") != "success"
            or not isinstance(attestor.get("head_sha"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", attestor["head_sha"])
            or not isinstance(attestor.get("repository"), dict)
            or attestor["repository"].get("full_name") != repository):
        raise FailureEvidenceAttestationError("three_worker_retry_attestor_run_mismatch")
    attestor_started = attestor.get("run_started_at")
    attestor_completed = attestor.get("updated_at")
    if not isinstance(attestor_started, str) or not isinstance(attestor_completed, str):
        raise FailureEvidenceAttestationError("three_worker_retry_attestor_time_missing")

    repo_info = gh_json(f"repos/{repository}")
    repository_id = repo_info.get("id")
    if type(repository_id) is not int or repository_id <= 0:
        raise FailureEvidenceAttestationError("three_worker_retry_repository_id_invalid")

    from scripts.orca_three_worker_failure_evidence import validate_three_worker_bundle

    artifact_name = f"orca-three-worker-evidence-{source_run_id}-{source_run_attempt}"
    with tempfile.TemporaryDirectory(prefix="orca-three-worker-retry-evidence-") as temp:
        root = Path(temp)
        _run_gh([
            "run", "download", source_run_id, "--repo", repository,
            "--name", artifact_name, "--dir", str(root),
        ], env=env)
        try:
            manifest = validate_three_worker_bundle(
                root, repository=repository, source_run_id=source_run_id,
                source_run_attempt=source_run_attempt, source_run_sha=source_run_sha,
                source_run_started_at=parent_started, source_run_observed_at=parent_completed,
            )
        except (ValueError, OSError):
            raise FailureEvidenceAttestationError("three_worker_retry_bundle_invalid") from None
        if manifest.get("worker_run_ids_by_task", {}).get(task_id) != worker_run_id:
            raise FailureEvidenceAttestationError("three_worker_retry_task_run_binding_mismatch")
        if (manifest.get("worker_run_attempts_by_task", {}).get(task_id) is None
                or task_id not in manifest.get("task_ids", [])):
            raise FailureEvidenceAttestationError("three_worker_retry_task_attempt_missing")

        queue = _read_json(root / "orca-multi-lease-queue.json")
        receipts = [
            row for row in queue.get("results", []) if isinstance(row, dict)
            and row.get("task_id") == task_id and row.get("status") == "failed"
            and row.get("run_id") == worker_run_id and row.get("lease_id") == lease_id
            and row.get("base_sha") == source_run_sha
            and row.get("evidence_sha256") == queue_evidence_sha256
        ]
        if len(receipts) != 1:
            raise FailureEvidenceAttestationError("three_worker_retry_queue_receipt_mismatch")
        durable = _read_json(root / "recovery-ai-state-readback.json")
        recovery = durable.get("recovery_ai")
        record = recovery.get("tasks", {}).get(task_id) if isinstance(recovery, dict) else None
        binding = record.get("source_failure_evidence") if isinstance(record, dict) else None
        if (not isinstance(binding, dict) or binding.get("run_id") != worker_run_id
                or binding.get("lease_id") != lease_id
                or binding.get("queue_evidence_sha256") != queue_evidence_sha256):
            raise FailureEvidenceAttestationError("three_worker_retry_recovery_binding_mismatch")

        signer = (
            f"https://github.com/{repository}/"
            ".github/workflows/orca-three-worker-failure-attestor.yml@refs/heads/main"
        )
        try:
            started_at = datetime.fromisoformat(attestor_started.replace("Z", "+00:00"))
            completed_at = datetime.fromisoformat(attestor_completed.replace("Z", "+00:00"))
        except ValueError:
            raise FailureEvidenceAttestationError("three_worker_retry_attestor_time_invalid") from None
        if (started_at.tzinfo is None or completed_at.tzinfo is None
                or completed_at < started_at):
            raise FailureEvidenceAttestationError("three_worker_retry_attestor_time_invalid")

        subjects = (
            "orca-multi-lease-results.json", "orca-multi-lease-queue.json",
            "recovery-ai-state.json", "recovery-ai-state-readback.json",
            "orca-three-worker-failure-evidence-manifest.json",
        )
        for name in subjects:
            subject_path = root / name
            digest = hashlib.sha256(subject_path.read_bytes()).hexdigest()
            output = _run_gh([
                "attestation", "verify", str(subject_path), "--repo", repository,
                "--cert-identity", signer, "--cert-oidc-issuer", _OIDC_ISSUER,
                "--source-ref", "refs/heads/main", "--source-digest", attestor["head_sha"],
                "--deny-self-hosted-runners", "--format", "json",
            ], env=env)
            _verify_attestation_json(
                output, expected_name=name, expected_sha256=digest,
                repository=repository, repository_id=str(repository_id),
                source_sha=attestor["head_sha"], source_run_started_at=started_at,
                source_run_completed_at=completed_at, signer_identity=signer,
            )
        return manifest


def verify_source_failure_attestation(
    *, repository: str, worker_run_id: str, source_run_attempt: int, task_id: str, base_sha: str,
    lease_id: str, queue_evidence_sha256: str, gh_token: str | None = None,
) -> dict[str, Any]:
    """Verify exact artifact bytes and their trusted GitHub OIDC attestation provenance."""
    if (not re.fullmatch(r"[0-9]+:[0-9]+", worker_run_id)
            or type(source_run_attempt) is not int or source_run_attempt < 1):
        raise FailureEvidenceAttestationError("failure_evidence_worker_run_id_invalid")
    source_run_id = worker_run_id.split(":", 1)[0]
    if not re.fullmatch(r"[0-9a-f]{40}", base_sha):
        raise FailureEvidenceAttestationError("failure_evidence_base_sha_invalid")
    token = gh_token or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise FailureEvidenceAttestationError("failure_evidence_github_token_missing")
    env = dict(os.environ)
    env["GH_TOKEN"] = token
    _require_hardened_gh_cli(env=env)
    repository_id = _run_gh(
        ["api", f"repos/{repository}", "--jq", ".id"], env=env
    ).strip()
    if not re.fullmatch(r"[0-9]+", repository_id):
        raise FailureEvidenceAttestationError("failure_evidence_repository_id_invalid")
    try:
        source_run = json.loads(_run_gh(
            ["api", f"repos/{repository}/actions/runs/{source_run_id}"], env=env
        ))
        if (source_run.get("run_attempt") != source_run_attempt
                or source_run.get("head_sha") != base_sha
                or source_run.get("status") != "completed"):
            raise ValueError("source run identity mismatch")
        source_run_started_at = datetime.fromisoformat(
            source_run["run_started_at"].replace("Z", "+00:00")
        ).astimezone(timezone.utc)
        source_run_completed_at = datetime.fromisoformat(
            source_run["updated_at"].replace("Z", "+00:00")
        ).astimezone(timezone.utc)
        if source_run_completed_at < source_run_started_at:
            raise ValueError("source run time range invalid")
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        raise FailureEvidenceAttestationError("failure_evidence_source_run_time_invalid") from None

    names = _run_gh([
        "api", "--paginate",
        f"repos/{repository}/actions/runs/{source_run_id}/artifacts",
        "--jq", '.artifacts[] | select(.expired == false) | .name',
    ], env=env).splitlines()
    prefix = f"minimal-autonomous-loop-{source_run_id}-"
    candidates = sorted(
        name for name in names
        if name.startswith(prefix) and name[len(prefix):] == str(source_run_attempt)
    )
    if not candidates:
        raise FailureEvidenceAttestationError("failure_evidence_artifact_not_found")

    verified: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="orca-failure-attestation-") as temp:
        for artifact_name in candidates:
            attempt = int(artifact_name[len(prefix):])
            root = Path(temp) / str(attempt)
            root.mkdir(parents=True, exist_ok=True)
            try:
                _run_gh([
                    "run", "download", source_run_id, "--repo", repository,
                    "--name", artifact_name, "--dir", str(root),
                ], env=env)
                manifest = validate_evidence_directory(
                    root, repository=repository, source_run_id=source_run_id,
                    source_run_attempt=attempt, source_run_sha=base_sha,
                    task_id=task_id, worker_run_id=worker_run_id, lease_id=lease_id,
                    queue_evidence_sha256=queue_evidence_sha256,
                )
                for name in (*_EVIDENCE_FILES, _MANIFEST):
                    digest = hashlib.sha256((root / name).read_bytes()).hexdigest()
                    output = _run_gh([
                        "attestation", "verify", str(root / name),
                        "--repo", repository,
                        "--cert-identity", _SIGNER_CERT_IDENTITY,
                        "--cert-oidc-issuer", _OIDC_ISSUER,
                        "--source-ref", "refs/heads/main",
                        "--source-digest", base_sha,
                        "--deny-self-hosted-runners", "--format", "json",
                    ], env=env)
                    _verify_attestation_json(
                        output, expected_name=name, expected_sha256=digest,
                        repository=repository, repository_id=repository_id,
                        source_sha=base_sha,
                        source_run_started_at=source_run_started_at,
                        source_run_completed_at=source_run_completed_at,
                    )
                verified.append(manifest)
            except FailureEvidenceAttestationError:
                continue
    if len(verified) != 1:
        raise FailureEvidenceAttestationError("failure_evidence_attestation_missing_or_ambiguous")
    return verified[0]
