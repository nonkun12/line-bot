"""Deterministic, fail-closed recovery controller for the autonomous loop.

This module intentionally does not call an LLM, run shell commands, apply patches,
merge, or deploy. It records sanitized incident metadata and returns a bounded
recovery decision for a separately guarded caller to enforce.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from core.loop_failure_codes import is_safe_failure_code


SCHEMA_VERSION = 1
HOLD_AFTER_FAILURES = 3
MAX_TRANSIENT_RETRIES = 2
MAX_REPAIR_ATTEMPTS_PER_FINGERPRINT = 1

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


def failure_fingerprint(task_id: str, category: str, failing_tests: Iterable[str] = ()) -> str:
    task_id = _safe_id(task_id)
    if category not in FAILURE_CATEGORIES:
        category = "unknown"
    payload = json.dumps(
        {"task_id": task_id, "category": category, "failing_tests": _normalized_tests(failing_tests)},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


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

    def __init__(self, path: str | Path, *, approval_verifier=None):
        self.path = Path(path)
        self._approval_verifier = approval_verifier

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
        fingerprint = failure_fingerprint(task_id, category, tests)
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

    def clear_approved_r1_hold_only(self, task_id: str, *, approval_record: dict) -> None:
        """Clear only the exact r1 HOLD with the immutable OWNER approval receipt."""
        expected_task_id = "agent-events-empty-payload-immutable-20261230-r1"
        expected_body = (
            "HOLD解除承認: agent-events-empty-payload-immutable-20261230-r1 のHOLD解除と、"
            "r2タスク1件の単独LOOP実行を承認します（2026-12-31）"
        )
        if task_id != expected_task_id:
            raise ValueError("approved HOLD clear is restricted to the exact r1 task ID")
        if not isinstance(approval_record, dict) or set(approval_record) != {
            "repository", "issue_number", "comment_id", "author_login",
            "author_association", "body", "created_at",
        }:
            raise ValueError("OWNER approval record is missing or malformed")
        if (
            approval_record.get("repository") != "nonkun12/line-bot"
            or approval_record.get("issue_number") != 2615
            or approval_record.get("comment_id") != 8233742553
            or approval_record.get("author_login") != "nonkun12"
            or approval_record.get("author_association") != "OWNER"
            or approval_record.get("body", "").rstrip("\n") != expected_body
        ):
            raise ValueError("OWNER approval record does not match the authorized r1 receipt")
        if not self._live_r1_approval_matches(approval_record, expected_body):
            raise ValueError("live GitHub OWNER approval verification failed")
        created_at = approval_record.get("created_at")
        if not isinstance(created_at, str):
            raise ValueError("OWNER approval timestamp is missing")
        try:
            parsed = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("OWNER approval timestamp is invalid") from exc
        if parsed.tzinfo is None or parsed.astimezone(timezone.utc).date().isoformat() != "2026-12-30":
            raise ValueError("OWNER approval timestamp is outside the authorized window")
        data = self._read()
        record = data["tasks"].get(expected_task_id)
        if not isinstance(record, dict):
            raise ValueError("the exact r1 task record is missing")
        if record.get("held") is False and self._has_approved_r1_hold_exception(expected_task_id, record):
            return
        if record.get("held") is not True:
            raise ValueError("the exact r1 task is not currently held")
        if record.get("hold_category") != "security_violation":
            raise ValueError("the exact r1 task does not have the approved security HOLD")
        if record.get("hold_clear_approval") is not None:
            raise ValueError("the exact r1 HOLD already has a clear receipt")
        # Preserve failure counters, fingerprints, failure provenance and categories.
        record["held"] = False
        record["hold_clear_approval"] = {
            "repository": approval_record["repository"],
            "issue_number": approval_record["issue_number"],
            "comment_id": approval_record["comment_id"],
            "author_login": approval_record["author_login"],
            "author_association": approval_record["author_association"],
            "body_sha256": hashlib.sha256(expected_body.encode("utf-8")).hexdigest(),
            "created_at": created_at,
            "decision": "CLEAR_HOLD_ONLY",
        }
        record["hold_cleared_at"] = utc_now()
        self._write(data)

    def _live_r1_approval_matches(self, approval: dict, expected_body: str) -> bool:
        """Re-fetch the immutable GitHub comment; unavailable verification fails closed."""
        if self._approval_verifier is not None:
            try:
                return self._approval_verifier(dict(approval)) is True
            except Exception:
                return False
        try:
            result = subprocess.run(
                ["gh", "api", "repos/nonkun12/line-bot/issues/comments/8233742553"],
                check=True, capture_output=True, text=True, timeout=10,
            )
            comment = json.loads(result.stdout)
            user = comment.get("user") or {}
            return (
                comment.get("id") == 8233742553
                and (comment.get("issue_url") or "").endswith("/issues/2615")
                and user.get("login") == "nonkun12"
                and comment.get("author_association") == "OWNER"
                and comment.get("body", "").rstrip("\n") == expected_body
                and comment.get("created_at") == approval.get("created_at")
            )
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, json.JSONDecodeError):
            return False

    def _has_approved_r1_hold_exception(self, task_id: str, record: dict) -> bool:
        receipt = record.get("hold_clear_approval")
        body = (
            "HOLD解除承認: agent-events-empty-payload-immutable-20261230-r1 のHOLD解除と、"
            "r2タスク1件の単独LOOP実行を承認します（2026-12-31）"
        )
        if not (
            task_id == "agent-events-empty-payload-immutable-20261230-r1"
            and record.get("held") is False
            and isinstance(receipt, dict)
            and receipt.get("repository") == "nonkun12/line-bot"
            and receipt.get("issue_number") == 2615
            and receipt.get("comment_id") == 8233742553
            and receipt.get("author_login") == "nonkun12"
            and receipt.get("author_association") == "OWNER"
            and receipt.get("decision") == "CLEAR_HOLD_ONLY"
            and receipt.get("body_sha256") == hashlib.sha256(body.encode("utf-8")).hexdigest()
            and isinstance(receipt.get("created_at"), str)
        ):
            return False
        approval = {
            "repository": receipt["repository"],
            "issue_number": receipt["issue_number"],
            "comment_id": receipt["comment_id"],
            "author_login": receipt["author_login"],
            "author_association": receipt["author_association"],
            "body": body,
            "created_at": receipt["created_at"],
        }
        return self._live_r1_approval_matches(approval, body)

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
            approved_r1_exception = self._has_approved_r1_hold_exception(task_id, record)
            security_hold = (
                record.get("hold_category") == "security_violation"
                or (record["held"] and record.get("last_category") == "security_violation")
            )
            if (record["held"] and not approved_r1_exception) or (security_hold and not approved_r1_exception) or review:
                blocked_task_ids.append(task_id)
        blocked_task_ids.sort()
        return {
            "state": "ACTIVE" if blocked_task_ids else "CLEAR",
            "blocked_task_ids": blocked_task_ids,
            "state_updated_at": data.get("state_updated_at"),
        }

    def task_hold_status(self, task_id: str) -> dict:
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
            approved_r1_exception = self._has_approved_r1_hold_exception(stored_task_id, record)
            if stored_task_id == task_id and (
                (record["held"] and not approved_r1_exception) or review
            ):
                blocked_task_ids.append(stored_task_id)
            # Security violations remain global even when another task is evaluated.
            if not approved_r1_exception and (
                record.get("hold_category") == "security_violation" or (
                    record["held"] and record.get("last_category") == "security_violation"
                )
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
