"""Task-bound admission handoff for an already-claimed Orca worker."""
from __future__ import annotations
import hashlib, hmac, json, os, re
from pathlib import Path
from typing import Any

def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")

def create_worker_proof(*, task: dict[str, Any], instruction: str, allowed_paths: list[str], catalog_bytes: bytes, base_sha: str) -> tuple[str, dict[str, Any]]:
    lease, approval, task_id = task.get("orca_lease"), task.get("approval"), task.get("task_id")
    if not isinstance(lease, dict) or not all(isinstance(lease.get(k), str) and lease[k] for k in ("lease_id", "owner", "run_id")):
        raise ValueError("orca_admission_lease_invalid")
    if not isinstance(approval, dict) or not approval:
        raise ValueError("orca_admission_approval_missing")
    if not isinstance(task_id, str) or not task_id or not re.fullmatch(r"[0-9a-f]{40}", base_sha):
        raise ValueError("orca_admission_task_identity_invalid")
    payload = {"schema":"orca-worker-admission-v1","task_id":task_id,"base_sha":base_sha,
        "instruction_sha256":hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
        "allowed_paths":list(allowed_paths),"catalog_sha256":hashlib.sha256(catalog_bytes).hexdigest(),
        "lease_id":lease["lease_id"],"owner":lease["owner"],"run_id":lease["run_id"],
        "approval":approval,"approval_sha256":hashlib.sha256(_canonical(approval)).hexdigest()}
    key = os.urandom(32).hex()
    return key, {"payload":payload,"mac":hmac.new(bytes.fromhex(key),_canonical(payload),hashlib.sha256).hexdigest()}

def verify_worker_proof(*, proof_path: str, key: str, evidence_sha: str, queued_tasks: list[dict[str, Any]], catalog_tasks: list[dict[str, Any]], catalog_bytes: bytes, expected_lease_id: str, expected_lease_owner: str, expected_lease_run_id: str) -> dict[str, Any]:
    try:
        proof=json.loads(Path(proof_path).read_text(encoding="utf-8")); payload,mac=proof["payload"],proof["mac"]
        expected=hmac.new(bytes.fromhex(key),_canonical(payload),hashlib.sha256).hexdigest()
    except Exception:
        raise ValueError("orca_admission_proof_unavailable_or_invalid") from None
    if not isinstance(payload,dict) or not isinstance(mac,str) or not hmac.compare_digest(mac,expected):
        raise ValueError("orca_admission_proof_authentication_failed")
    if (payload.get("schema")!="orca-worker-admission-v1" or payload.get("base_sha")!=evidence_sha
        or os.environ.get("GITHUB_SHA",evidence_sha)!=evidence_sha
        or payload.get("catalog_sha256")!=hashlib.sha256(catalog_bytes).hexdigest()
        or len(queued_tasks)!=1 or not isinstance(queued_tasks[0],dict)):
        raise ValueError("orca_admission_proof_scope_mismatch")
    task_id=payload.get("task_id"); queued=queued_tasks[0]
    matches=[t for t in catalog_tasks if isinstance(t,dict) and t.get("id")==task_id]
    if (len(matches)!=1 or queued.get("id")!=task_id
        or queued.get("instruction")!=matches[0].get("instruction")
        or queued.get("allowed_paths")!=matches[0].get("allowed_paths")
        or matches[0].get("execution_approved") is not True
        or payload.get("instruction_sha256")!=hashlib.sha256(str(matches[0].get("instruction","")).encode("utf-8")).hexdigest()
        or payload.get("allowed_paths")!=matches[0].get("allowed_paths")):
        raise ValueError("orca_admission_catalog_or_queue_mismatch")
    approval=payload.get("approval")
    if not isinstance(approval,dict) or hashlib.sha256(_canonical(approval)).hexdigest()!=payload.get("approval_sha256"):
        raise ValueError("orca_admission_approval_digest_mismatch")
    try:
        public_keys=json.loads(os.environ.get("ORCA_APPROVAL_PUBLIC_KEYS_JSON",""))
        from scripts.orca_approval_verifier import verify_ed25519_approval
        verify_ed25519_approval(approval, {"task_id":task_id,"base_sha":evidence_sha,
            "allowed_paths":payload["allowed_paths"],"instruction_sha256":payload["instruction_sha256"]}, public_keys)
    except Exception:
        raise ValueError("orca_admission_ed25519_approval_invalid") from None
    actual_lease = (payload.get("lease_id"), payload.get("owner"), payload.get("run_id"))
    expected_lease = (expected_lease_id, expected_lease_owner, expected_lease_run_id)
    if (
        not all(isinstance(value, str) and value.strip() for value in expected_lease)
        or not all(isinstance(value, str) and value.strip() for value in actual_lease)
        or actual_lease != expected_lease
    ):
        raise ValueError("orca_admission_lease_binding_mismatch")
    workflow_run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
    workflow_actor = os.environ.get("GITHUB_ACTOR", "").strip()
    workflow_owner_prefix = "github-actions:" + workflow_actor + ":" if workflow_actor else ""
    proof_owner = payload.get("owner")
    if (
        not workflow_run_id
        or not workflow_owner_prefix
        or not isinstance(proof_owner, str)
        or not proof_owner.startswith(workflow_owner_prefix)
        or not proof_owner[len(workflow_owner_prefix):].strip()
        or payload.get("run_id") != workflow_run_id
    ):
        raise ValueError("orca_admission_workflow_identity_mismatch")
    return matches[0]
