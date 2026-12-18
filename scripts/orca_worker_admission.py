"""Task-bound, process-local admission handoff for verified Orca workers."""
from __future__ import annotations
import hashlib, hmac, json, os, re
from pathlib import Path
from typing import Any
def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode("utf-8")
def create_worker_proof(*,task:dict[str,Any],instruction:str,allowed_paths:list[str],catalog_bytes:bytes,base_sha:str)->tuple[str,dict[str,Any]]:
    lease,approval,task_id=task.get("orca_lease"),task.get("approval"),task.get("task_id")
    if not isinstance(lease,dict) or not all(isinstance(lease.get(k),str) and lease[k] for k in ("lease_id","owner","run_id")): raise ValueError("orca_admission_lease_invalid")
    if not isinstance(approval,dict) or not approval: raise ValueError("orca_admission_approval_missing")
    if not isinstance(task_id,str) or not task_id or not re.fullmatch(r"[0-9a-f]{40}",base_sha): raise ValueError("orca_admission_task_identity_invalid")
    payload={"schema":"orca-worker-admission-v1","task_id":task_id,"base_sha":base_sha,"instruction_sha256":hashlib.sha256(instruction.encode()).hexdigest(),"allowed_paths":list(allowed_paths),"catalog_sha256":hashlib.sha256(catalog_bytes).hexdigest(),"lease_id":lease["lease_id"],"owner":lease["owner"],"run_id":lease["run_id"],"approval_sha256":hashlib.sha256(_canonical(approval)).hexdigest()}
    key=os.urandom(32).hex(); proof={"payload":payload,"mac":hmac.new(bytes.fromhex(key),_canonical(payload),hashlib.sha256).hexdigest()}
    return key,proof
def verify_worker_proof(*,proof_path:str,key:str,evidence_sha:str,queued_tasks:list[dict[str,Any]],catalog_tasks:list[dict[str,Any]],catalog_bytes:bytes)->dict[str,Any]:
    try:
        proof=json.loads(Path(proof_path).read_text(encoding="utf-8")); payload,mac=proof["payload"],proof["mac"]
        expected=hmac.new(bytes.fromhex(key),_canonical(payload),hashlib.sha256).hexdigest()
    except Exception: raise ValueError("orca_admission_proof_unavailable_or_invalid") from None
    if not isinstance(payload,dict) or not isinstance(mac,str) or not hmac.compare_digest(mac,expected): raise ValueError("orca_admission_proof_authentication_failed")
    if payload.get("schema")!="orca-worker-admission-v1" or payload.get("base_sha")!=evidence_sha or os.environ.get("GITHUB_SHA",evidence_sha)!=evidence_sha or payload.get("catalog_sha256")!=hashlib.sha256(catalog_bytes).hexdigest() or len(queued_tasks)!=1 or not isinstance(queued_tasks[0],dict): raise ValueError("orca_admission_proof_scope_mismatch")
    queued=queued_tasks[0]; task_id=payload.get("task_id"); matches=[t for t in catalog_tasks if isinstance(t,dict) and t.get("id")==task_id]
    if len(matches)!=1 or queued.get("id")!=task_id or queued.get("instruction")!=matches[0].get("instruction") or queued.get("allowed_paths")!=matches[0].get("allowed_paths") or matches[0].get("execution_approved") is not True or payload.get("instruction_sha256")!=hashlib.sha256(str(matches[0].get("instruction","")).encode()).hexdigest() or payload.get("allowed_paths")!=matches[0].get("allowed_paths"): raise ValueError("orca_admission_catalog_or_queue_mismatch")
    return matches[0]
