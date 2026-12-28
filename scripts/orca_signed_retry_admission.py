"""Ed25519 signed admission for one exact Recovery retry.

Pure functions only: callers must atomically CAS-persist consumed state before
any retry action. Signature verification alone is never execution authority.
"""
from __future__ import annotations
import base64, binascii, copy, json, re, uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

class SignedRetryAdmissionError(ValueError):
    """Malformed, untrusted, expired, mismatched, or replayed retry approval."""

BINDINGS = (
    "source_repository", "source_workflow", "source_run_id", "source_run_attempt",
    "source_sha", "artifact_sha256", "task_id", "lease_id", "queue_revision",
    "recovery_evidence_sha256",
)
SIGNED_FIELDS = ("schema_version", "approval_id", "nonce", *BINDINGS, "issued_at", "expires_at", "key_id")
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA64 = re.compile(r"^[0-9a-f]{64}$")
_RUN = re.compile(r"^[1-9][0-9]{0,19}$")
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_TASK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SOURCE_WORKFLOWS = {".github/workflows/distributed-autonomous-loop.yml", ".github/workflows/orca-three-worker-goal-runtime.yml"}

def _canonical(value: dict[str, Any]) -> bytes:
    if not isinstance(value, dict) or set(value) != set(SIGNED_FIELDS) | {"signature"}:
        raise SignedRetryAdmissionError("signed_retry_fields_invalid")
    # The signed schema is deliberately restricted to ASCII strings and
    # bounded integers. For this scalar-only profile, sorted compact JSON is
    # byte-identical to RFC 8785/JCS (no Unicode, floats, or exotic numbers).
    for field in SIGNED_FIELDS:
        item = value[field]
        if isinstance(item, str):
            if not item.isascii():
                raise SignedRetryAdmissionError("signed_retry_non_ascii_string")
        elif type(item) is not int:
            raise SignedRetryAdmissionError("signed_retry_scalar_type_invalid")
    return json.dumps({k: value[k] for k in SIGNED_FIELDS}, ensure_ascii=False,
                      sort_keys=True, separators=(",", ":")).encode("utf-8")

def validate_bindings(value: dict[str, Any]) -> None:
    if not isinstance(value, dict) or set(value) != set(BINDINGS):
        raise SignedRetryAdmissionError("signed_retry_binding_fields_invalid")
    if not isinstance(value["source_repository"], str) or not _REPO.fullmatch(value["source_repository"]):
        raise SignedRetryAdmissionError("source_repository_invalid")
    if value["source_workflow"] not in _SOURCE_WORKFLOWS:
        raise SignedRetryAdmissionError("source_workflow_untrusted")
    if not isinstance(value["source_run_id"], str) or not _RUN.fullmatch(value["source_run_id"]):
        raise SignedRetryAdmissionError("source_run_id_invalid")
    if type(value["source_run_attempt"]) is not int or not 1 <= value["source_run_attempt"] <= 1000:
        raise SignedRetryAdmissionError("source_run_attempt_invalid")
    if not isinstance(value["source_sha"], str) or not _SHA40.fullmatch(value["source_sha"]):
        raise SignedRetryAdmissionError("source_sha_invalid")
    for field in ("artifact_sha256", "recovery_evidence_sha256"):
        if not isinstance(value[field], str) or not _SHA64.fullmatch(value[field]):
            raise SignedRetryAdmissionError(field + "_invalid")
    if not isinstance(value["task_id"], str) or not _TASK.fullmatch(value["task_id"]):
        raise SignedRetryAdmissionError("task_id_invalid")
    if not isinstance(value["lease_id"], str) or not _SHA64.fullmatch(value["lease_id"]):
        raise SignedRetryAdmissionError("lease_id_invalid")
    # JCS/ECMAScript interoperable integers must remain within the exact
    # IEEE-754 safe-integer range.
    if (type(value["queue_revision"]) is not int
            or not 0 <= value["queue_revision"] <= 9007199254740991):
        raise SignedRetryAdmissionError("queue_revision_invalid")

def build_signed_retry_admission(bindings: dict[str, Any], private_key: Ed25519PrivateKey, *,
                                 key_id: str, ttl_seconds: int = 900,
                                 now: datetime | None = None, approval_id: str | None = None,
                                 nonce: str | None = None) -> dict[str, Any]:
    validate_bindings(bindings)
    if not isinstance(private_key, Ed25519PrivateKey):
        raise SignedRetryAdmissionError("signing_key_invalid")
    if not isinstance(key_id, str) or not _IDENTIFIER.fullmatch(key_id):
        raise SignedRetryAdmissionError("key_id_invalid")
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 900:
        raise SignedRetryAdmissionError("ttl_seconds_invalid")
    current = now or datetime.now(timezone.utc)
    if not isinstance(current, datetime) or current.tzinfo is None:
        raise SignedRetryAdmissionError("timezone_aware_clock_required")
    current = current.astimezone(timezone.utc)
    approval_id = str(uuid.uuid4()) if approval_id is None else approval_id
    nonce = str(uuid.uuid4()) if nonce is None else nonce
    if (not isinstance(approval_id, str) or not _IDENTIFIER.fullmatch(approval_id)
            or not isinstance(nonce, str) or not _IDENTIFIER.fullmatch(nonce)):
        raise SignedRetryAdmissionError("approval_identifier_invalid")
    result = {
        "schema_version": 1, "approval_id": approval_id, "nonce": nonce,
        **copy.deepcopy(bindings),
        "issued_at": current.isoformat().replace("+00:00", "Z"),
        "expires_at": (current + timedelta(seconds=ttl_seconds)).isoformat().replace("+00:00", "Z"),
        "key_id": key_id, "signature": "",
    }
    result["signature"] = base64.b64encode(private_key.sign(_canonical(result))).decode("ascii")
    return result

def _timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise SignedRetryAdmissionError(field + "_invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise SignedRetryAdmissionError(field + "_invalid") from None
    if parsed.tzinfo is None:
        raise SignedRetryAdmissionError(field + "_timezone_missing")
    return parsed.astimezone(timezone.utc)

def verify_signed_retry_admission(admission: dict[str, Any], expected_bindings: dict[str, Any],
                                  public_keys: dict[str, str], *, now: datetime | None = None,
                                  max_ttl_seconds: int = 900) -> bool:
    payload = _canonical(admission)
    if type(admission["schema_version"]) is not int or admission["schema_version"] != 1:
        raise SignedRetryAdmissionError("schema_version_invalid")
    for field in ("approval_id", "nonce", "key_id"):
        if not isinstance(admission[field], str) or not _IDENTIFIER.fullmatch(admission[field]):
            raise SignedRetryAdmissionError(field + "_invalid")
    if type(max_ttl_seconds) is not int or not 1 <= max_ttl_seconds <= 900:
        raise SignedRetryAdmissionError("max_ttl_seconds_invalid")
    actual = {field: admission[field] for field in BINDINGS}
    validate_bindings(actual)
    validate_bindings(expected_bindings)
    if actual != expected_bindings:
        raise SignedRetryAdmissionError("binding_mismatch")
    current = now or datetime.now(timezone.utc)
    if not isinstance(current, datetime) or current.tzinfo is None:
        raise SignedRetryAdmissionError("verification_clock_invalid")
    current = current.astimezone(timezone.utc)
    issued, expires = _timestamp(admission["issued_at"], "issued_at"), _timestamp(admission["expires_at"], "expires_at")
    ttl = (expires - issued).total_seconds()
    if issued > current or ttl <= 0 or ttl > max_ttl_seconds or expires <= current:
        raise SignedRetryAdmissionError("expired_or_ttl_invalid")
    encoded = public_keys.get(admission["key_id"]) if isinstance(public_keys, dict) else None
    if not isinstance(encoded, str) or not encoded:
        raise SignedRetryAdmissionError("key_untrusted")
    try:
        key_bytes = base64.b64decode(encoded, validate=True)
        signature = base64.b64decode(admission["signature"], validate=True)
        if len(key_bytes) != 32 or len(signature) != 64:
            raise ValueError("invalid_ed25519_length")
        Ed25519PublicKey.from_public_bytes(key_bytes).verify(signature, payload)
    except (ValueError, binascii.Error, InvalidSignature, TypeError):
        raise SignedRetryAdmissionError("signature_invalid") from None
    return True

def consume_signed_retry_admission(state: dict[str, Any], admission: dict[str, Any],
                                   expected_bindings: dict[str, Any], public_keys: dict[str, str],
                                   *, now: datetime | None = None) -> dict[str, Any]:
    """Return updated replay state; caller MUST persist it with atomic CAS."""
    if not isinstance(state, dict) or set(state) != {
        "schema_version", "revision", "consumed_approval_ids", "consumed_nonces"
    }:
        raise SignedRetryAdmissionError("consumption_state_invalid")
    if type(state["schema_version"]) is not int or state["schema_version"] != 1:
        raise SignedRetryAdmissionError("consumption_schema_invalid")
    if type(state["revision"]) is not int or state["revision"] < 0:
        raise SignedRetryAdmissionError("consumption_revision_invalid")
    ids, nonces = state["consumed_approval_ids"], state["consumed_nonces"]
    if (not isinstance(ids, list) or not isinstance(nonces, list)
            or any(not isinstance(x, str) or not x for x in ids + nonces)
            or len(ids) != len(set(ids)) or len(nonces) != len(set(nonces))
            or len(ids) > 100000 or len(nonces) > 100000):
        raise SignedRetryAdmissionError("consumption_records_invalid")
    verify_signed_retry_admission(admission, expected_bindings, public_keys, now=now)
    if admission["approval_id"] in ids or admission["nonce"] in nonces:
        raise SignedRetryAdmissionError("replay_rejected")
    if len(ids) >= 100000 or len(nonces) >= 100000:
        raise SignedRetryAdmissionError("consumption_records_limit_reached")
    updated = copy.deepcopy(state)
    updated["consumed_approval_ids"].append(admission["approval_id"])
    updated["consumed_nonces"].append(admission["nonce"])
    updated["revision"] += 1
    return updated
