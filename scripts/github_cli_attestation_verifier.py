"""GitHub CLI/Sigstore adapter for trusted receipt envelope signatures.

The caller must pass an envelope file that was produced by the trusted
supervisor, not a worker-controlled artifact. This adapter verifies the
cryptographic Sigstore bundle and then checks certificate claims that GitHub
derives from its OIDC token. Predicate fields are never treated as authority.
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from scripts.trusted_receipt_attestation import (
    TrustedAttestationError,
    envelope_sha256,
)


_MIN_GH_VERSION = (2, 102, 0)
_OIDC_ISSUER = "https://token.actions.githubusercontent.com"


def _version_tuple(output: str) -> tuple[int, int, int]:
    match = re.search(r"gh version (\d+)\.(\d+)\.(\d+)", output)
    if not match:
        raise TrustedAttestationError("gh_version_unrecognized")
    return tuple(int(part) for part in match.groups())


class GitHubCLIAtestationVerifier:
    """Callable verifier pinned to one exact trusted attestor workflow identity."""

    def __init__(
        self,
        *,
        repository: str,
        workflow_path: str,
        workflow_ref: str,
        attestor_workflow_sha: str,
        attestor_run_id: int,
        attestor_run_attempt: int,
        predicate_type: str = "https://line-bot.nonkun12.dev/attestation/trusted-receipt/v1",
        gh_executable: str = "gh",
        run=subprocess.run,
    ):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError("repository_invalid")
        if not workflow_path.startswith(".github/workflows/") or ".." in workflow_path.split("/"):
            raise ValueError("workflow_path_invalid")
        if workflow_ref != "refs/heads/main":
            raise ValueError("attestor_must_run_on_protected_main")
        if not re.fullmatch(r"[0-9a-f]{40}", attestor_workflow_sha):
            raise ValueError("attestor_workflow_sha_invalid")
        if (type(attestor_run_id) is not int or attestor_run_id <= 0
                or type(attestor_run_attempt) is not int or attestor_run_attempt <= 0):
            raise ValueError("attestor_run_identity_invalid")
        if not predicate_type.startswith("https://"):
            raise ValueError("predicate_type_invalid")
        self.repository = repository
        self.workflow_path = workflow_path
        self.workflow_ref = workflow_ref
        # These identify the workflow that signed the envelope, not the
        # worker run/source commit recorded inside the envelope itself.
        self.attestor_workflow_sha = attestor_workflow_sha
        self.attestor_run_id = attestor_run_id
        self.attestor_run_attempt = attestor_run_attempt
        self.predicate_type = predicate_type
        self.gh_executable = gh_executable
        self.run = run

    def _run(self, args: list[str]) -> str:
        try:
            result = self.run(
                args, check=True, capture_output=True, text=True, timeout=60,
            )
        except (OSError, subprocess.SubprocessError):
            raise TrustedAttestationError("gh_attestation_command_failed") from None
        return result.stdout

    def __call__(self, envelope_bytes: bytes) -> dict[str, Any]:
        if not isinstance(envelope_bytes, bytes) or not envelope_bytes:
            raise TrustedAttestationError("envelope_bytes_missing")
        version_text = self._run([self.gh_executable, "--version"])
        if _version_tuple(version_text) < _MIN_GH_VERSION:
            raise TrustedAttestationError("gh_cli_version_below_2_102_0")

        cert_identity = (
            f"https://github.com/{self.repository}/{self.workflow_path}"
            f"@{self.workflow_ref}"
        )
        signer_workflow = f"{self.repository}/{self.workflow_path}"
        with tempfile.TemporaryDirectory(prefix="trusted-receipt-") as directory:
            artifact = Path(directory) / "receipt-envelope.json"
            artifact.write_bytes(envelope_bytes)
            output = self._run([
                self.gh_executable, "attestation", "verify", str(artifact),
                "--repo", self.repository,
                "--signer-workflow", signer_workflow,
                "--cert-identity", cert_identity,
                "--cert-oidc-issuer", _OIDC_ISSUER,
                "--predicate-type", self.predicate_type,
                "--deny-self-hosted-runners",
                "--format", "json",
            ])
        try:
            entries = json.loads(output)
        except (TypeError, json.JSONDecodeError):
            raise TrustedAttestationError("gh_attestation_output_invalid") from None
        if not isinstance(entries, list) or not entries:
            raise TrustedAttestationError("gh_attestation_missing")
        digest = envelope_sha256(envelope_bytes)
        for entry in entries:
            verification = entry.get("verificationResult") if isinstance(entry, dict) else None
            if not isinstance(verification, dict):
                continue
            cert = verification.get("signature", {}).get("certificate", {})
            statement = verification.get("statement", {})
            san = cert.get("subjectAlternativeName", {})
            invocation = cert.get("runInvocationURI", "")
            subjects = statement.get("subject", [])
            subject_matches = isinstance(subjects, list) and any(
                isinstance(subject, dict)
                and isinstance(subject.get("digest"), dict)
                and subject["digest"].get("sha256") == digest
                for subject in subjects
            )
            expected_invocation = (
                f"https://github.com/{self.repository}/actions/runs/"
                f"{self.attestor_run_id}/attempts/{self.attestor_run_attempt}"
            )
            if (
                cert.get("issuer") != _OIDC_ISSUER
                or san.get("type") != "URI"
                or san.get("value") != cert_identity
                or cert.get("githubWorkflowRepository") != self.repository
                or cert.get("githubWorkflowRef") != self.workflow_ref
                or cert.get("githubWorkflowSHA") != self.attestor_workflow_sha
                or cert.get("sourceRepositoryURI") != f"https://github.com/{self.repository}"
                or cert.get("sourceRepositoryRef") != self.workflow_ref
                or cert.get("sourceRepositoryDigest") != self.attestor_workflow_sha
                or invocation != expected_invocation
                or statement.get("predicateType") != self.predicate_type
                or not subject_matches
                or not verification.get("verifiedTimestamps")
            ):
                continue
            return {
                "cryptographically_verified": True,
                "repository": self.repository,
                "workflow_path": self.workflow_path,
                "workflow_ref": self.workflow_ref,
                "issuer": _OIDC_ISSUER,
                "subject_sha256": digest,
            }
        raise TrustedAttestationError("attestation_certificate_or_subject_policy_mismatch")
