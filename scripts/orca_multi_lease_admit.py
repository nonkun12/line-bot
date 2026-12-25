"""Fail-closed atomic admission of the three signed trial tasks."""
from __future__ import annotations
import copy, json, os, re
from typing import Any
from scripts.orca_approval_verifier import ApprovalVerificationError, verify_ed25519_approval
from scripts.orca_github_multi_lease_store import GitHubMultiLeaseStateStore, MultiLeaseStoreError
from scripts.orca_multi_lease_queue import MultiLeaseError, validate_state
from scripts.orca_state_branch_guard import OrcaStateBranchGuardError, require_protected_branch
from scripts.orca_multi_lease_recovery import PARENT_TASK_IDS, _failed_parent_evidence

class AdmissionError(ValueError):
    """A signed task batch cannot be safely admitted."""

_ALLOWED_TASK_FIELDS = {"task_id", "base_sha", "allowed_paths", "instruction_sha256"}
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_ALLOWED_TRIAL_TASK_IDS = frozenset({
    "task-refill-read-json-test-20261102",
    "proposal-generator-unknown-goal-status-exclusion-regression-20261125",
    "queue-progress-rejects-whitespace-only-task-id-20261204",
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
    task_id = task.get("task_id")
    is_recovery_child = isinstance(task_id, str) and re.fullmatch(
        r"(task-refill-read-json-test-20261102|proposal-generator-unknown-goal-status-exclusion-regression-20261125|queue-progress-rejects-whitespace-only-task-id-20261204)-r[1-9][0-9]{0,19}a[1-9][0-9]{0,3}",
        task_id,
    ) is not None
    if task_id not in _ALLOWED_TRIAL_TASK_IDS and not is_recovery_child:
        raise AdmissionError("admission_task_not_in_three_worker_trial")
    matches = [item for item in catalog["tasks"]
               if isinstance(item, dict) and item.get("id") == task.get("task_id")]
    if len(matches) != 1:
        raise AdmissionError("admission_catalog_task_missing_or_ambiguous")
    entry = matches[0]
    if is_recovery_child:
        parent_id = entry.get("recovery_parent_task_id")
        if (parent_id not in PARENT_TASK_IDS
                or not re.fullmatch(re.escape(parent_id) + r"-r[1-9][0-9]{0,19}a[1-9][0-9]{0,3}", task_id)
                or entry.get("recovery_requires_human_approval") is not True):
            raise AdmissionError("recovery_child_lineage_invalid")
        try:
            receipt = _failed_parent_evidence(state, parent_id)
        except ValueError as exc:
            raise AdmissionError(str(exc)) from None
        if (entry.get("recovery_source_lease_id") != receipt.get("lease_id")
                or entry.get("recovery_source_evidence_sha256") != receipt.get("evidence_sha256")
                or entry.get("recovery_decision_fingerprint") != receipt.get("recovery_ai_hold", {}).get("fingerprint")
                or not isinstance(entry.get("recovery_evidence_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", entry["recovery_evidence_sha256"])
                or not isinstance(entry.get("recovery_queue_ref_sha"), str)
                or not re.fullmatch(r"[0-9a-f]{40}", entry["recovery_queue_ref_sha"])
                or type(entry.get("recovery_queue_revision")) is not int
                or f"recovery_hold_evidence_sha256={entry['recovery_evidence_sha256']}" not in entry.get("instruction", "")):
            raise AdmissionError("recovery_parent_evidence_mismatch")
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
    lineage = {}
    if is_recovery_child:
        lineage = {
            "recovery_parent_task_id": entry["recovery_parent_task_id"],
            "recovery_source_lease_id": entry["recovery_source_lease_id"],
            "recovery_source_evidence_sha256": entry["recovery_source_evidence_sha256"],
            "recovery_decision_fingerprint": entry["recovery_decision_fingerprint"],
            "recovery_evidence_sha256": entry["recovery_evidence_sha256"],
            "recovery_queue_revision": entry["recovery_queue_revision"],
            "recovery_queue_ref_sha": entry["recovery_queue_ref_sha"],
            "recovery_human_approved_readmission": True,
        }
    return {**queued, **lineage, "approval": copy.deepcopy(approval)}

def admit_batch(*, tasks, approvals, catalog, expected_base_sha, public_keys, store,
                expected_queue_ref_sha: str | None = None,
                expected_queue_revision: int | None = None,
                github_token: str | None = None,
                repository: str | None = None) -> str:
    """Validate exactly three task-bound approvals, then CAS-commit once."""
    if not isinstance(tasks, list) or len(tasks) != 3:
        raise AdmissionError("admission_batch_must_contain_exactly_three_tasks")
    if not isinstance(approvals, list) or len(approvals) != 3:
        raise AdmissionError("admission_batch_must_contain_exactly_three_approvals")
    task_ids = [item.get("task_id") if isinstance(item, dict) else None for item in tasks]
    if any(not isinstance(value, str) for value in task_ids) or len(set(task_ids)) != 3:
        raise AdmissionError("admission_batch_task_set_mismatch")
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise AdmissionError("admission_catalog_invalid")
    is_recovery_batch = set(task_ids) != _ALLOWED_TRIAL_TASK_IDS
    if is_recovery_batch:
        child_pattern = (
            r"(?:task-refill-read-json-test-20261102|"
            r"proposal-generator-unknown-goal-status-exclusion-regression-20261125|"
            r"queue-progress-rejects-whitespace-only-task-id-20261204)"
            r"-r[1-9][0-9]{0,19}a[1-9][0-9]{0,3}"
        )
        if any(not re.fullmatch(child_pattern, task_id) for task_id in task_ids):
            raise AdmissionError("admission_batch_task_set_mismatch")
        catalog_rows = [row for row in catalog.get("tasks", []) if isinstance(row, dict)]
        parent_by_child = {
            row.get("id"): row.get("recovery_parent_task_id")
            for row in catalog_rows if row.get("id") in task_ids
        }
        suffixes = {task_id.rsplit("-r", 1)[-1] for task_id in task_ids}
        if (set(parent_by_child) != set(task_ids)
                or set(parent_by_child.values()) != set(PARENT_TASK_IDS)
                or len(suffixes) != 1
                or any(not re.fullmatch(r"[1-9][0-9]{0,19}a[1-9][0-9]{0,3}", suffix) for suffix in suffixes)
                or any(task_id != parent_by_child[task_id] + "-r" + task_id.rsplit("-r", 1)[-1]
                       for task_id in task_ids)):
            raise AdmissionError("admission_recovery_batch_lineage_mismatch")
    elif set(task_ids) != _ALLOWED_TRIAL_TASK_IDS:
        raise AdmissionError("admission_batch_task_set_mismatch")
    approval_ids = [item.get("approval_id") if isinstance(item, dict) else None
                    for item in approvals]
    if any(not isinstance(value, str) or not value.strip() for value in approval_ids):
        raise AdmissionError("approval_id_invalid")
    if len(set(approval_ids)) != 3:
        raise AdmissionError("admission_batch_duplicate_approval_id")
    ref_sha, state = store.load()
    if is_recovery_batch and (
        expected_queue_ref_sha != ref_sha
        or expected_queue_revision != state.get("revision")
    ):
        raise AdmissionError("recovery_source_queue_snapshot_stale")
    if is_recovery_batch:
        if not isinstance(github_token, str) or not github_token.strip() or not isinstance(repository, str) or not repository.strip():
            raise AdmissionError("recovery_source_github_identity_missing")
        try:
            from scripts.orca_github_run_provenance import authenticate_parent_source_run
            from scripts.orca_multi_lease_recovery import build_recovery_readback, verify_recovery_hold_readback
            attestation = authenticate_parent_source_run(
                state, token=github_token, repository=repository)
            evidence, hold = build_recovery_readback(
                state=state, queue_ref_sha=ref_sha, repository=repository,
                source_run_attestation=attestation)
            if not verify_recovery_hold_readback(evidence=evidence, hold=hold, state=state):
                raise ValueError("recovery_hold_readback_invalid")
        except Exception:
            raise AdmissionError("recovery_source_run_or_hold_revalidation_failed") from None
        child_rows = [
            row for row in catalog.get("tasks", [])
            if isinstance(row, dict) and row.get("id") in task_ids
        ]
        if (len(child_rows) != 3
                or any(row.get("recovery_queue_ref_sha") != expected_queue_ref_sha
                       or row.get("recovery_queue_revision") != expected_queue_revision
                       or row.get("recovery_evidence_sha256") != hold.get("evidence_sha256")
                       for row in child_rows)):
            raise AdmissionError("recovery_child_queue_snapshot_binding_mismatch")
    replace_ids = set()
    if not is_recovery_batch:
        # Legacy admission may replace only exact stale, never-attempted queued rows.
        # Failed/attempted rows are immutable and must use a Recovery AI child ID.
        existing_by_id = {}
        for row in state["tasks"]:
            task_id = row.get("task_id")
            if task_id in _ALLOWED_TRIAL_TASK_IDS:
                existing_by_id.setdefault(task_id, []).append(row)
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

def _json_env_array(name):
    """Decode one admission array and report its exact input stage safely."""
    try:
        value = json.loads(os.environ.get(name, ""))
    except (TypeError, ValueError):
        raise AdmissionError(name.lower() + "_invalid_json") from None
    if not isinstance(value, list):
        raise AdmissionError(name.lower() + "_must_be_array")
    return value

def main() -> int:
    try:
        tasks = _json_env_array("ORCA_MULTI_LEASE_ADMISSION_TASKS_JSON")
        approvals = _json_env_array("ORCA_MULTI_LEASE_ADMISSION_APPROVALS_JSON")
        public_keys = _json_env("ORCA_APPROVAL_PUBLIC_KEYS_JSON")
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
        branch = os.environ.get("ORCA_STATE_BRANCH", "orca-state")
        require_protected_branch(repository=repository, branch=branch, token=token)
        store = GitHubMultiLeaseStateStore(token=token, repository=repository,
            branch=branch, path=os.environ.get("ORCA_MULTI_LEASE_STATE_PATH",
                                               "state/multi-lease-queue.json"))
        expected_queue_ref_sha = os.environ.get("ORCA_RECOVERY_SOURCE_QUEUE_REF_SHA")
        expected_queue_revision_raw = os.environ.get("ORCA_RECOVERY_SOURCE_QUEUE_REVISION")
        expected_queue_revision = None
        if expected_queue_revision_raw is not None:
            try:
                expected_queue_revision = int(expected_queue_revision_raw)
            except ValueError:
                raise AdmissionError("recovery_source_queue_revision_invalid") from None
        commit_sha = admit_batch(tasks=tasks, approvals=approvals, catalog=catalog,
            expected_base_sha=base_sha, public_keys=public_keys, store=store,
            expected_queue_ref_sha=expected_queue_ref_sha,
            expected_queue_revision=expected_queue_revision,
            github_token=token, repository=repository)
        print(json.dumps({"status":"ADMITTED","task_ids":[t["task_id"] for t in tasks],
            "queue_commit_sha":commit_sha,"atomic_batch_size":3,
            "workers_started":False,"execution_authorized":False,
            "patch_authorized":False,"merge_deploy_authorized":False}, sort_keys=True))
        return 0
    except Exception as exc:
        safe = (AdmissionError, ApprovalVerificationError, MultiLeaseError,
                MultiLeaseStoreError, OrcaStateBranchGuardError)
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
                    accepted = payload.get("accepted_permissions")
                    if isinstance(accepted, str):
                        diagnostic["accepted_permissions"] = accepted[:240]
                    request_id = payload.get("github_request_id")
                    if isinstance(request_id, str):
                        diagnostic["github_request_id"] = request_id[:120]
                    scopes = payload.get("oauth_scopes")
                    if isinstance(scopes, str):
                        diagnostic["oauth_scopes"] = scopes[:240]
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
            "exception_type": type(exc).__name__,
            "workers_started":False,"queue_write_authorized":False,
            "execution_authorized":False,"patch_authorized":False,
            "merge_deploy_authorized":False}
        if diagnostic:
            output["diagnostic"] = diagnostic
        print(json.dumps(output, sort_keys=True))
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
