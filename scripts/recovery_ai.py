"""Deterministic, fail-closed recovery controller for the autonomous loop.

This module intentionally does not call an LLM, run shell commands, apply patches,
merge, or deploy. It records sanitized incident metadata and returns a bounded
recovery decision for a separately guarded caller to enforce.
"""
from __future__ import annotations

import fcntl
import functools
import hashlib
import json
import os
import threading
import re
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from core.loop_failure_codes import failure_code_category, is_safe_failure_code


SCHEMA_VERSION = 1
HOLD_AFTER_FAILURES = 3
MAX_TRANSIENT_RETRIES = 2
MAX_REPAIR_ATTEMPTS_PER_FINGERPRINT = 1
MAX_RETRY_STATE_AGE_SECONDS = 1800
MAX_RETRY_FUTURE_SKEW_SECONDS = 120


# Serialize the complete read-modify-write transaction across processes. Locking
# only os.replace() is insufficient: two writers could read the same old state
# and then serially overwrite each other's updates.
_RECOVERY_LOCK = threading.RLock()
_RECOVERY_LOCK_DEPTH = threading.local()


def _recovery_serialized(method):
    @functools.wraps(method)
    def wrapped(self, *args, **kwargs):
        with _RECOVERY_LOCK:
            depth = getattr(_RECOVERY_LOCK_DEPTH, "value", 0)
            if depth:
                _RECOVERY_LOCK_DEPTH.value = depth + 1
                try:
                    return method(self, *args, **kwargs)
                finally:
                    _RECOVERY_LOCK_DEPTH.value -= 1
            state_path = getattr(self, "path", None)
            # Validation-only calls on deliberately uninitialized instances must
            # reach the method's argument checks before any filesystem access.
            # A valid operation still fails closed when its state path is absent.
            if state_path is None:
                return method(self, *args, **kwargs)
            lock_path = state_path.with_name(state_path.name + ".lock")
            try:
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    _RECOVERY_LOCK_DEPTH.value = 1
                    try:
                        return method(self, *args, **kwargs)
                    finally:
                        _RECOVERY_LOCK_DEPTH.value = 0
                        fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)
            except OSError as exc:
                raise RecoveryStateError("recovery state lock failed") from exc
    return wrapped

TRANSIENT_CATEGORIES = frozenset({"network_transient", "service_unavailable", "rate_limited"})
# Unknown runtime failures are held immediately; only explicitly classified failures may be retried or repaired.
REPAIRABLE_CATEGORIES = frozenset({"test_regression", "timeout", "process_crash"})
NON_REPAIRABLE_CATEGORIES = frozenset({"invalid_task", "invalid_evidence", "security_violation", "provider_error"})
FAILURE_CATEGORIES = (
    TRANSIENT_CATEGORIES | REPAIRABLE_CATEGORIES | NON_REPAIRABLE_CATEGORIES
    | {"state_persistence_failure", "provider_error", "unknown"}
)


class RecoveryStateError(RuntimeError):
    """Raised when recovery state cannot be trusted or durably persisted."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_id(value: str) -> str:
    value = str(value).strip()
    if not value or len(value) > 100 or not all(c.isalnum() or c in "._-" for c in value):
        raise ValueError("invalid task ID")
    return value


def _normalized_tests(failing_tests: Iterable[str]) -> list[str]:
    values = []
    for item in failing_tests:
        # Store identifiers only; never store test output, prompts, tokens, or exception text.
        text = str(item).strip().replace("\\", "/")
        if not text or len(text) > 240 or any(ord(c) < 32 for c in text):
            raise ValueError("invalid failing test identifier")
        values.append(text)
    return sorted(set(values))[:100]


def failure_fingerprint(
    task_id: str, category: str, failing_tests: Iterable[str] = (),
    *, failure_code: str | None = None,
) -> str:
    task_id = _safe_id(task_id)
    if category not in FAILURE_CATEGORIES:
        category = "unknown"
    if failure_code is not None and not is_safe_failure_code(failure_code):
        raise ValueError("failure code is not allowlisted")
    material = {
        "task_id": task_id, "category": category,
        "failing_tests": _normalized_tests(failing_tests),
    }
    if failure_code is not None:
        material["failure_code"] = failure_code
    payload = json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class RetryAuthorization:
    task_id: str
    authorized: bool
    action: str
    reason: str
    fingerprint: str
    consecutive_failures: int
    category: str
    authorization_id: str = ""


@dataclass(frozen=True)
class RecoveryDecision:
    action: str
    reason: str
    task_id: str
    fingerprint: str
    consecutive_failures: int
    retry_after_seconds: int = 0
    requires_human: bool = False


class RecoveryStore:
    """Small JSON state store with atomic replacement and fail-closed reads/writes."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    @_recovery_serialized
    def ensure_initialized(self) -> None:
        """Create the canonical empty state once; never overwrite an existing file."""
        try:
            self.path.lstat()
        except FileNotFoundError:
            self._write({
                "schema_version": SCHEMA_VERSION,
                "tasks": {},
                "checkpoint": None,
            })
            return
        except OSError as exc:
            raise RecoveryStateError("recovery state path cannot be verified") from exc
        if self.path.is_symlink() or not self.path.is_file():
            raise RecoveryStateError("recovery state path is not a regular file")
        self._read()

    def _read(self) -> dict:
        if not self.path.exists():
            return {"schema_version": SCHEMA_VERSION, "tasks": {}, "checkpoint": None}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RecoveryStateError("recovery state unreadable") from exc
        if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
            raise RecoveryStateError("recovery state schema invalid")
        if not isinstance(data.get("tasks"), dict):
            raise RecoveryStateError("recovery task state invalid")
        if "checkpoint" not in data:
            raise RecoveryStateError("recovery checkpoint field missing")
        if "state_updated_at" in data:
            try:
                updated = datetime.fromisoformat(str(data["state_updated_at"]).replace("Z", "+00:00"))
                if updated.tzinfo is None:
                    raise ValueError("timezone missing")
            except (TypeError, ValueError) as exc:
                raise RecoveryStateError("recovery state update timestamp invalid") from exc
        return data

    def _write(self, data: dict) -> None:
        # Timestamp the Recovery AI document itself, not the outer Git commit.
        # Legacy files gain this field on their first successful write.
        data["state_updated_at"] = utc_now()
        parent = self.path.parent
        temp_name = None
        try:
            parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=parent, delete=False) as handle:
                temp_name = handle.name
                json.dump(data, handle, sort_keys=True, separators=(",", ":"))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, self.path)
            temp_name = None
            # Make the rename durable where supported.
            dir_fd = os.open(parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError as exc:
            raise RecoveryStateError("recovery state persistence failed") from exc
        finally:
            if temp_name:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass

    @_recovery_serialized
    def record_failure(
        self, task_id: str, category: str, failing_tests: Iterable[str] = (),
        *, transient_attempt: int = 1, failure_code: str | None = None,
        failure_provenance: dict[str, object] | None = None,
    ) -> RecoveryDecision:
        task_id = _safe_id(task_id)
        if type(transient_attempt) is not int or transient_attempt < 1:
            raise ValueError("transient_attempt must be a positive integer")
        if category not in FAILURE_CATEGORIES:
            category = "unknown"
        if failure_code is not None and not is_safe_failure_code(failure_code):
            raise ValueError("failure code is not allowlisted")
        if failure_provenance is not None:
            allowed = {
                "source_run_id", "source_run_attempt", "source_workflow_ref", "result_status",
                "exit_code", "failure_code", "failure_reason_sha256", "base_sha", "produced_sha",
            }
            if not isinstance(failure_provenance, dict) or set(failure_provenance) - allowed:
                raise ValueError("failure provenance fields are invalid")
            if (type(failure_provenance.get("source_run_id")) is not int
                    or failure_provenance["source_run_id"] <= 0
                    or type(failure_provenance.get("source_run_attempt")) is not int
                    or failure_provenance["source_run_attempt"] <= 0):
                raise ValueError("failure provenance run identity is invalid")
            workflow_ref = failure_provenance.get("source_workflow_ref")
            if workflow_ref is not None and (not isinstance(workflow_ref, str)
                    or not re.fullmatch(r"[A-Za-z0-9_./@-]{1,300}", workflow_ref)):
                raise ValueError("failure provenance workflow ref is invalid")
            result_status = failure_provenance.get("result_status")
            if result_status is not None and (
                not isinstance(result_status, str)
                or result_status not in {"FAIL", "BLOCKED", "STOPPED", "TIMEOUT"}
            ):
                raise ValueError("failure provenance status is invalid")
            exit_code = failure_provenance.get("exit_code")
            if exit_code is not None and (type(exit_code) is not int or exit_code == 0):
                raise ValueError("failure provenance exit code is invalid")
            provenance_code = failure_provenance.get("failure_code")
            if provenance_code is not None and not is_safe_failure_code(provenance_code):
                raise ValueError("failure provenance code is invalid")
            reason_digest = failure_provenance.get("failure_reason_sha256")
            if reason_digest is not None and (not isinstance(reason_digest, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", reason_digest)):
                raise ValueError("failure provenance reason digest is invalid")
            for key in ("base_sha", "produced_sha"):
                value = failure_provenance.get(key)
                if value is not None and (not isinstance(value, str)
                        or not re.fullmatch(r"[0-9a-f]{40}", value)):
                    raise ValueError("failure provenance commit SHA is invalid")
        tests = _normalized_tests(failing_tests)
        fingerprint = failure_fingerprint(task_id, category, tests, failure_code=failure_code)
        data = self._read()
        if task_id in data["tasks"]:
            previous = data["tasks"][task_id]
            # Existing records must carry the complete safety-critical history.
            # Treating an empty/malformed record as a new task could reset the
            # one-repair-per-fingerprint budget and authorize another repair.
            if not isinstance(previous, dict):
                raise RecoveryStateError("task recovery record invalid")
            if "held" not in previous or type(previous.get("held")) is not bool:
                raise RecoveryStateError("recovery hold state ambiguous")
            if "consecutive_failures" not in previous:
                raise RecoveryStateError("consecutive failure count missing")
            if "fingerprints" not in previous:
                raise RecoveryStateError("failure fingerprint history missing")
        else:
            previous = {}
        previous_count = previous.get("consecutive_failures", 0)
        if type(previous_count) is not int or previous_count < 0:
            raise RecoveryStateError("consecutive failure count invalid")
        count = previous_count + 1
        history = previous.get("fingerprints", [])
        if (
            not isinstance(history, list)
            or not all(isinstance(item, str) and re.fullmatch(r"[0-9a-f]{64}", item) for item in history)
        ):
            raise RecoveryStateError("failure fingerprint history invalid")
        same_count = sum(1 for item in history if item == fingerprint)
        now = utc_now()
        was_held = previous.get("held", False)
        # A missing source identity means this failure has no provenance;
        # never retain a prior run link and misattribute it to the new failure.
        previous.pop("failure_provenance", None)
        data["tasks"][task_id] = {
            "consecutive_failures": count,
            "last_category": category,
            "last_transient_attempt": transient_attempt,
            **({"last_failure_code": failure_code} if failure_code is not None else {}),
            **({"failure_provenance": dict(failure_provenance)} if failure_provenance is not None else {}),
            "last_fingerprint": fingerprint,
            "fingerprints": (history + [fingerprint])[-20:],
            "same_fingerprint_attempts": same_count + 1,
            "held": was_held,
            "updated_at": now,
        }
        record = data["tasks"][task_id]
        # Preserve review metadata across a failure after an explicitly approved
        # resume; a subsequent failure must not erase the human-review barrier.
        for key in ("resume_requires_review", "resumed_at", "last_success_at", "last_success_evidence"):
            if key in previous:
                record[key] = previous[key]
        if category == "state_persistence_failure":
            action, reason, delay, human = "STOP_FAIL_CLOSED", "state_persistence_failure", 0, True
        elif was_held:
            # Preserve the original hold cause. Legacy state files did not store it,
            # so report that limitation rather than inventing a historical reason.
            record["hold_reason"] = previous.get("hold_reason") or "legacy_hold_reason_unavailable"
            record["hold_category"] = (
                previous.get("hold_category")
                or "legacy_hold_category_unavailable"
            )
            action, reason, delay, human = "HOLD", "previous_hold_requires_explicit_resume", 0, True
        elif count >= HOLD_AFTER_FAILURES or category in NON_REPAIRABLE_CATEGORIES:
            record["held"] = True
            action, reason, delay, human = "HOLD", (
                "failure_threshold_reached" if count >= HOLD_AFTER_FAILURES
                else "non_repairable_failure"
            ), 0, True
            record["hold_reason"] = reason
            record["hold_category"] = category
        elif category in TRANSIENT_CATEGORIES and transient_attempt <= MAX_TRANSIENT_RETRIES:
            action, reason, delay, human = "RETRY", "bounded_transient_retry", min(30 * (2 ** (transient_attempt - 1)), 120), False
        elif category in REPAIRABLE_CATEGORIES and same_count < MAX_REPAIR_ATTEMPTS_PER_FINGERPRINT:
            action, reason, delay, human = "REPAIR_ONCE", "bounded_repair_attempt", 0, False
        else:
            record["held"] = True
            action, reason, delay, human = "HOLD", "repair_budget_exhausted", 0, True
            record["hold_reason"] = reason
            record["hold_category"] = category
        record["last_decision_action"] = action
        record["last_decision_reason"] = reason
        self._write(data)
        return RecoveryDecision(action, reason, task_id, fingerprint, count, delay, human)

    @_recovery_serialized
    def issue_retry_authorization(
        self, task_id: str, *, failing_tests: Iterable[str] = (),
        now: datetime | None = None, require_source_evidence: bool = False,
    ) -> RetryAuthorization:
        """Classify an existing failure and grant one bounded retry authorization.

        Read-only by design. The returned authorization is a deterministic claim
        over the current Recovery AI record; the queue consumes it once, together
        with a fresh Ed25519 approval for a new attempt identity.
        """
        task_id = _safe_id(task_id)
        tests = _normalized_tests(failing_tests)
        data = self._read()
        updated_value = data.get("state_updated_at")
        if not isinstance(updated_value, str) or not updated_value.strip():
            raise RecoveryStateError("recovery state freshness marker missing")
        try:
            updated_at = datetime.fromisoformat(updated_value.replace("Z", "+00:00"))
        except ValueError:
            raise RecoveryStateError("recovery state timestamp invalid") from None
        if updated_at.tzinfo is None:
            raise RecoveryStateError("recovery state timestamp timezone missing")
        current = now or datetime.now(timezone.utc)
        if not isinstance(current, datetime) or current.tzinfo is None:
            raise RecoveryStateError("retry clock timezone missing")
        age = (current.astimezone(timezone.utc) - updated_at.astimezone(timezone.utc)).total_seconds()
        if age < -MAX_RETRY_FUTURE_SKEW_SECONDS or age > MAX_RETRY_STATE_AGE_SECONDS:
            raise RecoveryStateError("recovery state stale or future-dated")
        # Recheck both the ledger timestamp and this exact task record at the
        # authorization boundary. A fresh document must not make an old task
        # failure eligible for retry (and future-dated task records fail closed).
        hold = self.task_hold_status(
            task_id, require_task_record=True,
            max_age_seconds=MAX_RETRY_STATE_AGE_SECONDS, now=current,
        )
        if hold.get("state") != "CLEAR":
            raise RecoveryStateError("recovery_ai_global_or_task_hold_active")
        record = data["tasks"].get(task_id)
        if not isinstance(record, dict):
            raise RecoveryStateError("task recovery record missing")
        source_evidence = record.get("source_failure_evidence")
        if require_source_evidence:
            if not isinstance(source_evidence, dict):
                raise RecoveryStateError("source failure REA/Control Tower evidence missing")
            required_source_fields = {
                "task_id", "base_sha", "lease_id", "run_id",
                "queue_evidence_sha256", "worker_receipt", "worker_receipt_sha256",
                "evidence_bundle_sha256", "evidence_bundle",
            }
            if set(source_evidence) != required_source_fields:
                raise RecoveryStateError("source failure evidence schema invalid")
            worker_receipt = source_evidence.get("worker_receipt")
            worker_receipt_digest = hashlib.sha256(json.dumps(
                worker_receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest() if isinstance(worker_receipt, dict) else None
            if (
                not isinstance(worker_receipt, dict)
                or worker_receipt_digest != source_evidence.get("worker_receipt_sha256")
                or worker_receipt_digest != source_evidence.get("queue_evidence_sha256")
            ):
                raise RecoveryStateError("source worker receipt digest mismatch")
            bundle = source_evidence.get("evidence_bundle")
            if (
                source_evidence.get("task_id") != task_id
                or not isinstance(source_evidence.get("base_sha"), str)
                or not re.fullmatch(r"[0-9a-f]{40}", source_evidence["base_sha"])
                or not isinstance(source_evidence.get("lease_id"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", source_evidence["lease_id"])
                or not isinstance(source_evidence.get("run_id"), str)
                or not source_evidence["run_id"].strip()
                or any(
                    not isinstance(source_evidence.get(key), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", source_evidence[key])
                    for key in ("queue_evidence_sha256", "evidence_bundle_sha256")
                )
                or not isinstance(bundle, dict)
                or bundle.get("task_id") != task_id
                or bundle.get("base_sha") != source_evidence.get("base_sha")
                or not isinstance(bundle.get("run_nonce"), str)
                or not re.fullmatch(r"[0-9a-f]{32}", bundle["run_nonce"])
                or not isinstance(bundle.get("execution_approval"), dict)
                or not isinstance(bundle.get("rea"), dict)
                or not isinstance(bundle.get("control_tower"), dict)
                or not isinstance(bundle.get("recovery_ai"), dict)
            ):
                raise RecoveryStateError("source failure evidence invalid")
            bundle_digest = hashlib.sha256(json.dumps(
                bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
            if bundle_digest != source_evidence.get("evidence_bundle_sha256"):
                raise RecoveryStateError("source failure evidence digest mismatch")
            approval = bundle.get("execution_approval")
            rea = bundle.get("rea")
            control = bundle.get("control_tower")
            orchestration = control.get("orchestration") if isinstance(control, dict) else None
            recovery_evidence = bundle.get("recovery_ai")
            decision = (
                recovery_evidence.get("decision")
                if isinstance(recovery_evidence, dict) else None
            )
            if (
                not isinstance(approval, dict)
                or approval.get("gate") != "PASS"
                or approval.get("execution_authorized") is not True
                or approval.get("task_id") != task_id
                or approval.get("base_sha") != source_evidence.get("base_sha")
                or not isinstance(rea, dict)
                or rea.get("gate") != "PASS"
                or rea.get("mode") != "OBSERVE_ONLY"
                or rea.get("target_sha") != source_evidence.get("base_sha")
                or any(rea.get(key) is not False for key in (
                    "execution_authorized", "patch_authorized",
                    "hold_clear_authorized", "merge_deploy_authorized",
                ))
                or not isinstance(control, dict)
                or control.get("recorded") is not True
                or not isinstance(orchestration, dict)
                or (
                    orchestration.get("phase"),
                    orchestration.get("next_action"),
                ) != {
                    "HOLD": ("HOLD", "HOLD_FOR_REVIEW"),
                    "RETRY": ("RECOVER", "SCHEDULE_BOUNDED_RETRY"),
                    "REPAIR_ONCE": ("DIAGNOSE", "PREPARE_BOUNDED_REPAIR_REVIEW"),
                    "STOP_FAIL_CLOSED": ("HOLD", "HOLD_FOR_REVIEW"),
                }.get(decision.get("action"))
                or orchestration.get("allow_continue") is not False
                or orchestration.get("task_id") != task_id
                or orchestration.get("repair_executed") is not False
                or not isinstance(recovery_evidence, dict)
                or recovery_evidence.get("recorded") is not True
                or recovery_evidence.get("status") != "FAIL"
                or not isinstance(decision, dict)
                or decision.get("task_id") != task_id
                or decision.get("fingerprint") != record.get("last_fingerprint")
                or decision.get("action") != record.get("last_decision_action")
                or decision.get("reason") != record.get("last_decision_reason")
                or decision.get("consecutive_failures") != record.get("consecutive_failures")
                or decision.get("requires_human") is not (decision.get("action") == "HOLD")
            ):
                raise RecoveryStateError("source failure evidence does not match persisted Recovery AI record")
        if "held" not in record or type(record.get("held")) is not bool:
            raise RecoveryStateError("recovery hold state ambiguous")
        for counter in ("consecutive_failures", "same_fingerprint_attempts"):
            value = record.get(counter, 0)
            if type(value) is not int or value < 0:
                raise RecoveryStateError(f"{counter.replace('_', ' ')} invalid")
        fingerprint = record.get("last_fingerprint")
        if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            raise RecoveryStateError("last failure fingerprint invalid")
        category = record.get("last_category")
        if category not in FAILURE_CATEGORIES:
            raise RecoveryStateError("failure category invalid")
        failure_code = record.get("last_failure_code")
        if failure_code is not None and (
            not is_safe_failure_code(failure_code)
            or failure_code_category(failure_code) != category
        ):
            raise RecoveryStateError("failure code/category evidence mismatch")
        if not tests and not (
            category in TRANSIENT_CATEGORIES
            and failure_code is not None
            and failure_code_category(failure_code) == category
        ):
            raise RecoveryStateError("retry failing test evidence missing")
        if category == "test_regression" and not tests:
            raise RecoveryStateError("retry failing test evidence missing")
        action = record.get("last_decision_action")
        count = record["consecutive_failures"]
        same_count = record["same_fingerprint_attempts"]
        transient_attempt = record.get("last_transient_attempt", 1)
        if type(transient_attempt) is not int or transient_attempt < 1:
            raise RecoveryStateError("transient attempt invalid")

        def denied(reason: str) -> RetryAuthorization:
            return RetryAuthorization(
                task_id, False, "HOLD", reason, fingerprint, count, category,
            )

        if failure_fingerprint(
            task_id, category, tests, failure_code=failure_code,
        ) != fingerprint:
            return denied("fingerprint_mismatch")
        if record["held"] is True:
            return denied("hold_requires_explicit_resume")
        if record.get("resume_requires_review", False) is not False:
            return denied("resume_review_required")
        if count >= HOLD_AFTER_FAILURES:
            return denied("failure_threshold_reached")
        if action == "RETRY":
            if category not in TRANSIENT_CATEGORIES or transient_attempt > MAX_TRANSIENT_RETRIES:
                return denied("transient_retry_budget_exhausted")
        elif action == "REPAIR_ONCE":
            if category not in REPAIRABLE_CATEGORIES or same_count > MAX_REPAIR_ATTEMPTS_PER_FINGERPRINT:
                return denied("repair_budget_exhausted")
        else:
            return denied("failure_not_retryable")

        material = json.dumps({
            "task_id": task_id,
            "fingerprint": fingerprint,
            "category": category,
            "last_decision_action": action,
            "consecutive_failures": count,
            "same_fingerprint_attempts": same_count,
            "last_transient_attempt": transient_attempt,
            "failure_code": failure_code,
            "source_failure_evidence": (
                source_evidence if require_source_evidence else {}
            ),
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return RetryAuthorization(
            task_id, True, "RETRY_AUTHORIZED", "bounded_retry_authorized",
            fingerprint, count, category, hashlib.sha256(material).hexdigest(),
        )


    @_recovery_serialized
    def record_success(
        self, task_id: str, *, verified: bool, evidence: dict | None = None
    ) -> None:
        """Persist verified success and its exact per-run identity atomically."""
        task_id = _safe_id(task_id)
        if verified is not True:
            raise ValueError("only verified success may reset failure counters")
        if not isinstance(evidence, dict) or set(evidence) != {
            "task_id", "base_sha", "produced_sha", "run_nonce"
        }:
            raise ValueError("verified success evidence missing or invalid")
        if evidence.get("task_id") != task_id:
            raise ValueError("verified success task identity mismatch")
        if not isinstance(evidence.get("base_sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", evidence["base_sha"]):
            raise ValueError("verified success base SHA invalid")
        if not isinstance(evidence.get("produced_sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", evidence["produced_sha"]):
            raise ValueError("verified success produced SHA invalid")
        if not isinstance(evidence.get("run_nonce"), str) or not re.fullmatch(r"[0-9a-f]{32}", evidence["run_nonce"]):
            raise ValueError("verified success nonce invalid")
        data = self._read()
        if task_id not in data["tasks"]:
            record = {"consecutive_failures": 0, "same_fingerprint_attempts": 0, "held": False}
            data["tasks"][task_id] = record
        else:
            record = data["tasks"][task_id]
        if not isinstance(record, dict):
            raise RecoveryStateError("task recovery record invalid")
        if "held" not in record or type(record.get("held")) is not bool:
            raise RecoveryStateError("recovery hold state ambiguous")
        for counter in ("consecutive_failures", "same_fingerprint_attempts"):
            value = record.get(counter, 0)
            if type(value) is not int or value < 0:
                raise RecoveryStateError(f"{counter.replace('_', ' ')} invalid")
        if record["held"]:
            raise ValueError("held task requires explicit resume before success can reset state")
        record["consecutive_failures"] = 0
        record["same_fingerprint_attempts"] = 0
        record["last_success_at"] = utc_now()
        record["last_success_evidence"] = dict(evidence)
        self._write(data)

    @_recovery_serialized
    def record_independent_verification_pending_review(
        self, task_id: str, *, evidence: dict
    ) -> dict:
        """Attach exact-SHA REA evidence while preserving an existing Recovery HOLD."""
        task_id = _safe_id(task_id)
        if not isinstance(evidence, dict):
            raise ValueError("independent verification evidence must be an object")
        candidate_sha = evidence.get("candidate_sha")
        candidate_branch = evidence.get("candidate_branch")
        run_id = evidence.get("verification_run_id")
        legacy_branch = (
            isinstance(candidate_branch, str)
            and re.fullmatch(r"rea-candidate/[1-9][0-9]{0,19}", candidate_branch)
        )
        task_scoped_branch = (
            isinstance(candidate_branch, str)
            and re.fullmatch(r"rea-candidate/[1-9][0-9]{0,19}/[a-z0-9][a-z0-9._-]{2,99}", candidate_branch)
            and candidate_branch.endswith("/" + task_id)
        )
        common_invalid = (
            evidence.get("status") != "VERIFIED_PENDING_REVIEW"
            or not isinstance(candidate_sha, str)
            or not re.fullmatch(r"[0-9a-f]{40}", candidate_sha)
            or type(run_id) is not int or run_id <= 0
            or any(evidence.get(key) is not False for key in (
                "execution_authorized", "patch_authorized", "hold_clear_authorized",
                "merge_deploy_authorized",
            ))
        )
        if common_invalid or not (legacy_branch or task_scoped_branch):
            raise ValueError("independent verification evidence is invalid")
        if task_scoped_branch and (
            not isinstance(evidence.get("base_sha"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", evidence["base_sha"])
            or candidate_sha == evidence.get("base_sha")
            or not isinstance(evidence.get("lease_id"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", evidence["lease_id"])
            or not isinstance(evidence.get("run_nonce"), str)
            or not re.fullmatch(r"[0-9a-f]{32}", evidence["run_nonce"])
            or not isinstance(evidence.get("patch_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", evidence["patch_sha256"])
            or not isinstance(evidence.get("worker_produced_sha"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", evidence["worker_produced_sha"])
            or evidence.get("test_outcome") != "SUCCESS"
            or evidence.get("identity_outcome") != "SUCCESS"
            or evidence.get("risk") not in {"LOW", "MEDIUM"}
            or not isinstance(evidence.get("rea_diff_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", evidence["rea_diff_sha256"])
            or evidence.get("recovery_ai_resume_authorized") is not False
        ):
            raise ValueError("independent verification evidence is invalid")
        normalized = {
            "status": "VERIFIED_PENDING_REVIEW",
            "candidate_sha": candidate_sha,
            "candidate_branch": candidate_branch,
            "verification_run_id": run_id,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "recovery_ai_resume_authorized": False,
            "merge_deploy_authorized": False,
        }
        if task_scoped_branch:
            normalized.update({
                key: evidence[key] for key in (
                    "base_sha", "lease_id", "run_nonce", "patch_sha256",
                    "worker_produced_sha", "test_outcome", "identity_outcome",
                    "risk", "rea_diff_sha256",
                )
            })
            normalized["recovery_ai_resume_authorized"] = False
        data = self._read()
        if task_id not in data["tasks"]:
            # Verification itself is not task completion. Create a dedicated
            # review HOLD without incrementing failure counters or fabricating
            # a task failure category.
            record = {
                "consecutive_failures": 0,
                "same_fingerprint_attempts": 0,
                "fingerprints": [],
                "held": True,
                "hold_reason": "independent_verification_pending_review",
                "hold_category": "independent_verification",
                "last_decision_action": "HOLD",
                "last_decision_reason": "human_review_required",
                "updated_at": utc_now(),
            }
            data["tasks"][task_id] = record
        else:
            record = data["tasks"][task_id]
            # Never reinterpret an existing null/incomplete record as a new task.
            if not isinstance(record, dict):
                raise RecoveryStateError("task recovery record invalid")
            if "held" not in record or type(record.get("held")) is not bool:
                raise RecoveryStateError("recovery hold state ambiguous")
        if not isinstance(record, dict):
            raise RecoveryStateError("task recovery record invalid")
        if record.get("held") is not True:
            record["held"] = True
            record["hold_reason"] = "independent_verification_pending_review"
            record["hold_category"] = "independent_verification"
            record["last_decision_action"] = "HOLD"
            record["last_decision_reason"] = "human_review_required"
        previous = record.get("independent_verification")
        if previous is not None and previous != normalized:
            raise RecoveryStateError("conflicting independent verification evidence")
        record["independent_verification"] = normalized
        record["review_state"] = "HUMAN_REVIEW_REQUIRED"
        record["updated_at"] = utc_now()
        # Deliberately leave held, failure counters, and resume-review fields unchanged.
        self._write(data)
        return dict(normalized)

    @_recovery_serialized
    def save_checkpoint(self, task_id: str, checkpoint_id: str, *, verified: bool) -> None:
        task_id = _safe_id(task_id)
        checkpoint_id = _safe_id(checkpoint_id)
        if verified is not True:
            raise ValueError("only a verified checkpoint can be saved")
        data = self._read()
        data["checkpoint"] = {
            "task_id": task_id, "checkpoint_id": checkpoint_id,
            "verified": True, "saved_at": utc_now(),
        }
        self._write(data)

    def resumable_checkpoint(self) -> dict | None:
        checkpoint = self._read().get("checkpoint")
        if checkpoint is None:
            return None
        if (
            not isinstance(checkpoint, dict)
            or checkpoint.get("verified") is not True
            or not isinstance(checkpoint.get("task_id"), str)
            or not isinstance(checkpoint.get("checkpoint_id"), str)
        ):
            raise RecoveryStateError("checkpoint is not verified")
        return dict(checkpoint)

    @_recovery_serialized
    def resume_held_task(self, task_id: str, *, cause_fixed: bool) -> None:
        task_id = _safe_id(task_id)
        if cause_fixed is not True:
            raise ValueError("explicit confirmation that the cause is fixed is required")
        data = self._read()
        record = data["tasks"].get(task_id)
        if not isinstance(record, dict) or record.get("held") is not True:
            raise ValueError("task is not held")
        record["held"] = False
        record["consecutive_failures"] = 0
        record["resumed_at"] = utc_now()
        record["resume_requires_review"] = True
        self._write(data)

    @_recovery_serialized
    def request_resume_review_for_goal_hold(self, task_id: str, *, cause_fixed: bool) -> None:
        """Stage review for a Goal-only HELD task without fabricating a Recovery hold."""
        task_id = _safe_id(task_id)
        if cause_fixed is not True:
            raise ValueError("explicit confirmation that the cause is fixed is required")
        data = self._read()
        record = data["tasks"].get(task_id)
        if not isinstance(record, dict) or record.get("held") is not False:
            raise ValueError("Recovery AI task must already be explicitly unheld")
        if record.get("resume_requires_review", False) is not False:
            raise ValueError("Recovery AI task already has a pending or ambiguous resume review")
        record["resumed_at"] = utc_now()
        record["resume_requires_review"] = True
        self._write(data)

    @_recovery_serialized
    def confirm_resume_review(self, task_id: str, *, reviewed: bool) -> None:
        """Acknowledge the required post-resume review before a held task can run."""
        task_id = _safe_id(task_id)
        if reviewed is not True:
            raise ValueError("explicit resume review confirmation is required")
        data = self._read()
        record = data["tasks"].get(task_id)
        if not isinstance(record, dict) or record.get("held") is not False:
            raise ValueError("task must be explicitly resumed before review")
        if record.get("resume_requires_review") is not True:
            raise ValueError("task has no pending resume review")
        record["resume_requires_review"] = False
        record["resume_reviewed_at"] = utc_now()
        self._write(data)

    def aggregate_hold_status(self) -> dict:
        """Return the aggregate durable HOLD state across all Recovery AI tasks.

        Any held task or task awaiting post-resume review blocks autonomous work.
        Malformed records are errors so callers can fail closed.
        """
        data = self._read()
        updated_at = data.get("state_updated_at")
        if not isinstance(updated_at, str) or not updated_at.strip():
            raise RecoveryStateError("recovery state freshness marker missing")
        blocked_task_ids = []
        for task_id, record in data["tasks"].items():
            if not isinstance(task_id, str) or not task_id.strip() or not isinstance(record, dict):
                raise RecoveryStateError("recovery task state invalid")
            if "held" not in record or not isinstance(record.get("held"), bool):
                raise RecoveryStateError("recovery hold state ambiguous")
            review = record.get("resume_requires_review", False)
            if not isinstance(review, bool):
                raise RecoveryStateError("recovery resume-review state ambiguous")
            if record["held"] or review:
                blocked_task_ids.append(task_id)
        blocked_task_ids.sort()
        return {
            "state": "ACTIVE" if blocked_task_ids else "CLEAR",
            "blocked_task_ids": blocked_task_ids,
            "state_updated_at": data.get("state_updated_at"),
        }

    def task_hold_status(
        self, task_id: str, *, require_task_record: bool = False,
        max_age_seconds: int | None = None, now: datetime | None = None,
    ) -> dict:
        """Return a task-scoped HOLD while preserving global security stops.

        Every persisted task record is structurally validated. Ordinary task
        holds remain isolated, but a security_violation remains a global brake.
        """
        task_id = _safe_id(task_id)
        data = self._read()
        updated_at = data.get("state_updated_at")
        if not isinstance(updated_at, str) or not updated_at.strip():
            raise RecoveryStateError("recovery state freshness marker missing")

        tasks = data["tasks"]
        if type(require_task_record) is not bool:
            raise RecoveryStateError("task record requirement invalid")
        if max_age_seconds is not None:
            if type(max_age_seconds) is not int or max_age_seconds <= 0:
                raise RecoveryStateError("recovery freshness limit invalid")
            record = tasks.get(task_id)
            if require_task_record and not isinstance(record, dict):
                raise RecoveryStateError("recovery task record missing")
            if not isinstance(record, dict):
                raise RecoveryStateError("recovery task record invalid")
            current = now or datetime.now(timezone.utc)
            if current.tzinfo is None:
                raise RecoveryStateError("recovery freshness clock must be timezone-aware")
            for label, value in (("document", updated_at), ("task", record.get("updated_at"))):
                if not isinstance(value, str) or not value.strip():
                    raise RecoveryStateError("recovery " + label + " freshness marker missing")
                try:
                    parsed = datetime.fromisoformat(value)
                except ValueError:
                    raise RecoveryStateError("recovery " + label + " freshness timestamp invalid") from None
                if parsed.tzinfo is None:
                    raise RecoveryStateError("recovery " + label + " freshness timestamp invalid")
                age = (current - parsed).total_seconds()
                if age > max_age_seconds or age < -MAX_RETRY_FUTURE_SKEW_SECONDS:
                    raise RecoveryStateError("recovery " + label + " state stale or future-dated")
        blocked_task_ids = []
        for stored_task_id, record in tasks.items():
            if not isinstance(stored_task_id, str) or not stored_task_id.strip():
                raise RecoveryStateError("recovery task state invalid")
            _safe_id(stored_task_id)
            if not isinstance(record, dict):
                raise RecoveryStateError("task recovery record invalid")
            if "held" not in record or not isinstance(record.get("held"), bool):
                raise RecoveryStateError("recovery hold state ambiguous")
            review = record.get("resume_requires_review", False)
            if not isinstance(review, bool):
                raise RecoveryStateError("recovery resume-review state ambiguous")
            if stored_task_id == task_id and (record["held"] or review):
                blocked_task_ids.append(stored_task_id)
            # Security violations remain global even when another task is evaluated.
            if record.get("hold_category") == "security_violation" or (
                record["held"] and record.get("last_category") == "security_violation"
            ):
                blocked_task_ids.append(stored_task_id)

        blocked_task_ids = sorted(set(blocked_task_ids))
        return {
            "state": "ACTIVE" if blocked_task_ids else "CLEAR",
            "blocked_task_ids": blocked_task_ids,
            "state_updated_at": updated_at,
        }

    def task_status(self, task_id: str) -> dict:
        task_id = _safe_id(task_id)
        record = self._read()["tasks"].get(task_id, {})
        if not isinstance(record, dict):
            raise RecoveryStateError("task recovery record invalid")
        # Return a copy, not a mutable reference to internal state.
        return dict(record)


def elapsed_seconds(started_at: str, resumed_at: str) -> float:
    """Calculate recovery duration from timezone-aware ISO timestamps."""
    start = datetime.fromisoformat(started_at)
    end = datetime.fromisoformat(resumed_at)
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("timestamps must include a timezone")
    seconds = (end - start).total_seconds()
    if seconds < 0:
        raise ValueError("resume time precedes failure time")
    return round(seconds, 3)
