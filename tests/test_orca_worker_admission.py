from __future__ import annotations
import json
from pathlib import Path
import pytest
from scripts.orca_worker_admission import create_worker_proof, verify_worker_proof
BASE = "a" * 40
INSTRUCTION = "Run bounded test task"
PATHS = ["tests/test_example.py"]
CATALOG = {"tasks": [{"id":"task-a","instruction":INSTRUCTION,"allowed_paths":PATHS,"execution_approved":True}]}
def _proof(tmp_path: Path):
    catalog_bytes = json.dumps(CATALOG, sort_keys=True).encode()
    task = {"task_id":"task-a","base_sha":BASE,"approval":{"task_id":"task-a","base_sha":BASE,"signature":"verified-upstream"},"orca_lease":{"lease_id":"lease-a","owner":"worker-a","run_id":"run-a"}}
    key, proof = create_worker_proof(task=task,instruction=INSTRUCTION,allowed_paths=PATHS,catalog_bytes=catalog_bytes,base_sha=BASE)
    path=tmp_path/"proof.json"; path.write_text(json.dumps(proof),encoding="utf-8")
    return key,path,[{"id":"task-a","instruction":INSTRUCTION,"allowed_paths":PATHS}],catalog_bytes
def test_valid_task_bound_orca_proof_accepts_exact_catalog_queue(tmp_path):
    key,path,queue,catalog_bytes=_proof(tmp_path)
    result=verify_worker_proof(proof_path=str(path),key=key,evidence_sha=BASE,queued_tasks=queue,catalog_tasks=CATALOG["tasks"],catalog_bytes=catalog_bytes)
    assert result["id"]=="task-a"
def test_orca_proof_rejects_tampering(tmp_path):
    key,path,queue,catalog_bytes=_proof(tmp_path); proof=json.loads(path.read_text()); proof["payload"]["task_id"]="task-b"; path.write_text(json.dumps(proof))
    with pytest.raises(ValueError,match="authentication_failed"): verify_worker_proof(proof_path=str(path),key=key,evidence_sha=BASE,queued_tasks=queue,catalog_tasks=CATALOG["tasks"],catalog_bytes=catalog_bytes)
@pytest.mark.parametrize("change",["sha","queue","catalog"])
def test_orca_proof_rejects_scope_mismatch(tmp_path,change):
    key,path,queue,catalog_bytes=_proof(tmp_path)
    if change=="sha": expected="b"*40
    else: expected=BASE
    if change=="queue": queue=[{"id":"task-a","instruction":"changed","allowed_paths":PATHS}]
    if change=="catalog": catalog_bytes += b" "
    with pytest.raises(ValueError): verify_worker_proof(proof_path=str(path),key=key,evidence_sha=expected,queued_tasks=queue,catalog_tasks=CATALOG["tasks"],catalog_bytes=catalog_bytes)
def test_orca_proof_rejects_missing_key(tmp_path):
    _,path,queue,catalog_bytes=_proof(tmp_path)
    with pytest.raises(ValueError): verify_worker_proof(proof_path=str(path),key="",evidence_sha=BASE,queued_tasks=queue,catalog_tasks=CATALOG["tasks"],catalog_bytes=catalog_bytes)
