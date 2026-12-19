"""Production completion-attestation verifier for the Orca adapter.

All evidence is read from a supervisor-owned directory, never from the worker
sandbox. GitHub CLI verifies the Sigstore signature; a GitHub ref creation
atomically consumes the nonce. Missing inputs fail closed.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any

from scripts.github_cli_attestation_verifier import GitHubCLIAtestationVerifier
from scripts.github_ref_replay_guard import GitHubRefReplayGuard
from scripts.trusted_receipt_attestation import (
    TrustedAttestationError,
    parse_envelope,
    verify_trusted_receipt_attestation,
)

_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_EVIDENCE_FILES = {
    "result_sha256": "worker-result.json",
    "receipt_sha256": "worker-receipt.json",
    "rea_sha256": "rea.json",
    "recovery_decision_sha256": "recovery-decision.json",
    "approval_sha256": "approval.json",
}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_bounded(path: Path, root: Path, *, limit: int = 2_000_000) -> bytes:
    resolved = path.resolve(strict=True)
    if resolved.parent != root.resolve(strict=True):
        raise TrustedAttestationError("attestation_evidence_path_escape")
    if not resolved.is_file() or resolved.stat().st_size <= 0 or resolved.stat().st_size > limit:
        raise TrustedAttestationError("attestation_evidence_file_invalid")
    return resolved.read_bytes()


class OrcaCompletionAttestationVerifier:
    """Callable wired directly into run_parallel's completion gate."""

    def __init__(
        self,
        *,
        evidence_root: str,
        repository: str,
        workflow_path: str,
        workflow_sha: str,
        attestor_run_id: int,
        attestor_run_attempt: int,
        token: str,
        replay_anchor_sha: str,
    ) -> None:
        root = Path(evidence_root).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("trusted_attestation_directory_invalid")
        self.root = root
        signature_verifier = GitHubCLIAtestationVerifier(
            repository=repository,
            workflow_path=workflow_path,
            workflow_ref="refs/heads/main",
            attestor_workflow_sha=workflow_sha,
            attestor_run_id=attestor_run_id,
            attestor_run_attempt=attestor_run_attempt,
        )
        replay_guard = GitHubRefReplayGuard(
            token=token, repository=repository, anchor_sha=replay_anchor_sha,
        )
        self.repository = repository
        self.workflow_path = workflow_path
        self.signature_verifier = signature_verifier
        self.replay_guard = replay_guard

    def __call__(self, task: dict[str, Any], lease: dict[str, Any],
                 receipt: dict[str, Any]) -> bool:
        if not isinstance(task, dict) or not isinstance(lease, dict) or not isinstance(receipt, dict):
            raise TrustedAttestationError("completion_identity_objects_required")
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise TrustedAttestationError("completion_task_id_invalid")
        logical_task_id = task.get("logical_task_id")
        task_lease = task.get("orca_lease")
        nonce = lease.get("run_nonce")
        source_sha = task.get("base_sha", task.get("source_sha"))
        if not isinstance(logical_task_id, str) or not logical_task_id.strip():
            raise TrustedAttestationError("completion_logical_task_id_missing")
        if not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", nonce):
            raise TrustedAttestationError("completion_run_nonce_missing_or_invalid")
        if not isinstance(source_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", source_sha):
            raise TrustedAttestationError("completion_source_sha_missing_or_invalid")
        for key in ("lease_id", "owner"):
            if not isinstance(lease.get(key), str) or not lease[key]:
                raise TrustedAttestationError("completion_lease_identity_missing:" + key)
        if lease.get("task_id") != task_id:
            raise TrustedAttestationError("completion_lease_task_mismatch")
        if not isinstance(task_lease, dict) or any(
            task_lease.get(key) != lease.get(key)
            for key in ("lease_id", "owner", "run_id", "run_nonce", "expires_at")
        ):
            raise TrustedAttestationError("completion_task_lease_binding_mismatch")
        if not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", nonce):
            raise TrustedAttestationError("completion_run_nonce_missing_or_invalid")

        task_dir = (self.root / task_id).resolve(strict=True)
        if task_dir.parent != self.root or not task_dir.is_dir():
            raise TrustedAttestationError("completion_evidence_directory_missing")
        envelope_bytes = _read_bounded(task_dir / "envelope.json", task_dir)
        envelope = parse_envelope(envelope_bytes)

        expected = dict(envelope)
        expected.update({
            "repository": self.repository,
            "workflow_path": self.workflow_path,
            "workflow_ref": "refs/heads/main",
            "source_sha": source_sha,
            "task_id": task_id,
            "logical_task_id": logical_task_id,
            "lease_id": lease["lease_id"],
            "owner": lease["owner"],
            "run_nonce": nonce,
        })

        for digest_key, filename in _EVIDENCE_FILES.items():
            raw = _read_bounded(task_dir / filename, task_dir)
            if _sha256(raw) != envelope[digest_key]:
                raise TrustedAttestationError("completion_evidence_digest_mismatch:" + digest_key)

        # The runtime receipt must be the exact supervisor-observed receipt.
        from scripts.trusted_receipt_attestation import canonical_json_bytes
        if _sha256(canonical_json_bytes(receipt)) != envelope["receipt_sha256"]:
            raise TrustedAttestationError("completion_runtime_receipt_mismatch")

        verified = verify_trusted_receipt_attestation(
            envelope_bytes,
            expected=expected,
            signature_verifier=self.signature_verifier,
            replay_guard=self.replay_guard,
        )
        return verified.get("status") == "VERIFIED"


def build_orca_completion_attestation_verifier(env: dict[str, str] | None = None):
    values = os.environ if env is None else env
    required = (
        "ORCA_TRUSTED_ATTESTATION_DIR",
        "GITHUB_REPOSITORY",
        "ORCA_ATTESTOR_WORKFLOW_PATH",
        "ORCA_ATTESTOR_WORKFLOW_SHA",
        "ORCA_ATTESTOR_RUN_ID",
        "ORCA_ATTESTOR_RUN_ATTEMPT",
        "GITHUB_TOKEN",
        "ORCA_REPLAY_GUARD_ANCHOR_SHA",
    )
    missing = [key for key in required if not values.get(key, "").strip()]
    if missing:
        raise TrustedAttestationError("completion_attestation_configuration_missing")
    try:
        run_id = int(values["ORCA_ATTESTOR_RUN_ID"])
        run_attempt = int(values["ORCA_ATTESTOR_RUN_ATTEMPT"])
    except (TypeError, ValueError):
        raise TrustedAttestationError("attestor_run_identity_invalid") from None
    return OrcaCompletionAttestationVerifier(
        evidence_root=values["ORCA_TRUSTED_ATTESTATION_DIR"],
        repository=values["GITHUB_REPOSITORY"],
        workflow_path=values["ORCA_ATTESTOR_WORKFLOW_PATH"],
        workflow_sha=values["ORCA_ATTESTOR_WORKFLOW_SHA"],
        attestor_run_id=run_id,
        attestor_run_attempt=run_attempt,
        token=values["GITHUB_TOKEN"],
        replay_anchor_sha=values["ORCA_REPLAY_GUARD_ANCHOR_SHA"],
    )
