import hashlib, json
import pytest
from scripts.verify_runtime_task_resume_admission import verify_runtime_task_admission

TASK="review-coverage-gap-14d64a3a45"
SHA="fc26d3bd23aec73757c842334351a976eb4f286a"
FP="b29eb57299f546a22d3fbdd88cab5a12d3cc8e745fdc95f07c0b6feb04a17c25"
PATH="tests/test_line_development_worker_v2.py"
INSTRUCTION=("自律ポリシー test-only-append-v1 による限定テストタスクです。"
"tests/test_line_development_worker_v2.py の末尾に、has_python_compile_failure (scripts/line_development_worker_v2.py:1190) の境界条件を検証する新しいpytest test関数を1つだけ追記してください。"
"作業前に既存テスト・fixture・間接カバレッジを確認し、重複または不確実ならファイルを変更せずNO_CHANGEとして理由を報告してください。"
"既存の関数・assert・fixture・parametrize・classは変更、削除、改名、移動禁止。"
"変更可能なのは指定テストファイル1つだけで、実装コード・workflow・catalog・stateは禁止。"
"ネットワーク、シークレット、外部プロセス、マージ、デプロイは禁止。"
"テストは決定的かつローカルで完結させ、ファイル操作が必要ならpytestのtmp_path内に限定してください。")

def fixture(root):
    task={"id":TASK,"instruction":INSTRUCTION,"allowed_paths":[PATH],"execution_approved":True}
    cat={"version":1,"tasks":[task]}
    raw=json.dumps(cat,ensure_ascii=False,separators=(",",":")).encode()
    (root/"autonomous-loop-policy-runtime-catalog.json").write_bytes(raw)
    (root/"autonomous-loop-policy-runtime-queue.json").write_text(json.dumps({"version":1,"tasks":[task]}),encoding="utf-8")
    adm={"version":1,"status":"POLICY_ADMITTED","policy_version":"test-only-append-v1",
      "admitted_task_id":TASK,"admitted_allowed_path":PATH,"admitted_catalog_sha256":hashlib.sha256(raw).hexdigest(),
      "base_sha":SHA,"execution_scope":"one_test_file_append_only","persistent_catalog_modified":False,
      "durable_state_modified":False,"held_tasks_resumed":False}
    (root/"autonomous-loop-policy-admission.json").write_text(json.dumps(adm),encoding="utf-8")
    run={"id":48227906614,"run_attempt":1,"path":".github/workflows/distributed-autonomous-loop.yml",
      "conclusion":"failure","event":"workflow_dispatch","head_sha":SHA,"repository":{"full_name":"nonkun12/line-bot"}}
    state={"recovery_ai":{"tasks":{TASK:{"held":True,"last_fingerprint":FP}}}}
    return run,state,f"MINIMAL_LOOP:HALT task={TASK}\n{FP}\n"

def test_admitted_runtime_task_is_reduced_to_exact_one_task(tmp_path):
    run,state,log=fixture(tmp_path)
    result=verify_runtime_task_admission(task_id=TASK,expected_failure_run_id=48227906614,failure_run=run,failure_log=log,durable_state=state,artifact_dir=tmp_path)
    assert result["tasks"]==[{"id":TASK,"instruction":INSTRUCTION,"allowed_paths":[PATH],"execution_approved":True}]

@pytest.mark.parametrize("mutation",["wrong_id","wrong_run_id","wrong_sha","wrong_policy","catalog_digest","path_expansion","instruction_change","approval_removed","not_held","fingerprint_mismatch"])
def test_rejects_unbound_or_tampered_evidence(tmp_path,mutation):
    run,state,log=fixture(tmp_path); task_id=TASK
    if mutation=="wrong_id": task_id="review-coverage-gap-aaaaaaaaaa"
    elif mutation=="wrong_run_id": run["id"]=48227906615\n    elif mutation=="wrong_sha": run["head_sha"]="a"*40
    elif mutation=="wrong_policy":
        p=tmp_path/"autonomous-loop-policy-admission.json"; d=json.loads(p.read_text()); d["policy_version"]="other"; p.write_text(json.dumps(d))
    elif mutation=="catalog_digest":
        p=tmp_path/"autonomous-loop-policy-runtime-catalog.json"; p.write_text(p.read_text()+" ")
    elif mutation=="path_expansion":
        p=tmp_path/"autonomous-loop-policy-runtime-queue.json"; d=json.loads(p.read_text()); d["tasks"][0]["allowed_paths"]=[PATH,"scripts/"]; p.write_text(json.dumps(d))
    elif mutation=="instruction_change":
        p=tmp_path/"autonomous-loop-policy-runtime-catalog.json"; d=json.loads(p.read_text()); d["tasks"][0]["instruction"]+=" altered"; p.write_text(json.dumps(d))
    elif mutation=="approval_removed":
        p=tmp_path/"autonomous-loop-policy-runtime-queue.json"; d=json.loads(p.read_text()); d["tasks"][0]["execution_approved"]=False; p.write_text(json.dumps(d))
    elif mutation=="not_held": state["recovery_ai"]["tasks"][TASK]["held"]=False
    elif mutation=="fingerprint_mismatch": log=log.replace(FP,"0"*64)
    with pytest.raises(ValueError):
        verify_runtime_task_admission(task_id=task_id,expected_failure_run_id=48227906614,failure_run=run,failure_log=log,durable_state=state,artifact_dir=tmp_path)

def test_rejects_duplicate_task_id_in_runtime_queue(tmp_path):
    run,state,log=fixture(tmp_path); p=tmp_path/"autonomous-loop-policy-runtime-queue.json"
    d=json.loads(p.read_text()); d["tasks"].append(dict(d["tasks"][0])); p.write_text(json.dumps(d))
    with pytest.raises(ValueError,match="exactly one"):
        verify_runtime_task_admission(task_id=TASK,expected_failure_run_id=48227906614,failure_run=run,failure_log=log,durable_state=state,artifact_dir=tmp_path)
