"""Verify and atomically consume one signed Recovery Retry Admission.

This stage only consumes the nonce/approval into the multi-lease queue and
returns CONSUMED_FOR_REVIEW. It never starts a retry, repairs code, clears
HOLD, applies patches, merges, or deploys.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from io import BytesIO
from typing import Any

from scripts.orca_github_multi_lease_store import GitHubMultiLeaseStateStore
from scripts.orca_multi_lease_queue import validate_state
from scripts.orca_multi_lease_retry_admission import (
    AtomicRetryAdmissionError,
    consume_retry_admission_atomically,
)
from scripts.orca_state_branch_guard import require_protected_branch

WORKFLOW_PATH = ".github/workflows/distributed-autonomous-loop.yml"
ARTIFACT_PREFIX = "minimal-autonomous-loop-"
DURABLE_STATE_PATH = ".autonomous-loop-state.json"
DURABLE_STATE_BRANCH = "autonomous-loop-state"
MAX_ARTIFACT_BYTES = 100 * 1024 * 1024
_REQUIRED_MEMBERS = {"orca-multi-lease-queue.json", "recovery-ai-state-readback.json"}


class RecoveryRetryConsumerError(ValueError):
    """Signed recovery evidence is missing, stale, mismatched, or untrusted."""


def _json_bytes(raw: bytes, reason: str) -> dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise RecoveryRetryConsumerError(reason) from None
    if not isinstance(value, dict):
        raise RecoveryRetryConsumerError(reason)
    return value


def _archive_members(raw: bytes) -> dict[str, bytes]:
    try:
        archive = zipfile.ZipFile(BytesIO(raw))
    except (OSError, zipfile.BadZipFile):
        raise RecoveryRetryConsumerError("source_artifact_zip_invalid") from None
    found: dict[str, bytes] = {}
    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = info.filename.rsplit("/", 1)[-1]
            if name not in _REQUIRED_MEMBERS:
                continue
            if name in found or info.file_size > 20_000_000:
                raise RecoveryRetryConsumerError("source_artifact_member_ambiguous_or_oversized")
            found[name] = archive.read(info)
    if set(found) != _REQUIRED_MEMBERS:
        raise RecoveryRetryConsumerError("source_artifact_evidence_incomplete")
    return found


def _validate_run(run: dict, workflow: dict, *, repository: str, run_id: str,
                  attempt: int, source_sha: str) -> None:
    head_repository = run.get("head_repository")
    run_path = run.get("path")
    if (
        run.get("workflow_id") != workflow.get("id")
        or not isinstance(run_path, str)
        or not (run_path == WORKFLOW_PATH or run_path.startswith(WORKFLOW_PATH + "@"))
        or run.get("head_branch") != "main"
        or not isinstance(head_repository, dict)
        or head_repository.get("full_name") != repository
        or run.get("head_sha") != source_sha
        or run.get("status") != "completed"
        or run.get("conclusion") != "failure"
        or run.get("run_attempt") != attempt
        or str(run.get("id")) != run_id
    ):
        raise RecoveryRetryConsumerError("source_run_identity_or_failure_state_invalid")


def _validate_artifact_metadata(artifact: dict, *, repository: str, run_id: str,
                                attempt: int, source_sha: str) -> str:
    expected_name = f"{ARTIFACT_PREFIX}{run_id}-{attempt}"
    workflow_run = artifact.get("workflow_run")
    if (
        artifact.get("name") != expected_name
        or artifact.get("expired") is not False
        or type(artifact.get("size_in_bytes")) is not int
        or not 1 <= artifact["size_in_bytes"] <= MAX_ARTIFACT_BYTES
        or not isinstance(workflow_run, dict)
        or str(workflow_run.get("id")) != run_id
        or workflow_run.get("head_sha") != source_sha
        or workflow_run.get("head_branch") != "main"
    ):
        raise RecoveryRetryConsumerError("source_artifact_metadata_mismatch")
    digest = artifact.get("digest")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise RecoveryRetryConsumerError("source_artifact_digest_unavailable")
    return digest.split(":", 1)[1]


def verify_and_consume_for_review(
    *,
    repository: str,
    source_run_id: str,
    source_run_attempt: int,
    source_sha: str,
    source_run: dict,
    workflow: dict,
    artifact_metadata: dict,
    artifact_zip_bytes: bytes,
    current_durable_state_bytes: bytes,
    admission: dict | None,
    public_keys: dict[str, str],
    store: Any,
    task_id_override: str | None = None,
    lease_id_override: str | None = None,
    prepare_only: bool = False,
    now=None,
) -> dict[str, Any]:
    """Verify source run/artifact/HOLD, then consume nonce with queue CAS."""
    try:
        _validate_run(
            source_run, workflow, repository=repository, run_id=source_run_id,
            attempt=source_run_attempt, source_sha=source_sha,
        )
        artifact_digest = _validate_artifact_metadata(
            artifact_metadata, repository=repository, run_id=source_run_id,
            attempt=source_run_attempt, source_sha=source_sha,
        )
        actual_artifact_digest = hashlib.sha256(artifact_zip_bytes).hexdigest()
        if actual_artifact_digest != artifact_digest:
            raise RecoveryRetryConsumerError("source_artifact_bytes_digest_mismatch")
        if len(artifact_zip_bytes) > MAX_ARTIFACT_BYTES:
            raise RecoveryRetryConsumerError("source_artifact_too_large")

        members = _archive_members(artifact_zip_bytes)
        queue_doc = _json_bytes(members["orca-multi-lease-queue.json"], "source_queue_receipts_invalid")
        source_readback = _json_bytes(
            members["recovery-ai-state-readback.json"], "source_recovery_readback_invalid"
        )
        current_durable = _json_bytes(
            current_durable_state_bytes, "current_durable_recovery_state_invalid"
        )
        source_recovery = source_readback.get("recovery_ai")
        current_recovery = current_durable.get("recovery_ai")
        if (
            not isinstance(source_recovery, dict)
            or not isinstance(current_recovery, dict)
            or source_recovery.get("schema_version") != 1
            or current_recovery.get("schema_version") != 1
            or not isinstance(source_recovery.get("tasks"), dict)
            or not isinstance(current_recovery.get("tasks"), dict)
        ):
            raise RecoveryRetryConsumerError("durable_recovery_schema_invalid")

        if admission is None and not prepare_only:
            raise RecoveryRetryConsumerError("signed_admission_missing_or_invalid")
        if admission is not None and not isinstance(admission, dict):
            raise RecoveryRetryConsumerError("signed_admission_missing_or_invalid")
        task_id = admission.get("task_id") if isinstance(admission, dict) else task_id_override
        lease_id = admission.get("lease_id") if isinstance(admission, dict) else lease_id_override
        if not isinstance(task_id, str) or not task_id or not isinstance(lease_id, str):
            raise RecoveryRetryConsumerError("signed_admission_task_or_lease_missing")
        if task_id_override is not None and task_id_override != task_id:
            raise RecoveryRetryConsumerError("prepared_task_id_mismatch")
        if lease_id_override is not None and lease_id_override != lease_id:
            raise RecoveryRetryConsumerError("prepared_lease_id_mismatch")

        source_receipts = queue_doc.get("results")
        if not isinstance(source_receipts, list):
            raise RecoveryRetryConsumerError("source_queue_receipts_invalid")
        source_matches = [
            row for row in source_receipts
            if isinstance(row, dict) and row.get("lease_id") == lease_id
        ]
        if len(source_matches) != 1:
            raise RecoveryRetryConsumerError("source_failure_receipt_missing_or_ambiguous")
        source_receipt = source_matches[0]
        evidence_digest = source_receipt.get("evidence_sha256")
        if (
            source_receipt.get("task_id") != task_id
            or source_receipt.get("status") != "failed"
            or source_receipt.get("source_run_id") != source_run_id
            or source_receipt.get("source_run_attempt") != source_run_attempt
            or source_receipt.get("base_sha") != source_sha
            or not isinstance(source_receipt.get("run_id"), str)
            or not re.fullmatch(re.escape(source_run_id) + r":[123]", source_receipt["run_id"])
            or not isinstance(evidence_digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", evidence_digest)
        ):
            raise RecoveryRetryConsumerError("source_failure_receipt_provenance_mismatch")

        source_record = source_recovery["tasks"].get(task_id)
        current_record = current_recovery["tasks"].get(task_id)
        if not isinstance(source_record, dict) or current_record != source_record:
            raise RecoveryRetryConsumerError("current_durable_failure_hold_changed")
        provenance = current_record.get("failure_provenance")
        expected_workflow_ref_prefix = repository + "/" + WORKFLOW_PATH + "@"
        if (
            current_record.get("held") is not True
            or current_record.get("last_decision_action") != "HOLD"
            or not isinstance(provenance, dict)
            or provenance.get("source_repository") != repository
            or provenance.get("source_run_id") != int(source_run_id)
            or provenance.get("source_run_attempt") != source_run_attempt
            or not isinstance(provenance.get("source_workflow_ref"), str)
            or not provenance["source_workflow_ref"].startswith(expected_workflow_ref_prefix)
            or provenance.get("base_sha") != source_sha
            or provenance.get("lease_id") != lease_id
            or provenance.get("failure_reason_sha256") != evidence_digest
        ):
            raise RecoveryRetryConsumerError("durable_failure_hold_provenance_mismatch")

        ref_sha, state = store.load()
        validate_state(state)
        if state.get("global_hold") is not False or state.get("emergency_stop") is not False:
            raise RecoveryRetryConsumerError("multi_lease_global_hold_or_emergency_stop")
        durable_receipts = [
            row for row in state.get("results", [])
            if isinstance(row, dict) and row.get("lease_id") == lease_id
        ]
        if len(durable_receipts) != 1 or durable_receipts[0] != source_receipt:
            raise RecoveryRetryConsumerError("current_queue_receipt_differs_from_source_artifact")
        tasks = [
            row for row in state.get("tasks", [])
            if isinstance(row, dict) and row.get("task_id") == task_id
        ]
        if len(tasks) != 1:
            raise RecoveryRetryConsumerError("current_queue_task_missing_or_ambiguous")
        task = tasks[0]
        if (
            task.get("status") != "failed"
            or task.get("base_sha") != source_sha
            or task.get("active_lease_id") is not None
            or lease_id in state.get("leases", {})
            or type(task.get("attempts")) is not int
            or type(task.get("max_attempts")) is not int
            or task["attempts"] >= task["max_attempts"]
        ):
            raise RecoveryRetryConsumerError("current_queue_task_not_retry_eligible")

        recovery_digest = hashlib.sha256(current_durable_state_bytes).hexdigest()
        expected_bindings = {
            "source_repository": repository,
            "source_workflow": WORKFLOW_PATH,
            "source_run_id": source_run_id,
            "source_run_attempt": source_run_attempt,
            "source_sha": source_sha,
            "artifact_sha256": artifact_digest,
            "task_id": task_id,
            "lease_id": lease_id,
            "queue_revision": state["revision"],
            "recovery_evidence_sha256": recovery_digest,
        }
        if prepare_only:
            return {
                "status": "VERIFIED_FOR_SIGNING",
                "expected_bindings": expected_bindings,
                "source_artifact_sha256": artifact_digest,
                "recovery_evidence_sha256": recovery_digest,
                "nonce_consumed": False,
                "retry_authorized": False,
                "dispatch_authorized": False,
                "patch_authorized": False,
                "hold_clear_authorized": False,
                "merge_deploy_authorized": False,
            }
        result = consume_retry_admission_atomically(
            store, admission, expected_bindings, public_keys, now=now
        )
        return {
            **result,
            "source_artifact_sha256": artifact_digest,
            "recovery_evidence_sha256": recovery_digest,
            "nonce_consumed": True,
        }
    except (RecoveryRetryConsumerError, AtomicRetryAdmissionError) as exc:
        return {
            "status": "HOLD",
            "reason_code": str(exc)[:120],
            "nonce_consumed": False,
            "retry_authorized": False,
            "dispatch_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }
    except Exception as exc:
        return {
            "status": "HOLD",
            "reason_code": "recovery_retry_consumer_failed:" + type(exc).__name__,
            "nonce_consumed": False,
            "retry_authorized": False,
            "dispatch_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }


def _api_json(repository: str, token: str, path: str) -> dict:
    request = urllib.request.Request(
        "https://api.github.com/repos/" + repository + path,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "orca-signed-recovery-retry-consumer",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            value = json.loads(response.read(2_000_000).decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError):
        raise RecoveryRetryConsumerError("github_source_evidence_unavailable") from None
    if not isinstance(value, dict):
        raise RecoveryRetryConsumerError("github_source_evidence_invalid")
    return value


def _download_zip(repository: str, token: str, artifact_id: int) -> bytes:
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/actions/artifacts/{artifact_id}/zip",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "orca-signed-recovery-retry-consumer",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read(MAX_ARTIFACT_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError):
        raise RecoveryRetryConsumerError("source_artifact_download_failed") from None
    if not raw or len(raw) > MAX_ARTIFACT_BYTES:
        raise RecoveryRetryConsumerError("source_artifact_size_invalid")
    return raw


def _current_durable_state(repository: str, token: str) -> bytes:
    # Use Git Data API rather than Contents API so large durable ledgers are
    # read as verified blobs, not truncated/empty Contents payloads.
    branch_path = "/branches/" + urllib.parse.quote(DURABLE_STATE_BRANCH, safe="")
    branch_before = _api_json(repository, token, branch_path)
    commit_before = branch_before.get("commit")
    if not isinstance(commit_before, dict) or not isinstance(commit_before.get("sha"), str):
        raise RecoveryRetryConsumerError("durable_branch_tip_unavailable")
    commit_sha = commit_before["sha"]
    commit = _api_json(repository, token, "/git/commits/" + commit_sha)
    tree_info = commit.get("tree")
    if not isinstance(tree_info, dict) or not isinstance(tree_info.get("sha"), str):
        raise RecoveryRetryConsumerError("durable_state_tree_unavailable")
    tree = _api_json(repository, token, "/git/trees/" + tree_info["sha"])
    entries = tree.get("tree")
    if tree.get("truncated") is True or not isinstance(entries, list):
        raise RecoveryRetryConsumerError("durable_state_tree_invalid")
    matches = [
        row for row in entries
        if isinstance(row, dict) and row.get("path") == DURABLE_STATE_PATH
        and row.get("type") == "blob" and isinstance(row.get("sha"), str)
    ]
    if len(matches) != 1:
        raise RecoveryRetryConsumerError("current_durable_state_blob_missing_or_ambiguous")
    blob = _api_json(repository, token, "/git/blobs/" + matches[0]["sha"])
    if blob.get("encoding") != "base64" or not isinstance(blob.get("content"), str):
        raise RecoveryRetryConsumerError("current_durable_state_blob_unavailable")
    try:
        encoded = re.sub(r"\\s+", "", blob["content"])
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        raise RecoveryRetryConsumerError("current_durable_state_blob_invalid") from None
    if not raw or len(raw) > 5_000_000:
        raise RecoveryRetryConsumerError("current_durable_state_size_invalid")
    git_blob_sha = hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\\0" + raw).hexdigest()
    if git_blob_sha != matches[0]["sha"]:
        raise RecoveryRetryConsumerError("current_durable_state_git_blob_digest_mismatch")
    branch_after = _api_json(repository, token, branch_path)
    commit_after = branch_after.get("commit")
    if not isinstance(commit_after, dict) or commit_after.get("sha") != commit_sha:
        raise RecoveryRetryConsumerError("current_durable_state_changed_during_read")
    return raw


def consume_from_github(
    *, repository: str, token: str, source_run_id: str, source_sha: str,
    source_run_attempt: int, admission: dict | None, public_keys: dict[str, str],
    task_id: str | None = None, lease_id: str | None = None, prepare_only: bool = False,
    state_branch: str = "orca-state",
    state_path: str = "state/multi-lease-queue.json",
) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise RecoveryRetryConsumerError("repository_invalid")
    if not token:
        raise RecoveryRetryConsumerError("github_token_missing")
    run = _api_json(repository, token, f"/actions/runs/{source_run_id}")
    workflow = _api_json(repository, token, "/actions/workflows/distributed-autonomous-loop.yml")
    _validate_run(
        run, workflow, repository=repository, run_id=source_run_id,
        attempt=source_run_attempt, source_sha=source_sha,
    )
    artifacts_doc = _api_json(repository, token, f"/actions/runs/{source_run_id}/artifacts?per_page=100")
    artifacts = artifacts_doc.get("artifacts")
    if not isinstance(artifacts, list):
        raise RecoveryRetryConsumerError("source_artifact_list_invalid")
    expected_name = f"{ARTIFACT_PREFIX}{source_run_id}-{source_run_attempt}"
    matches = [row for row in artifacts if isinstance(row, dict) and row.get("name") == expected_name]
    if len(matches) != 1:
        raise RecoveryRetryConsumerError("source_artifact_missing_or_ambiguous")
    artifact = matches[0]
    digest = _validate_artifact_metadata(
        artifact, repository=repository, run_id=source_run_id,
        attempt=source_run_attempt, source_sha=source_sha,
    )
    artifact_id = artifact.get("id")
    if type(artifact_id) is not int or artifact_id <= 0:
        raise RecoveryRetryConsumerError("source_artifact_id_invalid")
    artifact_bytes = _download_zip(repository, token, artifact_id)
    current_durable = _current_durable_state(repository, token)

    require_protected_branch(repository=repository, branch=DURABLE_STATE_BRANCH, token=token)
    require_protected_branch(repository=repository, branch=state_branch, token=token)
    store = GitHubMultiLeaseStateStore(
        token=token, repository=repository, branch=state_branch, path=state_path,
    )
    result = verify_and_consume_for_review(
        repository=repository,
        source_run_id=source_run_id,
        source_run_attempt=source_run_attempt,
        source_sha=source_sha,
        source_run=run,
        workflow=workflow,
        artifact_metadata=artifact,
        artifact_zip_bytes=artifact_bytes,
        current_durable_state_bytes=current_durable,
        admission=admission,
        public_keys=public_keys,
        store=store,
        task_id_override=task_id,
        lease_id_override=lease_id,
        prepare_only=prepare_only,
    )
    if result.get("status") != "CONSUMED_FOR_REVIEW":
        return result

    # A separate durable branch cannot participate in the queue Git-ref CAS.
    # Re-read after nonce consumption; if the HOLD changed concurrently, the
    # nonce stays consumed but this workflow still grants no retry authority.
    after = _current_durable_state(repository, token)
    if hashlib.sha256(after).hexdigest() != result.get("recovery_evidence_sha256"):
        return {
            "status": "HOLD",
            "reason_code": "durable_recovery_state_changed_after_nonce_consumption",
            "nonce_consumed": True,
            "retry_authorized": False,
            "dispatch_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-run-id", required=True)
    parser.add_argument("--source-run-attempt", type=int, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--prepare-for-signing", action="store_true")
    parser.add_argument("--task-id")
    parser.add_argument("--lease-id")
    args = parser.parse_args()
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    raw_admission = os.environ.get("SIGNED_RETRY_ADMISSION_JSON", "").strip()
    raw_keys = os.environ.get("ORCA_RECOVERY_APPROVAL_PUBLIC_KEYS_JSON", "").strip()
    try:
        admission = json.loads(raw_admission) if raw_admission else None
        public_keys = json.loads(raw_keys) if raw_keys else {}
        if not isinstance(public_keys, dict):
            raise ValueError("public_keys_invalid")
        if not args.prepare_for_signing and (not isinstance(admission, dict) or not public_keys):
            raise ValueError("signed_admission_or_public_keys_missing")
        if args.prepare_for_signing and (not args.task_id or not args.lease_id):
            raise ValueError("prepare_task_or_lease_missing")
        result = consume_from_github(
            repository=repository, token=token,
            source_run_id=args.source_run_id, source_sha=args.source_sha,
            source_run_attempt=args.source_run_attempt,
            admission=admission, public_keys=public_keys,
            task_id=args.task_id, lease_id=args.lease_id,
            prepare_only=args.prepare_for_signing,
            state_branch=os.environ.get("ORCA_STATE_BRANCH", "orca-state"),
            state_path=os.environ.get("ORCA_MULTI_LEASE_STATE_PATH", "state/multi-lease-queue.json"),
        )
    except (ValueError, json.JSONDecodeError):
        result = {
            "status": "HOLD", "reason_code": "signed_admission_or_public_keys_invalid",
            "nonce_consumed": False, "retry_authorized": False,
            "dispatch_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        }
    except Exception as exc:
        result = {
            "status": "HOLD",
            "reason_code": "recovery_retry_consumer_failed:" + type(exc).__name__,
            "nonce_consumed": False, "retry_authorized": False,
            "dispatch_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        }
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
