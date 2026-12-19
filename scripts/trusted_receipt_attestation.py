"""Fail-closed verification primitives for trusted worker receipt attestations.
This module does not implement or emulate signature verification. Callers must
supply a verifier backed by GitHub's cryptographic attestation verifier.
"""
from __future__ import annotations
import hashlib, json, re
from datetime import datetime, timezone
from typing import Any, Callable

class TrustedAttestationError(ValueError):
    """A trusted receipt attestation is absent, invalid, or unverifiable."""

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_NONCE = re.compile(r"^[0-9a-f]{32}$")
_REQUIRED = {
    "schema_version", "repository", "workflow_path", "workflow_ref",
    "source_sha", "run_id", "run_attempt", "task_id", "logical_task_id",
    "lease_id", "owner", "run_nonce", "result_sha256", "receipt_sha256",
    "rea_sha256", "recovery_decision_sha256", "approval_sha256",
    "issued_at", "expires_at",
}

def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise TrustedAttestationError("duplicate_json_key")
        result[key] = value
    return result

def canonical_json_bytes(value: dict[str, Any]) -> bytes:
    if not isinstance(value, dict):
        raise TrustedAttestationError("envelope_must_be_object")
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        raise TrustedAttestationError("envelope_not_canonicalizable") from None

def envelope_sha256(envelope_bytes: bytes) -> str:
    if not isinstance(envelope_bytes, bytes) or not envelope_bytes:
        raise TrustedAttestationError("envelope_bytes_missing")
    return hashlib.sha256(envelope_bytes).hexdigest()

def parse_envelope(envelope_bytes: bytes) -> dict[str, Any]:
    if not isinstance(envelope_bytes, bytes) or not envelope_bytes:
        raise TrustedAttestationError("envelope_bytes_missing")
    try:
        value = json.loads(envelope_bytes.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=lambda _: (_ for _ in ()).throw(
                TrustedAttestationError("non_finite_json_number")))
    except TrustedAttestationError:
        raise
    except (UnicodeError, json.JSONDecodeError):
        raise TrustedAttestationError("envelope_json_invalid") from None
    if not isinstance(value, dict):
        raise TrustedAttestationError("envelope_must_be_object")
    if set(value) != _REQUIRED:
        raise TrustedAttestationError("envelope_schema_mismatch")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise TrustedAttestationError("envelope_schema_version_invalid")
    for key in ("repository", "workflow_path", "workflow_ref", "task_id",
                "logical_task_id", "lease_id", "owner"):
        if not isinstance(value[key], str) or not value[key].strip():
            raise TrustedAttestationError("envelope_identity_invalid:" + key)
    if not isinstance(value["source_sha"], str) or not _SHA40.fullmatch(value["source_sha"]):
        raise TrustedAttestationError("envelope_source_sha_invalid")
    if type(value["run_id"]) is not int or value["run_id"] <= 0:
        raise TrustedAttestationError("envelope_run_id_invalid")
    if type(value["run_attempt"]) is not int or value["run_attempt"] <= 0:
        raise TrustedAttestationError("envelope_run_attempt_invalid")
    if not isinstance(value["run_nonce"], str) or not _NONCE.fullmatch(value["run_nonce"]):
        raise TrustedAttestationError("envelope_nonce_invalid")
    for key in ("result_sha256", "receipt_sha256", "rea_sha256",
                "recovery_decision_sha256", "approval_sha256"):
        if not isinstance(value[key], str) or not _HEX64.fullmatch(value[key]):
            raise TrustedAttestationError("envelope_digest_invalid:" + key)
    for key in ("issued_at", "expires_at"):
        if not isinstance(value[key], str):
            raise TrustedAttestationError("envelope_time_invalid:" + key)
        try:
            parsed = datetime.fromisoformat(value[key].replace("Z", "+00:00"))
        except ValueError:
            raise TrustedAttestationError("envelope_time_invalid:" + key) from None
        if parsed.tzinfo is None:
            raise TrustedAttestationError("envelope_time_must_be_aware:" + key)
    if canonical_json_bytes(value) != envelope_bytes:
        raise TrustedAttestationError("envelope_not_canonical")
    return value

def verify_trusted_receipt_attestation(envelope_bytes: bytes, *,
        expected: dict[str, Any],
        signature_verifier: Callable[[bytes], dict[str, Any]] | None,
        replay_guard: Callable[[str, str], bool] | None,
        now: datetime | None = None, max_lifetime_seconds: int = 900) -> dict[str, Any]:
    """Verify signature, signer identity, task binding, freshness and replay.

    signature_verifier must perform real cryptographic verification and return
    verified metadata: repository, workflow_path, workflow_ref, issuer,
    subject_sha256. replay_guard atomically records repository + run_nonce.
    """
    if not callable(signature_verifier):
        raise TrustedAttestationError("cryptographic_verifier_unavailable")
    if not callable(replay_guard):
        raise TrustedAttestationError("replay_guard_unavailable")
    if not isinstance(expected, dict):
        raise TrustedAttestationError("complete_expected_identity_required")
    expected_keys = set(expected)
    if expected_keys != _REQUIRED and expected_keys != (_REQUIRED | {"base_sha"}):
        raise TrustedAttestationError("complete_expected_identity_required")
    envelope = parse_envelope(envelope_bytes)
    for key, value in expected.items():
        envelope_key = "source_sha" if key == "base_sha" else key
        if envelope.get(envelope_key) != value:
            raise TrustedAttestationError("expected_identity_mismatch:" + str(key))
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise TrustedAttestationError("verification_time_must_be_aware")
    issued = datetime.fromisoformat(envelope["issued_at"].replace("Z", "+00:00"))
    expires = datetime.fromisoformat(envelope["expires_at"].replace("Z", "+00:00"))
    lifetime = (expires - issued).total_seconds()
    if lifetime <= 0 or lifetime > max_lifetime_seconds:
        raise TrustedAttestationError("attestation_lifetime_invalid")
    if issued > current or expires <= current:
        raise TrustedAttestationError("attestation_expired_or_not_yet_valid")
    try:
        signer = signature_verifier(envelope_bytes)
    except Exception:
        raise TrustedAttestationError("cryptographic_verification_failed") from None
    if not isinstance(signer, dict) or signer.get("cryptographically_verified") is not True:
        raise TrustedAttestationError("verified_signer_metadata_missing")
    required = {
        "repository": envelope["repository"],
        "workflow_path": envelope["workflow_path"],
        "workflow_ref": envelope["workflow_ref"],
        "issuer": "https://token.actions.githubusercontent.com",
        "subject_sha256": envelope_sha256(envelope_bytes),
    }
    for key, value in required.items():
        if signer.get(key) != value:
            raise TrustedAttestationError("signer_identity_mismatch:" + key)
    try:
        fresh = replay_guard(envelope["repository"], envelope["run_nonce"])
    except Exception:
        raise TrustedAttestationError("replay_guard_unavailable") from None
    if fresh is not True:
        raise TrustedAttestationError("attestation_replayed")
    # OrcaQueueRuntime.complete() consumes these normalized aliases. The
    # envelope remains the source of truth; base_sha is exactly source_sha.
    return {
        "status": "VERIFIED",
        "envelope_sha256": envelope_sha256(envelope_bytes),
        "repository": envelope["repository"],
        "workflow_path": envelope["workflow_path"],
        "source_sha": envelope["source_sha"],
        "base_sha": envelope["source_sha"],
        "run_id": envelope["run_id"],
        "run_attempt": envelope["run_attempt"],
        "run_nonce": envelope["run_nonce"],
        "task_id": envelope["task_id"],
        "lease_id": envelope["lease_id"],
        "owner": envelope["owner"],
    }
