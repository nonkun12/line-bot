"""Verify child evidence archive contents and its exact GitHub Sigstore provenance."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable


class ChildEvidenceAttestationError(ValueError):
    """A child evidence archive is not bound to its actual successful run."""


_SIGNER = (
    "https://github.com/nonkun12/line-bot/"
    ".github/workflows/orca-independent-worker.yml@refs/heads/main"
)
_OIDC = "https://token.actions.githubusercontent.com"
_ALLOWED = {
    "manifest.json", "orca-child-worker-results.json",
    "orca-multi-lease-queue.json", "recovery-ai-state.json",
    "orca-budget-attestation.json", "minimal-autonomous-loop.jsonl",
}
_MAX_ARCHIVE = 30_000_000


def _extract_archive(path: Path) -> dict[str, bytes]:
    if not path.is_file() or path.stat().st_size > _MAX_ARCHIVE:
        raise ChildEvidenceAttestationError("child_evidence_archive_size_invalid")
    result: dict[str, bytes] = {}
    try:
        with tarfile.open(path, "r:gz") as archive:
            members = archive.getmembers()
            if not members or len(members) > len(_ALLOWED):
                raise ValueError
            total = 0
            for member in members:
                if (member.name not in _ALLOWED or member.name in result
                        or not member.isfile() or member.issym() or member.islnk()):
                    raise ValueError
                total += member.size
                if member.size < 0 or total > _MAX_ARCHIVE:
                    raise ValueError
                stream = archive.extractfile(member)
                if stream is None:
                    raise ValueError
                data = stream.read(member.size + 1)
                if len(data) != member.size:
                    raise ValueError
                result[member.name] = data
    except (OSError, tarfile.TarError, ValueError):
        raise ChildEvidenceAttestationError("child_evidence_archive_invalid") from None
    required = _ALLOWED - {"minimal-autonomous-loop.jsonl"}
    if not required.issubset(result):
        raise ChildEvidenceAttestationError("child_evidence_archive_incomplete")
    return result


def validate_child_evidence_archive(
    path: Path, *, repository: str, repository_id: int, child_run_id: str,
    child_run_attempt: int, child_sha: str, parent_run_id: str,
    correlation_id: str, slot: str,
) -> dict[str, Any]:
    if (not isinstance(repository, str) or not re.fullmatch(r"[^/]+/[^/]+", repository)
            or type(repository_id) is not int or repository_id <= 0
            or not isinstance(child_run_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", child_run_id)
            or type(child_run_attempt) is not int or child_run_attempt < 1
            or not isinstance(child_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", child_sha)
            or not isinstance(parent_run_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", parent_run_id)
            or not isinstance(correlation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", correlation_id)
            or slot not in {"1", "2", "3"}):
        raise ChildEvidenceAttestationError("child_evidence_expected_identity_invalid")
    files = _extract_archive(path)
    try:
        manifest = json.loads(files["manifest.json"])
        results = json.loads(files["orca-child-worker-results.json"])
        queue = json.loads(files["orca-multi-lease-queue.json"])
        recovery = json.loads(files["recovery-ai-state.json"])
        budget_attestation = json.loads(files["orca-budget-attestation.json"])
    except (UnicodeError, json.JSONDecodeError):
        raise ChildEvidenceAttestationError("child_evidence_json_invalid") from None
    expected = {
        "schema_version": 1, "repository": repository,
        "repository_id": repository_id, "child_run_id": int(child_run_id),
        "child_run_attempt": child_run_attempt,
        "workflow_path": ".github/workflows/orca-independent-worker.yml",
        "workflow_ref": _SIGNER.removeprefix("https://github.com/"),
        "event": "workflow_dispatch", "ref": "refs/heads/main",
        "head_sha": child_sha, "parent_run_id": int(parent_run_id),
        "correlation_id": correlation_id, "slot": slot,
    }
    if not isinstance(manifest, dict) or any(manifest.get(k) != v for k, v in expected.items()):
        raise ChildEvidenceAttestationError("child_evidence_manifest_binding_mismatch")
    from scripts.orca_budget_attestation import validate_attestation
    try:
        validate_attestation(
            budget_attestation, repository=repository, run_id=child_run_id,
            run_attempt=str(child_run_attempt), base_sha=child_sha,
        )
    except ValueError:
        raise ChildEvidenceAttestationError("child_budget_attestation_invalid") from None
    subjects = manifest.get("subjects")
    if not isinstance(subjects, dict) or set(subjects) != set(files) - {"manifest.json"}:
        raise ChildEvidenceAttestationError("child_evidence_subject_set_mismatch")
    for name, data in files.items():
        if name != "manifest.json" and subjects.get(name) != hashlib.sha256(data).hexdigest():
            raise ChildEvidenceAttestationError("child_evidence_subject_digest_mismatch")
    if (not isinstance(results, dict)
            or results.get("status") != "FINISHED_WITH_ISOLATED_RESULTS"
            or results.get("claimed") != 1
            or not isinstance(results.get("workers"), dict)
            or len(results["workers"]) != 1):
        raise ChildEvidenceAttestationError("child_evidence_worker_result_invalid")
    task_id, worker = next(iter(results["workers"].items()))
    if not isinstance(task_id, str) or not isinstance(worker, dict):
        raise ChildEvidenceAttestationError("child_evidence_worker_row_invalid")
    lease_id = worker.get("lease_id")
    if not isinstance(lease_id, str) or not re.fullmatch(r"[0-9a-f]{64}", lease_id):
        raise ChildEvidenceAttestationError("child_evidence_lease_invalid")
    if worker.get("status") not in {"REVIEW_PENDING", "FAILED"}:
        raise ChildEvidenceAttestationError("child_evidence_worker_not_terminal")
    worker_result = worker.get("worker_result")
    worker_receipt = worker.get("worker_receipt")
    if worker.get("status") == "FAILED":
        if (not isinstance(worker_result, dict)
                or worker_result.get("task_id") != task_id
                or worker_result.get("status") not in {"FAIL", "TIMEOUT"}
                or not isinstance(worker_receipt, dict)):
            raise ChildEvidenceAttestationError("child_evidence_failure_receipt_invalid")
        lease = worker_result.get("orca_lease")
        if (not isinstance(lease, dict) or lease.get("lease_id") != lease_id
                or lease.get("run_id") != child_run_id
                or worker_receipt.get("task_id") != task_id
                or worker_receipt.get("base_sha") != child_sha):
            raise ChildEvidenceAttestationError("child_evidence_failure_lease_mismatch")
        receipt_digest = hashlib.sha256(json.dumps(
            worker_receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
    else:
        if not isinstance(worker_receipt, dict):
            raise ChildEvidenceAttestationError("child_evidence_success_receipt_missing")
        receipt_digest = hashlib.sha256(json.dumps(
            worker_receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        if worker.get("evidence_sha256") != receipt_digest:
            raise ChildEvidenceAttestationError("child_evidence_success_digest_mismatch")
    receipts = queue.get("results") if isinstance(queue, dict) else None
    if not isinstance(receipts, list):
        raise ChildEvidenceAttestationError("child_evidence_queue_invalid")
    status = "completed" if worker["status"] == "REVIEW_PENDING" else "failed"
    matches = [
        row for row in receipts if isinstance(row, dict)
        and row.get("task_id") == task_id and row.get("lease_id") == lease_id
        and row.get("run_id") == child_run_id and row.get("base_sha") == child_sha
        and row.get("status") == status
    ]
    if len(matches) != 1:
        raise ChildEvidenceAttestationError("child_evidence_queue_receipt_mismatch")
    if worker["status"] == "REVIEW_PENDING" and matches[0].get("evidence_sha256") != receipt_digest:
        raise ChildEvidenceAttestationError("child_evidence_success_digest_mismatch")
    if (not isinstance(recovery, dict) or recovery.get("schema_version") != 1
            or not isinstance(recovery.get("tasks"), dict) or "checkpoint" not in recovery):
        raise ChildEvidenceAttestationError("child_evidence_recovery_snapshot_invalid")
    if worker["status"] == "FAILED":
        record = recovery["tasks"].get(task_id)
        if not isinstance(record, dict):
            raise ChildEvidenceAttestationError("child_evidence_recovery_record_missing")
        if (matches[0].get("evidence_sha256") != receipt_digest
                or worker_result.get("orca_lease", {}).get("run_id") != child_run_id):
            raise ChildEvidenceAttestationError("child_evidence_failure_digest_mismatch")
    return {
        "manifest": manifest, "task_id": task_id, "lease_id": lease_id,
        "worker_status": worker["status"], "queue_receipt": matches[0],
        "worker_row": worker, "worker_result": worker_result,
        "worker_receipt": worker_receipt, "recovery_ai_state": recovery,
    }


def _run_gh(args: list[str], *, env: dict[str, str], runner: Callable) -> str:
    try:
        result = runner(
            ["gh", *args], capture_output=True, text=True, check=False, timeout=180, env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ChildEvidenceAttestationError("child_evidence_gh_unavailable") from None
    if result.returncode:
        raise ChildEvidenceAttestationError("child_evidence_sigstore_verification_failed")
    return result.stdout


def verify_child_evidence_attestation(
    path: Path, *, repository: str, repository_id: int, child_run_id: str,
    child_run_attempt: int, child_sha: str, parent_run_id: str,
    correlation_id: str, slot: str, started_at: str, completed_at: str,
    token: str, runner: Callable = subprocess.run,
) -> dict[str, Any]:
    """Verify the archive bytes with gh and bind its manifest to the API run."""
    validated = validate_child_evidence_archive(
        path, repository=repository, repository_id=repository_id,
        child_run_id=child_run_id, child_run_attempt=child_run_attempt,
        child_sha=child_sha, parent_run_id=parent_run_id,
        correlation_id=correlation_id, slot=slot,
    )
    env = dict(__import__("os").environ)
    env["GH_TOKEN"] = token
    output = _run_gh([
        "attestation", "verify", str(path), "--repo", repository,
        "--cert-identity", _SIGNER, "--cert-oidc-issuer", _OIDC,
        "--source-ref", "refs/heads/main", "--source-digest", child_sha,
        "--deny-self-hosted-runners", "--format", "json",
    ], env=env, runner=runner)
    try:
        entries = json.loads(output)
        started = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        completed = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
    except (ValueError, AttributeError, TypeError):
        raise ChildEvidenceAttestationError("child_evidence_attestation_output_invalid") from None
    if (not isinstance(entries, list) or started.tzinfo is None or completed.tzinfo is None
            or completed < started):
        raise ChildEvidenceAttestationError("child_evidence_attestation_output_invalid")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    valid = 0
    for entry in entries:
        result = entry.get("verificationResult") if isinstance(entry, dict) else None
        if not isinstance(result, dict):
            continue
        signature = result.get("signature")
        cert = signature.get("certificate") if isinstance(signature, dict) else None
        statement = result.get("statement")
        if not isinstance(cert, dict) or not isinstance(statement, dict):
            continue
        san = cert.get("subjectAlternativeName")
        san = san.get("value") if isinstance(san, dict) else san
        if (san != _SIGNER or cert.get("issuer") != _OIDC
                or cert.get("sourceRepositoryURI") != f"https://github.com/{repository}"
                or cert.get("sourceRepositoryIdentifier") != str(repository_id)
                or cert.get("sourceRepositoryDigest") != child_sha
                or cert.get("sourceRepositoryRef") != "refs/heads/main"):
            continue
        timestamps = result.get("verifiedTimestamps")
        if not isinstance(timestamps, list):
            continue
        tlog_ok = False
        for item in timestamps:
            if not isinstance(item, dict) or item.get("type") != "Tlog":
                continue
            raw = item.get("timestamp")
            if not isinstance(raw, str):
                continue
            try:
                when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                continue
            if when.tzinfo and started - timedelta(minutes=5) <= when <= completed + timedelta(minutes=5):
                tlog_ok = True
                break
        subjects = statement.get("subject")
        if not isinstance(subjects, list):
            continue
        subject_matches = [
            row for row in subjects if isinstance(row, dict)
            and row.get("name") == path.name
            and isinstance(row.get("digest"), dict)
            and row["digest"].get("sha256") == digest
        ]
        if tlog_ok and len(subject_matches) == 1:
            valid += 1
    if valid != 1:
        raise ChildEvidenceAttestationError("child_evidence_attestation_signer_or_subject_mismatch")
    return validated
