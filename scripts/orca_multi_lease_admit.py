"""Fail-closed atomic admission of the three signed trial tasks."""
from __future__ import annotations
import base64, copy, hashlib, json, os, re, urllib.parse, urllib.request
from datetime import datetime, timezone
from typing import Any
from scripts.orca_approval_verifier import ApprovalVerificationError, verify_ed25519_approval
from scripts.orca_github_multi_lease_store import (GitHubMultiLeaseStateStore, MultiLeaseStateConflict, MultiLeaseStoreError)
from scripts.orca_multi_lease_queue import (MultiLeaseError, logical_task_id, readmit_failed_tasks, validate_state)
from scripts.orca_state_branch_guard import OrcaStateBranchGuardError, require_protected_branch
from scripts.recovery_ai import (MAX_RETRY_FUTURE_SKEW_SECONDS, MAX_RETRY_STATE_AGE_SECONDS, RecoveryStore, RecoveryStateError)

class AdmissionError(ValueError):
    """A signed task batch cannot be safely admitted."""

def _verify_canonical_recovery_snapshot(store, expected_recovery: dict[str, Any]) -> None:
    """Re-read the canonical branch immediately before the Orca queue commit."""
    token = getattr(store, "token", None)
    repository = getattr(store, "repository", None)
    if not isinstance(token, str) or not token.strip() or not isinstance(repository, str):
        raise AdmissionError("recovery_ai_remote_snapshot_credentials_missing")
    route = (
        "https://api.github.com/repos/"
        + urllib.parse.quote(repository, safe="/")
        + "/contents/.autonomous-loop-state.json?ref=autonomous-loop-state"
    )
    request = urllib.request.Request(route, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "orca-recovery-ai-snapshot-guard",
    })
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            document = json.loads(response.read(1_000_000).decode("utf-8"))
        if document.get("encoding") != "base64" or not isinstance(document.get("content"), str):
            raise ValueError("canonical ledger encoding invalid")
        raw = base64.b64decode("".join(document["content"].split()), validate=True)
        durable = json.loads(raw.decode("utf-8"))
        current_recovery = durable.get("recovery_ai") if isinstance(durable, dict) else None
    except Exception:
        raise AdmissionError("recovery_ai_remote_snapshot_unavailable") from None
    if not isinstance(current_recovery, dict) or current_recovery != expected_recovery:
        raise AdmissionError("recovery_ai_snapshot_changed")


def _catalog_entry(*, catalog: dict[str, Any], logical_id: str) -> dict[str, Any]:
    """Return the one catalog-approved entry bound to a logical task id."""
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise AdmissionError("admission_catalog_invalid")
    matches = [
        item for item in catalog["tasks"]
        if isinstance(item, dict) and item.get("id") == logical_id
    ]
    if len(matches) != 1:
        raise AdmissionError("retry_catalog_task_missing_or_ambiguous")
    entry = matches[0]
    if entry.get("execution_approved") is not True:
        raise AdmissionError("retry_catalog_execution_not_approved")
    instruction, paths = entry.get("instruction"), entry.get("allowed_paths")
    if not isinstance(instruction, str) or not instruction.strip():
        raise AdmissionError("retry_catalog_instruction_invalid")
    if not isinstance(paths, list) or not paths or any(
        not isinstance(path, str) or not path.startswith("tests/")
        or ".." in path.split("/") or "*" in path or "\\" in path
        for path in paths
    ):
        raise AdmissionError("retry_catalog_path_scope_mismatch")
    return {
        "instruction_sha256": hashlib.sha256(instruction.encode()).hexdigest(),
        "allowed_paths": list(paths),
    }


def _validate_retry_source_run_binding(
    source: dict[str, Any], receipt: dict[str, Any], *,
    expected_source_run_id: str | None, expected_source_sha: str | None,
) -> None:
    """Bind a failed receipt to its exact worker run, not the workflow attempt number."""
    if expected_source_run_id is None and expected_source_sha is None:
        return
    if (
        not isinstance(expected_source_run_id, str)
        or not re.fullmatch(r"[1-9][0-9]{0,19}", expected_source_run_id)
        or not isinstance(expected_source_sha, str) or not _SHA40.fullmatch(expected_source_sha)
        or source.get("base_sha") != expected_source_sha
        or receipt.get("base_sha") != expected_source_sha
        or receipt.get("run_id") != expected_source_run_id
    ):
        raise AdmissionError("retry_source_run_identity_mismatch")


def _validate_three_source_worker_run_ids(
    expected_source_run_ids: dict[str, str], logical_ids: list[str],
) -> None:
    """Require one distinct real numeric Actions Run ID for each failed task."""
    if (
        not isinstance(expected_source_run_ids, dict)
        or set(expected_source_run_ids) != set(logical_ids)
    ):
        raise AdmissionError("retry_source_worker_run_batch_mismatch")
    worker_run_ids = list(expected_source_run_ids.values())
    if (
        len(worker_run_ids) != 3
        or any(
            not isinstance(value, str)
            or not re.fullmatch(r"[1-9][0-9]{0,19}", value)
            for value in worker_run_ids
        )
        or len(set(worker_run_ids)) != 3
    ):
        raise AdmissionError("retry_source_worker_run_batch_mismatch")


def readmit_failed_batch(
    *, store, recovery_store: RecoveryStore, tasks: list[dict[str, Any]],
    approvals: list[dict[str, Any]], catalog: dict[str, Any],
    expected_base_sha: str, public_keys: dict[str, str], now=None,
    expected_source_run_ids: dict[str, str] | None = None,
    expected_source_sha: str | None = None,
) -> str:
    """Re-admit exactly three failed tasks in one CAS commit, fail-closed.

    ``tasks`` carries ``logical_task_id`` (catalog-bound) and a fresh unique
    ``attempt_id`` per retry. Failed tasks, leases, results and REA evidence stay
    untouched; only new attempt records are appended. Recovery AI classification
    and retry budget are re-checked at commit time, and each approval is bound
    to the unique attempt identity so it can be used once.
    """
    if not isinstance(recovery_store, RecoveryStore):
        raise AdmissionError("recovery_store_required")
    if not isinstance(tasks, list) or len(tasks) != 3:
        raise AdmissionError("retry_batch_must_contain_three_tasks")
    if not isinstance(approvals, list) or len(approvals) != 3:
        raise AdmissionError("retry_batch_must_contain_three_approvals")
    if not isinstance(expected_base_sha, str) or not _SHA40.fullmatch(expected_base_sha):
        raise AdmissionError("admission_expected_base_sha_invalid")
    if not isinstance(public_keys, dict) or not public_keys:
        raise AdmissionError("approval_public_keys_missing")
    current = now or datetime.now(timezone.utc)
    if not isinstance(current, datetime) or current.tzinfo is None:
        raise AdmissionError("timezone_aware_time_required")
    current = current.astimezone(timezone.utc)
    logical_ids = [item.get("logical_task_id") if isinstance(item, dict) else None for item in tasks]
    attempt_ids = [item.get("attempt_id") if isinstance(item, dict) else None for item in tasks]
    if (
        len(set(logical_ids)) != 3 or len(set(attempt_ids)) != 3
        or any(not isinstance(value, str) or not value.strip() for value in logical_ids + attempt_ids)
    ):
        raise AdmissionError("retry_batch_identity_invalid")
    if expected_source_run_ids is not None:
        _validate_three_source_worker_run_ids(
            expected_source_run_ids, logical_ids,
        )
    ref_sha, state = store.load()
    validate_state(state)
    # Recovery AI has one canonical durable source: autonomous-loop-state/
    # .autonomous-loop-state.json. The Orca queue branch stores lease/task
    # history only; it must not carry a second, potentially stale copy.
    try:
        local_recovery = recovery_store._read()
    except RecoveryStateError:
        raise AdmissionError("recovery_ai_state_unreadable") from None
    if (
        not isinstance(local_recovery, dict)
        or local_recovery.get("schema_version") != 1
        or not isinstance(local_recovery.get("tasks"), dict)
        or "checkpoint" not in local_recovery
    ):
        raise AdmissionError("recovery_ai_state_invalid")
    if state["global_hold"] is not False:
        raise AdmissionError("multi_lease_global_hold_active")
    if state["emergency_stop"] is not False:
        raise AdmissionError("multi_lease_emergency_stop_active")
    by_logical = {}
    for row in state["tasks"]:
        # Only immutable failed records may be retry sources; new retry attempts
        # share the logical id and must never be mistaken for a source failure.
        if row.get("status") != "failed":
            continue
        try:
            logical = logical_task_id(row)
        except MultiLeaseError:
            raise AdmissionError("retry_existing_task_identity_invalid") from None
        by_logical.setdefault(logical, []).append(row)
    known_attempts = {row["task_id"] for row in state["tasks"]} | set(attempt_ids)
    if len(known_attempts) != len(state["tasks"]) + len(attempt_ids):
        raise AdmissionError("retry_attempt_id_collision")

    prepared = []
    for item, approval in zip(tasks, approvals):
        logical_id = item["logical_task_id"]
        attempt_id = item["attempt_id"]
        source_task_id = item.get("source_task_id")
        sources = [row for row in by_logical.get(logical_id, [])
                   if row.get("task_id") == source_task_id]
        if len(sources) != 1:
            raise AdmissionError("retry_source_failed_attempt_missing_or_ambiguous")
        source = sources[0]
        if source.get("status") != "failed" or source.get("active_lease_id") is not None:
            raise AdmissionError("retry_task_not_failed")
        source_receipts = [
            receipt for receipt in state.get("results", [])
            if isinstance(receipt, dict)
            and receipt.get("task_id") == source.get("task_id")
            and receipt.get("status") == "failed"
        ]
        if len(source_receipts) != 1:
            raise AdmissionError("retry_source_failure_receipt_missing_or_ambiguous")
        source_receipt = source_receipts[0]
        expected_worker_run_id = (
            expected_source_run_ids.get(logical_id)
            if isinstance(expected_source_run_ids, dict) else None
        )
        if expected_source_run_ids is not None and (
            set(expected_source_run_ids) != set(logical_ids)
            or not isinstance(item.get("source_worker_run_id"), str)
            or item.get("source_worker_run_id") != expected_worker_run_id
        ):
            raise AdmissionError("retry_source_worker_run_batch_mismatch")
        _validate_retry_source_run_binding(
            source, source_receipt,
            expected_source_run_id=expected_worker_run_id,
            expected_source_sha=expected_source_sha,
        )
        recovery_record = recovery_store.task_status(logical_id)
        evidence_binding = recovery_record.get("source_failure_evidence")
        if (
            not isinstance(evidence_binding, dict)
            or evidence_binding.get("task_id") != logical_id
            or evidence_binding.get("base_sha") != source.get("base_sha")
            or evidence_binding.get("lease_id") != source_receipt.get("lease_id")
            or evidence_binding.get("run_id") != source_receipt.get("run_id")
            or evidence_binding.get("queue_evidence_sha256") != source_receipt.get("evidence_sha256")
        ):
            raise AdmissionError("retry_source_rea_control_evidence_mismatch")
        evidence_bundle = evidence_binding.get("evidence_bundle")
        evidence_digest = evidence_binding.get("evidence_bundle_sha256")
        if (
            not isinstance(evidence_bundle, dict)
            or not isinstance(evidence_digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", evidence_digest)
            or hashlib.sha256(json.dumps(
                evidence_bundle, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")).hexdigest() != evidence_digest
            or evidence_bundle.get("task_id") != logical_id
            or evidence_bundle.get("base_sha") != source.get("base_sha")
            or item.get("source_evidence_sha256") != evidence_digest
        ):
            raise AdmissionError("retry_source_evidence_digest_mismatch")
        try:
            task_updated = datetime.fromisoformat(
                str(recovery_record.get("updated_at", "")).replace("Z", "+00:00")
            )
            receipt_recorded = datetime.fromisoformat(
                str(source_receipt.get("recorded_at", "")).replace("Z", "+00:00")
            )
            ledger_updated = datetime.fromisoformat(
                str(local_recovery.get("state_updated_at", "")).replace("Z", "+00:00")
            )
        except ValueError:
            raise AdmissionError("retry_source_timestamp_invalid") from None
        if any(value.tzinfo is None for value in (task_updated, receipt_recorded, ledger_updated)):
            raise AdmissionError("retry_source_timestamp_timezone_missing")
        task_updated = task_updated.astimezone(timezone.utc)
        receipt_recorded = receipt_recorded.astimezone(timezone.utc)
        ledger_updated = ledger_updated.astimezone(timezone.utc)
        task_age = (current - task_updated).total_seconds()
        receipt_age = (current - receipt_recorded).total_seconds()
        # The queue receipt and Recovery AI task record are written by
        # separate components; their timestamps are not a reliable total
        # ordering. Validate each independently against the canonical ledger
        # timestamp and freshness window instead of comparing them to each other.
        if (
            task_updated > ledger_updated
            or receipt_recorded > ledger_updated
            or task_age < -MAX_RETRY_FUTURE_SKEW_SECONDS
            or task_age > MAX_RETRY_STATE_AGE_SECONDS
            or receipt_age < -MAX_RETRY_FUTURE_SKEW_SECONDS
            or receipt_age > MAX_RETRY_STATE_AGE_SECONDS
        ):
            raise AdmissionError("retry_source_failure_record_stale_or_out_of_order")
        if item.get("base_sha") != expected_base_sha:
            raise AdmissionError("retry_base_sha_mismatch")
        catalog_fields = _catalog_entry(catalog=catalog, logical_id=logical_id)
        decision = recovery_store.issue_retry_authorization(
            logical_id, failing_tests=item.get("failing_tests", ()),
            now=current, require_source_evidence=True,
        )
        if decision.authorized is not True:
            raise AdmissionError("retry_not_authorized:" + decision.reason)
        if item.get("retry_authorization_id") != decision.authorization_id:
            raise AdmissionError("retry_authorization_identity_mismatch")
        retry_task = {
            "task_id": attempt_id,
            "logical_task_id": logical_id,
            "source_task_id": source["task_id"],
            "retry_authorization_id": decision.authorization_id,
            "base_sha": expected_base_sha,
            "allowed_paths": catalog_fields["allowed_paths"],
            "instruction_sha256": catalog_fields["instruction_sha256"],
            "source_evidence_sha256": evidence_digest,
            "source_worker_run_id": item.get("source_worker_run_id"),
            "status": "queued", "attempts": 0, "max_attempts": 1,
            "active_lease_id": None,
        }
        try:
            verify_ed25519_approval(
                approval, retry_task, public_keys, now=current,
            )
        except ApprovalVerificationError as exc:
            raise AdmissionError("retry_approval_rejected:" + str(exc)) from None
        authorization = {
            "task_id": logical_id,
            "source_task_id": source["task_id"],
            "retry_authorization_id": decision.authorization_id,
            "action": decision.action,
            "reason": decision.reason,
            "fingerprint": decision.fingerprint,
            "category": decision.category,
            "consecutive_failures": decision.consecutive_failures,
            "authorization_id": decision.authorization_id,
        }
        prepared.append({
            "source_task_id": source["task_id"],
            "retry_task_id": attempt_id,
            "attempt_id": attempt_id,
            "logical_task_id": logical_id,
            "base_sha": expected_base_sha,
            "approval": copy.deepcopy(approval),
            "failing_tests": item.get("failing_tests", ()),
            "retry_authorization_id": decision.authorization_id,
            "allowed_paths": catalog_fields["allowed_paths"],
            "instruction_sha256": catalog_fields["instruction_sha256"],
            "source_evidence_sha256": evidence_digest,
            "source_worker_run_id": item.get("source_worker_run_id"),
            "authorization": authorization,
        })

    def approve(approval: dict[str, Any], task: dict[str, Any]) -> bool:
        try:
            return verify_ed25519_approval(approval, task, public_keys, now=current) is True
        except ApprovalVerificationError:
            return False

    def authorize(item: dict[str, Any], source: dict[str, Any], authorization: dict[str, Any]) -> bool:
        decision = recovery_store.issue_retry_authorization(
            logical_task_id(source), failing_tests=item.get("failing_tests", ()),
            now=current, require_source_evidence=True,
        )
        return (
            decision.authorized is True
            and item.get("retry_authorization_id") == decision.authorization_id
            and decision.action == authorization.get("action")
            and decision.authorization_id == authorization.get("authorization_id")
            and decision.fingerprint == authorization.get("fingerprint")
            and decision.category == authorization.get("category")
        )

    try:
        updated = readmit_failed_tasks(
            state, expected_revision=state["revision"], readmissions=prepared,
            approval_verifier=approve, recovery_authorizer=authorize, now=current,
        )
    except MultiLeaseError as exc:
        raise AdmissionError(str(exc)) from None
    # Re-check every authorization and the canonical remote Recovery AI
    # ledger after queue preflight, immediately before the queue CAS commit.
    for item in tasks:
        latest = recovery_store.issue_retry_authorization(
            item["logical_task_id"],
            failing_tests=item.get("failing_tests", ()),
            now=current, require_source_evidence=True,
        )
        if latest.authorized is not True or latest.authorization_id != item.get("retry_authorization_id"):
            raise AdmissionError("retry_authorization_changed_before_commit")
    if isinstance(store, GitHubMultiLeaseStateStore):
        _verify_canonical_recovery_snapshot(store, local_recovery)
    try:
        return store.commit(expected_ref_sha=ref_sha, new_state=updated)
    except MultiLeaseStateConflict:
        # A stale snapshot fails closed; the caller must re-read, never re-run.
        raise AdmissionError("retry_cas_conflict") from None
    except MultiLeaseStoreError as exc:
        raise AdmissionError(str(exc)) from None


_ALLOWED_TASK_FIELDS = {"task_id", "base_sha", "allowed_paths", "instruction_sha256"}
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_ALLOWED_TRIAL_TASK_IDS = frozenset({
    "task-refill-cli-test-20261102",
    "catalog-exhaustion-analyzer-main-fail-closed-20261105",
    "chain-job-ai-rejects-more-than-max-results-20261127",
})

def build_queued_task(*, task: dict[str, Any], approval: dict[str, Any],
                      catalog: dict[str, Any], expected_base_sha: str,
                      public_keys: dict[str, str], state: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(task, dict) or set(task) != _ALLOWED_TASK_FIELDS:
        raise AdmissionError("admission_task_fields_invalid")
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise AdmissionError("admission_catalog_invalid")
    if not isinstance(expected_base_sha, str) or not _SHA40.fullmatch(expected_base_sha):
        raise AdmissionError("admission_expected_base_sha_invalid")
    if task.get("base_sha") != expected_base_sha:
        raise AdmissionError("admission_base_sha_mismatch")
    if task.get("task_id") not in _ALLOWED_TRIAL_TASK_IDS:
        raise AdmissionError("admission_task_not_in_three_worker_trial")
    matches = [item for item in catalog["tasks"]
               if isinstance(item, dict) and item.get("id") == task.get("task_id")]
    if len(matches) != 1:
        raise AdmissionError("admission_catalog_task_missing_or_ambiguous")
    entry = matches[0]
    if entry.get("execution_approved") is not True:
        raise AdmissionError("admission_catalog_execution_not_approved")
    instruction, paths = entry.get("instruction"), entry.get("allowed_paths")
    if not isinstance(instruction, str) or not instruction.strip():
        raise AdmissionError("admission_catalog_instruction_invalid")
    if not isinstance(paths, list) or not paths or task.get("allowed_paths") != paths:
        raise AdmissionError("admission_catalog_path_scope_mismatch")
    if any(not isinstance(p, str) or not p.startswith("tests/") or ".." in p.split("/")
           or "*" in p or "\\\\" in p for p in paths):
        raise AdmissionError("admission_test_scope_only")
    import hashlib
    if task.get("instruction_sha256") != hashlib.sha256(instruction.encode()).hexdigest():
        raise AdmissionError("admission_instruction_digest_mismatch")
    if not isinstance(task.get("task_id"), str) or not task["task_id"].strip():
        raise AdmissionError("admission_task_id_invalid")
    validate_state(state)
    if state["global_hold"] is not False:
        raise AdmissionError("multi_lease_global_hold_active")
    if state["emergency_stop"] is not False:
        raise AdmissionError("multi_lease_emergency_stop_active")
    approval_id = approval.get("approval_id") if isinstance(approval, dict) else None
    if not isinstance(approval_id, str) or not approval_id.strip():
        raise AdmissionError("approval_id_invalid")
    if any(isinstance(row.get("approval"), dict)
           and row["approval"].get("approval_id") == approval_id for row in state["tasks"]):
        raise AdmissionError("approval_replay_detected")
    queued = {**task, "status": "queued", "attempts": 0,
              "max_attempts": 1, "active_lease_id": None}
    try:
        verify_ed25519_approval(approval, queued, public_keys)
    except ApprovalVerificationError as exc:
        raise AdmissionError("approval_rejected:" + str(exc)) from None
    return {**queued, "approval": copy.deepcopy(approval)}

def admit_batch(*, tasks, approvals, catalog, expected_base_sha, public_keys, store) -> str:
    """Validate exactly three task-bound approvals, then CAS-commit once."""
    if not isinstance(tasks, list) or len(tasks) != 3:
        raise AdmissionError("admission_batch_must_contain_exactly_three_tasks")
    if not isinstance(approvals, list) or len(approvals) != 3:
        raise AdmissionError("admission_batch_must_contain_exactly_three_approvals")
    task_ids = [item.get("task_id") if isinstance(item, dict) else None for item in tasks]
    if len(set(task_ids)) != 3 or set(task_ids) != _ALLOWED_TRIAL_TASK_IDS:
        raise AdmissionError("admission_batch_task_set_mismatch")
    approval_ids = [item.get("approval_id") if isinstance(item, dict) else None
                    for item in approvals]
    if any(not isinstance(value, str) or not value.strip() for value in approval_ids):
        raise AdmissionError("approval_id_invalid")
    if len(set(approval_ids)) != 3:
        raise AdmissionError("admission_batch_duplicate_approval_id")
    ref_sha, state = store.load()
    # Re-admission may replace only the exact stale, never-attempted trial rows.
    # Never overwrite active, leased, attempted, current-base, or unrelated work.
    existing_by_id = {}
    for row in state["tasks"]:
        task_id = row.get("task_id")
        if task_id in _ALLOWED_TRIAL_TASK_IDS:
            existing_by_id.setdefault(task_id, []).append(row)
    replace_ids = set()
    for task_id in _ALLOWED_TRIAL_TASK_IDS:
        matches = existing_by_id.get(task_id, [])
        if len(matches) > 1:
            raise AdmissionError("multi_lease_existing_trial_task_ambiguous")
        if not matches:
            continue
        row = matches[0]
        if row.get("base_sha") == expected_base_sha:
            raise AdmissionError("multi_lease_task_already_exists")
        if (row.get("status") != "queued" or row.get("attempts") != 0
                or row.get("active_lease_id") is not None):
            raise AdmissionError("multi_lease_existing_trial_task_not_replaceable")
        replace_ids.add(task_id)
    queued_by_id = {}
    for task, approval in zip(tasks, approvals):
        queued_by_id[task["task_id"]] = build_queued_task(
            task=task, approval=approval, catalog=catalog,
            expected_base_sha=expected_base_sha, public_keys=public_keys, state=state)
    updated = copy.deepcopy(state)
    if replace_ids:
        updated["tasks"] = [
            row for row in updated["tasks"]
            if row.get("task_id") not in replace_ids
        ]
    updated["tasks"].extend(queued_by_id[task_id] for task_id in task_ids)
    updated["revision"] += 1
    validate_state(updated)
    return store.commit(expected_ref_sha=ref_sha, new_state=updated)

def _json_env(name):
    try:
        value = json.loads(os.environ.get(name, ""))
    except (TypeError, ValueError):
        raise AdmissionError(name.lower() + "_invalid_json") from None
    if not isinstance(value, dict):
        raise AdmissionError(name.lower() + "_must_be_object")
    return value

def main() -> int:
    try:
        tasks = json.loads(os.environ.get("ORCA_MULTI_LEASE_ADMISSION_TASKS_JSON", ""))
        approvals = json.loads(os.environ.get("ORCA_MULTI_LEASE_ADMISSION_APPROVALS_JSON", ""))
        public_keys = _json_env("ORCA_APPROVAL_PUBLIC_KEYS_JSON")
        if not isinstance(tasks, list) or not isinstance(approvals, list):
            raise AdmissionError("admission_batch_inputs_must_be_arrays")
        catalog_path = os.environ.get("AUTONOMOUS_LOOP_TASK_CATALOG",
                                      ".github/autonomous-loop-task-catalog.json")
        with open(catalog_path, encoding="utf-8") as handle:
            catalog = json.load(handle)
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
        base_sha = os.environ.get("GITHUB_SHA", "").strip()
        if not token or not repository:
            raise AdmissionError("github_runtime_identity_missing")
        if not _SHA40.fullmatch(base_sha):
            raise AdmissionError("github_base_sha_invalid")
        # Both durable ledgers must reject unprotected direct writes. The
        # canonical Recovery AI ledger is read from autonomous-loop-state;
        # protecting only the Orca queue branch leaves a cross-workflow race.
        require_protected_branch(
            repository=repository, branch="autonomous-loop-state", token=token,
        )
        branch = os.environ.get("ORCA_STATE_BRANCH", "orca-state")
        require_protected_branch(repository=repository, branch=branch, token=token)
        store = GitHubMultiLeaseStateStore(token=token, repository=repository,
            branch=branch, path=os.environ.get("ORCA_MULTI_LEASE_STATE_PATH",
                                               "state/multi-lease-queue.json"))
        mode = os.environ.get("ORCA_MULTI_LEASE_ADMISSION_MODE", "initial").strip().lower()
        if mode == "retry":
            recovery_path = os.environ.get("ORCA_RECOVERY_AI_STATE_PATH", "").strip()
            if not recovery_path or not os.path.isfile(recovery_path):
                raise AdmissionError("recovery_ai_state_missing")
            recovery_store = RecoveryStore(recovery_path)
            commit_sha = readmit_failed_batch(tasks=tasks, approvals=approvals, catalog=catalog,
                expected_base_sha=base_sha, public_keys=public_keys, store=store,
                recovery_store=recovery_store,
                expected_source_run_ids=_json_env("EXPECTED_SOURCE_RUN_IDS_JSON")
                    if os.environ.get("EXPECTED_SOURCE_RUN_IDS_JSON") else None,
                expected_source_sha=os.environ.get("EXPECTED_SOURCE_SHA") or None)
            task_ids = [t["attempt_id"] for t in tasks]
            status = "READMITTED"
        elif mode == "initial":
            commit_sha = admit_batch(tasks=tasks, approvals=approvals, catalog=catalog,
                expected_base_sha=base_sha, public_keys=public_keys, store=store)
            task_ids = [t["task_id"] for t in tasks]
            status = "ADMITTED"
        else:
            raise AdmissionError("admission_mode_invalid")
        print(json.dumps({"status":status,"task_ids":task_ids,
            "queue_commit_sha":commit_sha,"atomic_batch_size":3,
            "workers_started":False,"execution_authorized":False,
            "patch_authorized":False,"merge_deploy_authorized":False}, sort_keys=True))
        if mode == "retry" and os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                output.write("retry_admitted=true" + chr(10))
                output.write("repair_authorized=false" + chr(10))
                output.write("execution_authorized=false" + chr(10))
                output.write("status=READMITTED" + chr(10))
                output.write("atomic_batch_size=3" + chr(10))
        return 0
    except Exception as exc:
        safe = (AdmissionError, ApprovalVerificationError, MultiLeaseError,
                MultiLeaseStoreError, OrcaStateBranchGuardError, RecoveryStateError)
        raw_reason = str(exc) if isinstance(exc, safe) else "multi_lease_admission_failed"
        diagnostic = None
        # Preserve bounded GitHub API diagnostics. The previous character
        # whitelist erased HTTP status/message details and hid the write failure.
        match = re.fullmatch(
            r"(github_api_[a-z_]+_http_([0-9]{3}))(?::({.*}))?",
            raw_reason,
        )
        if match and isinstance(exc, MultiLeaseStoreError):
            reason = match.group(1)
            if match.group(3):
                try:
                    payload = json.loads(match.group(3))
                except (TypeError, ValueError):
                    payload = {}
                if isinstance(payload, dict):
                    diagnostic = {}
                    message = payload.get("message")
                    if isinstance(message, str):
                        diagnostic["github_message"] = message[:240]
                    docs = payload.get("documentation_url")
                    if isinstance(docs, str) and docs.startswith("https://docs.github.com/"):
                        diagnostic["documentation_url"] = docs[:300]
                    errors = payload.get("errors")
                    if isinstance(errors, list):
                        safe_errors = []
                        for item in errors[:3]:
                            if isinstance(item, dict):
                                row = {key: item[key][:160] for key in
                                       ("resource", "field", "code", "message")
                                       if isinstance(item.get(key), str)}
                                if row:
                                    safe_errors.append(row)
                        if safe_errors:
                            diagnostic["github_errors"] = safe_errors
                    if not diagnostic:
                        diagnostic = None
        else:
            reason = raw_reason if re.fullmatch(r"[a-z0-9_]{1,120}", raw_reason) else "multi_lease_admission_blocked"
        output = {"status":"BLOCKED","reason_code":reason,
            "workers_started":False,"queue_write_authorized":False,
            "execution_authorized":False,"patch_authorized":False,
            "merge_deploy_authorized":False}
        if diagnostic:
            output["diagnostic"] = diagnostic
        print(json.dumps(output, sort_keys=True))
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
