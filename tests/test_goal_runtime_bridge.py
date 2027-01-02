import json
from pathlib import Path
from types import SimpleNamespace
import pytest
import scripts.goal_runtime_bridge as bridge

@pytest.fixture(autouse=True)
def _pass_rea_preflight_for_unrelated_bridge_tests(request, monkeypatch):
    # Keep task-orchestration tests focused; REA-specific tests exercise the
    # real preflight recorder and enforcement path explicitly.
    rea_tests = {
        "test_preflight_rea_is_recorded_even_when_goal_claim_is_held",
        "test_preflight_rea_scan_exception_is_recorded_as_blocked",
        "test_blocked_preflight_rea_prevents_child_execution",
        "test_preflight_evidence_write_failure_blocks_execution",
    }
    if request.node.name not in rea_tests:
        monkeypatch.setattr(
            bridge,
            "_record_preflight_rea",
            lambda path, expected_sha, **kwargs: {"gate": "PASS", "reason_code": None},
        )


def _inputs(tmp_path: Path):
    task = {"id":"approved-test-task","instruction":"Run one bounded test-only task",
            "allowed_paths":["tests/test_example.py"]}
    queue, catalog, state, results, stop = [tmp_path / n for n in
        ("queue.json","catalog.json","state.json","results.jsonl","stop")]
    queue.write_text(json.dumps({"version":1,"max_tasks_per_run":1,"tasks":[task]}))
    catalog.write_text(json.dumps({"version":1,"max_additions_per_run":1,
        "tasks":[{**task,"execution_approved":True}]}))
    state.write_text(json.dumps({"version":1,"completed":[]}))
    return queue,catalog,state,results,stop

def test_preflight_rea_is_recorded_even_when_goal_claim_is_held(tmp_path, monkeypatch):
    queue, catalog, state, results, stop = _inputs(tmp_path)
    monkeypatch.setattr(bridge, "ROOT", tmp_path)
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_QUEUE", str(queue))
    evidence_path = tmp_path / "rea-preflight-evaluations.jsonl"
    monkeypatch.setenv("REA_PREFLIGHT_EVIDENCE_PATH", str(evidence_path))
    import scripts.rea_control_tower_adapter as rea_adapter
    monkeypatch.setattr(
        rea_adapter,
        "prepare_rea_evidence",
        lambda root, expected_sha: {
            "gate": "PASS",
            "target_sha": expected_sha,
            "scanner_status": "PASS",
            "finding_count": 0,
            "blocking_count": 0,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
    )
    monkeypatch.setattr(
        bridge,
        "_load_goal",
        lambda *args, **kwargs: (1, {"tasks": [{"task_id": "approved-test-task", "status": "HELD", "hold_reason": "review"}]}),
    )
    monkeypatch.setattr(
        bridge.GoalStateStore,
        "claim_next",
        lambda self, goal_id: {"decision": "HOLD"},
    )
    def unexpected_child(*args, **kwargs):
        raise AssertionError("held task must not launch the child runner")
    monkeypatch.setattr(bridge.subprocess, "run", unexpected_child)
    args = SimpleNamespace(
        catalog=catalog,
        state=state,
        results=results,
        stop_file=stop,
        goal_state_output=tmp_path / "goal-pending.json",
        max_tasks=1,
    )

    assert bridge.run(args) == 79
    record = json.loads(evidence_path.read_text(encoding="utf-8").splitlines()[0])
    assert record["stage"] == "pre_execution"
    assert record["target_sha"] == "a" * 40
    assert record["gate"] == "PASS"
    assert record["execution_authorized"] is False
    assert record["hold_clear_authorized"] is False
    assert len(record["evidence_sha256"]) == 64
    diagnostic_path = tmp_path / "goal-autopilot-hold-evaluations.jsonl"
    diagnostic = json.loads(diagnostic_path.read_text(encoding="utf-8").splitlines()[0])
    assert diagnostic["stage"] == "pre_execution"
    assert diagnostic["decision"] == "HOLD"
    assert diagnostic["reason"] == "failed_or_held_task_requires_review"
    assert diagnostic["blocked_tasks"][0]["task_id"] == "approved-test-task"
    assert diagnostic["blocked_tasks"][0]["hold_reason"] == "review"
    assert diagnostic["execution_authorized"] is False
    assert diagnostic["hold_clear_authorized"] is False


def test_preflight_rea_scan_exception_is_recorded_as_blocked(tmp_path, monkeypatch):
    import scripts.rea_control_tower_adapter as rea_adapter

    evidence_path = tmp_path / "rea-preflight-evaluations.jsonl"
    monkeypatch.setattr(bridge, "ROOT", tmp_path)
    monkeypatch.setattr(
        rea_adapter,
        "prepare_rea_evidence",
        lambda root, expected_sha: (_ for _ in ()).throw(RuntimeError("private detail")),
    )

    bridge._record_preflight_rea(evidence_path, "b" * 40)
    record = json.loads(evidence_path.read_text(encoding="utf-8").splitlines()[0])

    assert record["target_sha"] == "b" * 40
    assert record["gate"] == "BLOCKED"
    assert record["reason_code"] == "rea_preflight_failed"
    assert record["scanner_status"] == "BLOCKED"
    assert record["execution_authorized"] is False
    assert record["patch_authorized"] is False
    assert record["hold_clear_authorized"] is False
    assert record["merge_deploy_authorized"] is False
    assert "private detail" not in evidence_path.read_text(encoding="utf-8")
    assert len(record["evidence_sha256"]) == 64


def test_blocked_preflight_rea_prevents_child_execution(tmp_path, monkeypatch):
    queue, catalog, state, results, stop = _inputs(tmp_path)
    monkeypatch.setattr(bridge, "ROOT", tmp_path)
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_QUEUE", str(queue))
    evidence_path = tmp_path / "rea-preflight-evaluations.jsonl"
    monkeypatch.setenv("REA_PREFLIGHT_EVIDENCE_PATH", str(evidence_path))
    import scripts.rea_control_tower_adapter as rea_adapter
    monkeypatch.setattr(
        rea_adapter,
        "prepare_rea_evidence",
        lambda root, expected_sha: {
            "gate": "BLOCKED",
            "reason_code": "rea_high_or_critical_finding",
            "target_sha": expected_sha,
            "scanner_status": "FINDINGS",
            "finding_count": 1,
            "blocking_count": 1,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
    )
    def unexpected_child(*args, **kwargs):
        raise AssertionError("REA BLOCKED must prevent child execution")
    monkeypatch.setattr(bridge.subprocess, "run", unexpected_child)
    args = SimpleNamespace(
        catalog=catalog, state=state, results=results, stop_file=stop,
        goal_state_output=tmp_path / "goal-pending.json", max_tasks=1,
    )

    assert bridge.run(args) == 0
    row = json.loads(results.read_text(encoding="utf-8").splitlines()[0])
    assert row["status"] == "BLOCKED"
    assert row["failure_reason"] == "control_tower_rea:rea_high_or_critical_finding"
    assert row["rea_preflight"]["gate"] == "BLOCKED"
    assert row["rea_preflight"]["target_sha"] == "a" * 40
    assert row["rea_preflight"]["execution_authorized"] is False


def test_preflight_evidence_write_failure_blocks_execution(tmp_path, monkeypatch):
    import scripts.rea_control_tower_adapter as rea_adapter

    monkeypatch.setattr(bridge, "ROOT", tmp_path)
    monkeypatch.setattr(
        rea_adapter,
        "prepare_rea_evidence",
        lambda root, expected_sha: {
            "gate": "PASS", "target_sha": "c" * 40, "scanner_status": "PASS",
            "finding_count": 0, "blocking_count": 0,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        },
    )
    original_open = Path.open
    def failing_open(self, *args, **kwargs):
        if self == tmp_path / "rea.jsonl":
            raise PermissionError("private path detail")
        return original_open(self, *args, **kwargs)
    monkeypatch.setattr(Path, "open", failing_open)

    row = bridge._record_preflight_rea(tmp_path / "rea.jsonl", "c" * 40)
    assert row["gate"] == "BLOCKED"
    assert row["reason_code"] == "rea_preflight_record_failed"
    assert row["execution_authorized"] is False
    assert len(row["evidence_sha256"]) == 64


def test_only_exact_approved_catalog_tasks_enter_goal(tmp_path):
    queue,catalog,state,results,stop = _inputs(tmp_path)
    assert bridge._authorized_queue(queue,catalog,set())[0]["execution_authorized"] is True
    data=json.loads(catalog.read_text()); data["tasks"][0]["execution_approved"]=False
    catalog.write_text(json.dumps(data))
    with pytest.raises(ValueError,match="not_explicitly_approved"):
        bridge._authorized_queue(queue,catalog,set())

def test_bridge_runs_one_guarded_task_and_persists_verified_goal(tmp_path,monkeypatch):
    queue,catalog,state,results,stop = _inputs(tmp_path)
    approval = {"approval_id": "signed-approval-test", "task_id": "approved-test-task"}
    catalog_payload = json.loads(catalog.read_text(encoding="utf-8"))
    catalog_payload["tasks"][0]["recovery_parent_task_id"] = "parent-test-task"
    catalog.write_text(json.dumps(catalog_payload), encoding="utf-8")
    queue_payload = json.loads(queue.read_text(encoding="utf-8"))
    queue_payload["tasks"][0]["approval"] = approval
    queue_payload["tasks"][0]["recovery_parent_task_id"] = "parent-test-task"
    queue.write_text(json.dumps(queue_payload), encoding="utf-8")
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_QUEUE",str(queue))
    monkeypatch.setenv("GOAL_RESUME_TASK_ID", "approved-test-task")
    monkeypatch.setenv("GITHUB_TOKEN", "test-github-token")
    monkeypatch.setenv("ORCA_APPROVAL_PRIVATE_KEY_PEM", "test-private-key")
    monkeypatch.setattr(bridge,"ROOT",tmp_path)
    monkeypatch.setattr(bridge,"_valid_success",lambda row,task_id: row.get("task_id")==task_id)
    produced="b"*40
    def fake_run(command, *, cwd, env, check, **kwargs):
        assert env["AUTONOMOUS_LOOP_TASK_QUEUE"] != str(queue)
        assert env["GITHUB_TOKEN"] == "test-github-token"
        assert "GH_TOKEN" not in env
        assert "ORCA_APPROVAL_PRIVATE_KEY_PEM" not in env
        assert json.loads(env["ORCA_SIGNED_TASK_APPROVAL_JSON"]) == approval
        assert env["ORCA_RECOVERY_CHILD_ADMISSION"] == "true"
        assert env["AUTONOMOUS_RUN_SOURCE"] == "distributed-loop"
        assert "GOAL_RESUME_TASK_ID" not in env
        assert command[command.index("--max-tasks")+1] == "1"
        with results.open("a") as stream:
            stream.write(json.dumps({"task_id":"approved-test-task","status":"PASS","exit_code":0,
                "base_sha":"a"*40,"produced_sha":produced,"run_nonce":"nonce-1"})+"\n")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(bridge.subprocess,"run",fake_run)
    goal_output=tmp_path/"goal-pending.json"
    args=SimpleNamespace(catalog=catalog,state=state,results=results,stop_file=stop,
                         goal_state_output=goal_output,max_tasks=1)
    assert bridge.run(args)==0
    saved=json.loads(state.read_text()); goal=json.loads(goal_output.read_text())
    assert saved["completed"]==["approved-test-task"]
    assert "goal_autopilot" not in saved
    assert goal["tasks"][0]["status"]=="COMPLETED"
    assert goal["tasks"][0]["completion_evidence"]["task_id"]=="approved-test-task"
    assert goal["acceptance_criteria"][0]["verified"] is True
    assert goal["acceptance_criteria"][0]["evidence_ref"]=="commit:"+produced

def test_failed_guarded_task_is_held_and_not_retried(tmp_path,monkeypatch):
    queue,catalog,state,results,stop = _inputs(tmp_path)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_QUEUE",str(queue))
    monkeypatch.setattr(bridge,"ROOT",tmp_path)
    monkeypatch.setattr(bridge,"_valid_success",lambda row,task_id: False)
    def fake_run(command, *, cwd, env, check, **kwargs):
        results.write_text(json.dumps({"task_id":"approved-test-task","status":"FAIL","exit_code":1})+"\n")
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(bridge.subprocess,"run",fake_run)
    goal_output=tmp_path/"goal-pending.json"
    args=SimpleNamespace(catalog=catalog,state=state,results=results,stop_file=stop,
                         goal_state_output=goal_output,max_tasks=1)
    assert bridge.run(args)==1
    assert goal_output.exists()
    held_task = json.loads(goal_output.read_text())["tasks"][0]
    assert held_task["status"] == "HELD"
    assert held_task["hold_reason"] == "guarded_runtime_or_evidence_gate_failed"
    assert held_task["failure_evidence"] == {
        "stage": "child_runner",
        "reason_code": "runner_nonzero_exit",
        "child_exit_code": 1,
        "result_status": "FAIL",
        "result_exit_code": 1,
    }
    assert "goal_autopilot" not in json.loads(state.read_text())


def test_explicit_resume_reopens_only_approved_held_task(tmp_path):
    queue, catalog, state_path, results, stop = _inputs(tmp_path)
    approved = bridge._authorized_queue(queue, catalog, set())
    held_goal = {
        "goal_id": bridge.GOAL_ID,
        "objective": "bounded",
        "acceptance_criteria": [{"id": "complete", "verified": False}],
        "safety_gate": True,
        "kill_switch": False,
        "tasks": [{**approved[0], "status": "HELD", "hold_reason": "review"}],
    }
    store = bridge.GoalStateStore(tmp_path / "resume.db")
    loaded = bridge._load_goal(store, {"goal_autopilot": held_goal}, approved, set(), "approved-test-task")
    assert loaded is not None
    assert loaded[1]["tasks"][0]["status"] == "PENDING"


def test_resume_cannot_reopen_task_outside_approved_queue(tmp_path):
    queue, catalog, state_path, results, stop = _inputs(tmp_path)
    approved = bridge._authorized_queue(queue, catalog, set())
    held_goal = {
        "goal_id": bridge.GOAL_ID,
        "objective": "bounded",
        "acceptance_criteria": [{"id": "complete", "verified": False}],
        "safety_gate": True,
        "kill_switch": False,
        "tasks": [{**approved[0], "status": "HELD"}],
    }
    store = bridge.GoalStateStore(tmp_path / "resume.db")
    with pytest.raises(ValueError, match="resume_task_not_in_current_approved_queue"):
        bridge._load_goal(store, {"goal_autopilot": held_goal}, [], set(), "approved-test-task")


def test_partial_workflow_failure_does_not_durably_complete_unpublished_prior_task(tmp_path, monkeypatch):
    queue, catalog, state, results, stop = _inputs(tmp_path)
    queue_data = json.loads(queue.read_text())
    catalog_data = json.loads(catalog.read_text())
    second = {
        "id": "approved-test-task-2",
        "instruction": "Run a second bounded test-only task",
        "allowed_paths": ["tests/test_second.py"],
    }
    queue_data["tasks"].append(second)
    catalog_data["tasks"].append({**second, "execution_approved": True})
    queue.write_text(json.dumps(queue_data))
    catalog.write_text(json.dumps(catalog_data))
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_QUEUE", str(queue))
    monkeypatch.setattr(bridge, "ROOT", tmp_path)
    monkeypatch.setattr(bridge, "_valid_success", lambda row, task_id: row.get("status") == "PASS")
    calls = {"count": 0}

    def fake_run(command, *, cwd, env, check, **kwargs):
        calls["count"] += 1
        selected = json.loads(Path(env["AUTONOMOUS_LOOP_TASK_QUEUE"]).read_text())["tasks"][0]
        if calls["count"] == 1:
            row = {"task_id": selected["id"], "status": "PASS", "exit_code": 0,
                   "base_sha": "a" * 40, "produced_sha": "b" * 40, "run_nonce": "nonce-1"}
            with results.open("a") as stream:
                stream.write(json.dumps(row) + "\n")
            return SimpleNamespace(returncode=0)
        row = {"task_id": selected["id"], "status": "FAIL", "exit_code": 1}
        with results.open("a") as stream:
            stream.write(json.dumps(row) + "\n")
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(bridge.subprocess, "run", fake_run)
    goal_output = tmp_path / "goal-pending.json"
    args = SimpleNamespace(catalog=catalog, state=state, results=results, stop_file=stop,
                           goal_state_output=goal_output, max_tasks=2)
    assert bridge.run(args) == 1
    goal = json.loads(goal_output.read_text())
    statuses = {task["task_id"]: task["status"] for task in goal["tasks"]}
    assert statuses == {"approved-test-task": "PENDING", "approved-test-task-2": "HELD"}



@pytest.mark.parametrize("sentinel", [78, 79])
def test_guarded_runner_sentinel_preserves_upstream_gate_without_creating_goal_hold(
    tmp_path, monkeypatch, sentinel
):
    queue, catalog, state, results, stop = _inputs(tmp_path)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_QUEUE", str(queue))
    monkeypatch.setattr(bridge, "ROOT", tmp_path)

    def fake_run(command, *, cwd, env, check, **kwargs):
        return SimpleNamespace(returncode=sentinel)

    monkeypatch.setattr(bridge.subprocess, "run", fake_run)
    goal_output = tmp_path / "goal-pending.json"
    args = SimpleNamespace(
        catalog=catalog,
        state=state,
        results=results,
        stop_file=stop,
        goal_state_output=goal_output,
        max_tasks=1,
    )

    assert bridge.run(args) == sentinel
    assert not results.exists()
    goal = json.loads(goal_output.read_text())
    # The child did not execute the task; its upstream HOLD/STOP gate remains
    # authoritative. Do not turn that into a persistent second-layer Goal HOLD.
    assert goal["tasks"][0]["status"] == "PENDING"
    assert "hold_reason" not in goal["tasks"][0]


@pytest.mark.parametrize("sentinel", [78, 79])
def test_sentinel_after_prior_success_rolls_back_unpublished_goal(
    tmp_path, monkeypatch, sentinel
):
    queue, catalog, state, results, stop = _inputs(tmp_path)
    queue_data = json.loads(queue.read_text())
    catalog_data = json.loads(catalog.read_text())
    second = {
        "id": "approved-test-task-2",
        "instruction": "Run a second bounded test-only task",
        "allowed_paths": ["tests/test_second.py"],
    }
    queue_data["tasks"].append(second)
    catalog_data["tasks"].append({**second, "execution_approved": True})
    queue.write_text(json.dumps(queue_data))
    catalog.write_text(json.dumps(catalog_data))
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_QUEUE", str(queue))
    monkeypatch.setattr(bridge, "ROOT", tmp_path)
    monkeypatch.setattr(bridge, "_valid_success", lambda row, task_id: row.get("status") == "PASS")
    calls = {"count": 0}

    def fake_run(command, *, cwd, env, check, **kwargs):
        calls["count"] += 1
        selected = json.loads(Path(env["AUTONOMOUS_LOOP_TASK_QUEUE"]).read_text())["tasks"][0]
        if calls["count"] == 1:
            row = {
                "task_id": selected["id"],
                "status": "PASS",
                "exit_code": 0,
                "base_sha": "a" * 40,
                "produced_sha": "b" * 40,
                "run_nonce": "nonce-1",
            }
            with results.open("a") as stream:
                stream.write(json.dumps(row) + "\n")
            return SimpleNamespace(returncode=0)
        return SimpleNamespace(returncode=sentinel)

    monkeypatch.setattr(bridge.subprocess, "run", fake_run)
    goal_output = tmp_path / "goal-pending.json"
    args = SimpleNamespace(
        catalog=catalog,
        state=state,
        results=results,
        stop_file=stop,
        goal_state_output=goal_output,
        max_tasks=2,
    )

    assert bridge.run(args) == sentinel
    rows = [json.loads(line) for line in results.read_text().splitlines()]
    assert [row["task_id"] for row in rows] == ["approved-test-task"]
    goal = json.loads(goal_output.read_text())
    assert {task["task_id"]: task["status"] for task in goal["tasks"]} == {
        "approved-test-task": "PENDING",
        "approved-test-task-2": "PENDING",
    }
    assert all("completion_evidence" not in task for task in goal["tasks"])


def _durable_goal(task_id="old-held", status="HELD"):
    return {
        "goal_id": bridge.GOAL_ID,
        "objective": "preserve existing goal state",
        "acceptance_criteria": [{"id": "existing-goal-complete", "verified": False}],
        "safety_gate": True,
        "kill_switch": False,
        "tasks": [{
            "task_id": task_id, "status": status, "kind": "TEST",
            "execution_authorized": True, "allowed_paths": ["tests/test_example.py"],
            **({"hold_reason": "human_review"} if status == "HELD" else {}),
        }],
    }


def test_run_scoped_goal_ignores_unrelated_held_task_without_mutating_durable_goal(tmp_path):
    state = {"version": 1, "completed": [], "goal_autopilot": _durable_goal()}
    original = json.loads(json.dumps(state["goal_autopilot"]))
    queue, catalog, durable, results, stop = _inputs(tmp_path)
    authorized = bridge._authorized_queue(queue, catalog, set())
    store = bridge.GoalStateStore(tmp_path / "scoped.db")

    revision, scoped = bridge._load_goal(store, state, authorized, set())

    assert revision == 0
    assert scoped["goal_id"] == bridge.GOAL_ID
    assert [task["task_id"] for task in scoped["tasks"]] == ["approved-test-task"]
    assert state["goal_autopilot"] == original
    assert scoped["safety_gate"] is True
    assert scoped["kill_switch"] is False


def test_run_scoped_goal_never_retries_a_candidate_already_held(tmp_path):
    state = {"version": 1, "completed": [], "goal_autopilot": _durable_goal("approved-test-task")}
    queue, catalog, durable, results, stop = _inputs(tmp_path)
    authorized = bridge._authorized_queue(queue, catalog, set())
    store = bridge.GoalStateStore(tmp_path / "scoped.db")

    with pytest.raises(ValueError, match="candidate_task_requires_human_review"):
        bridge._load_goal(store, state, authorized, set())


def test_run_scoped_goal_still_blocks_global_kill_switch_and_inflight_work(tmp_path):
    queue, catalog, durable, results, stop = _inputs(tmp_path)
    authorized = bridge._authorized_queue(queue, catalog, set())
    store = bridge.GoalStateStore(tmp_path / "scoped.db")
    stopped = {"version": 1, "completed": [], "goal_autopilot": _durable_goal()}
    stopped["goal_autopilot"]["kill_switch"] = True
    with pytest.raises(ValueError, match="durable_goal_state_invalid|global_goal_safety_gate_blocked"):
        bridge._load_goal(store, stopped, authorized, set())

    inflight = {"version": 1, "completed": [], "goal_autopilot": _durable_goal("old-inflight", "IN_PROGRESS")}
    with pytest.raises(ValueError, match="in_flight_task_requires_reconciliation"):
        bridge._load_goal(store, inflight, authorized, set())



def test_validated_gate_block_is_not_turned_into_goal_hold():
    row = {
        "task_id": "task-gate", "status": "BLOCKED", "exit_code": 81,
        "failure_reason": "guarded_runtime_gate:execution_approval:approval_missing",
        "base_sha": "a" * 40, "produced_sha": "a" * 40, "run_nonce": "b" * 32,
        "gate_evidence": {
            "gate": "BLOCKED", "gate_name": "execution_approval",
            "reason_code": "approval_missing", "exit_code": 81,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        },
    }
    assert bridge._valid_no_execution_block(row, "task-gate", 81) is True
    assert bridge._valid_no_execution_block(row, "other-task", 81) is False
    assert bridge._valid_no_execution_block(row, "task-gate", 1) is False
    forged = dict(row, gate_evidence=dict(row["gate_evidence"], execution_authorized=True))
    assert bridge._valid_no_execution_block(forged, "task-gate", 81) is False
    legacy_rea = dict(row, exit_code=80, gate_evidence=dict(
        row["gate_evidence"], gate_name="rea", exit_code=80
    ))
    assert bridge._valid_no_execution_block(legacy_rea, "task-gate", 80) is False



def test_validated_model_provider_block_is_not_turned_into_goal_hold():
    row = {
        "task_id": "task-provider", "status": "BLOCKED", "exit_code": 83,
        "failure_reason": "model_provider_gate:local_adapter_unavailable",
        "base_sha": "a" * 40, "produced_sha": "a" * 40, "run_nonce": "b" * 32,
        "gate_evidence": {
            "gate": "BLOCKED", "gate_name": "model_provider",
            "reason_code": "local_adapter_unavailable", "exit_code": 83,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        },
    }
    assert bridge._valid_no_execution_block(row, "task-provider", 83) is True
    assert bridge._valid_no_execution_block(row, "other-task", 83) is False
    assert bridge._valid_no_execution_block(row, "task-provider", 1) is False
    forged = dict(row, gate_evidence=dict(row["gate_evidence"], patch_authorized=True))
    assert bridge._valid_no_execution_block(forged, "task-provider", 83) is False

    broker_block = dict(
        row,
        failure_reason="model_provider_gate:isolated_model_broker_unavailable",
        gate_evidence=dict(
            row["gate_evidence"],
            reason_code="isolated_model_broker_unavailable",
        ),
    )
    assert bridge._valid_no_execution_block(broker_block, "task-provider", 83) is True



def test_inflight_goal_blocks_empty_authorized_queue_for_reconciliation(tmp_path, monkeypatch):
    queue, catalog, state_path, results, stop = _inputs(tmp_path)
    queue.write_text(json.dumps({"version": 1, "max_tasks_per_run": 1, "tasks": []}))
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["goal_autopilot"] = _durable_goal("unfinished-task", "IN_PROGRESS")
    state_path.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_QUEUE", str(queue))
    monkeypatch.setattr(bridge, "ROOT", tmp_path)

    def unexpected_child(*args, **kwargs):
        raise AssertionError("in-flight work must stop before child execution")

    monkeypatch.setattr(bridge.subprocess, "run", unexpected_child)
    args = SimpleNamespace(
        catalog=catalog,
        state=state_path,
        results=results,
        stop_file=stop,
        goal_state_output=tmp_path / "goal-pending.json",
        max_tasks=1,
    )

    assert bridge.run(args) == 80
    assert not results.exists()
    assert not args.goal_state_output.exists()


def test_goal_resume_cannot_bypass_recovery_ai_hold(tmp_path, monkeypatch):
    queue, catalog, state, results, stop = _inputs(tmp_path)
    recovery_state = tmp_path / "recovery-ai-state.json"
    recovery_state.write_text(json.dumps({
        "schema_version": 1,
        "checkpoint": None,
        "state_updated_at": "2026-12-07T00:00:00+00:00",
        "tasks": {
            "approved-test-task": {
                "held": True,
                "resume_requires_review": False,
                "hold_category": "test_regression",
                "hold_reason": "repair_budget_exhausted",
            }
        },
    }), encoding="utf-8")
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_QUEUE", str(queue))
    monkeypatch.setenv("GOAL_RESUME_TASK_ID", "approved-test-task")
    monkeypatch.setattr(bridge, "ROOT", tmp_path)

    def unexpected_child(*args, **kwargs):
        raise AssertionError("Recovery AI HOLD must block before child execution")

    monkeypatch.setattr(bridge.subprocess, "run", unexpected_child)
    args = SimpleNamespace(
        catalog=catalog,
        state=state,
        results=results,
        stop_file=stop,
        goal_state_output=tmp_path / "goal-pending.json",
        max_tasks=1,
    )

    assert bridge.run(args) == 80
    assert not args.goal_state_output.exists()
    row = json.loads(results.read_text(encoding="utf-8").splitlines()[-1])
    assert row["status"] == "BLOCKED"
    assert row["failure_reason"] == "goal_bridge_recovery_hold_requires_explicit_review"


def test_verified_no_change_is_terminal_and_does_not_complete_goal_task(tmp_path, monkeypatch):
    queue, catalog, state, results, stop = _inputs(tmp_path)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_QUEUE", str(queue))
    monkeypatch.setattr(bridge, "ROOT", tmp_path)
    monkeypatch.setattr(
        bridge, "_valid_success",
        lambda row, task_id: row.get("task_id") == task_id and row.get("status") == "NO_CHANGE",
    )

    def fake_run(command, *, cwd, env, check, **kwargs):
        row = {
            "task_id": "approved-test-task", "status": "NO_CHANGE", "exit_code": 0,
            "base_sha": "a" * 40, "produced_sha": "a" * 40, "run_nonce": "d" * 32,
        }
        results.write_text(json.dumps(row) + "\n", encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(bridge.subprocess, "run", fake_run)
    goal_output = tmp_path / "goal-pending.json"
    args = SimpleNamespace(
        catalog=catalog, state=state, results=results, stop_file=stop,
        goal_state_output=goal_output, max_tasks=1,
    )

    assert bridge.run(args) == 0
    saved = json.loads(state.read_text(encoding="utf-8"))
    goal = json.loads(goal_output.read_text(encoding="utf-8"))
    assert saved["completed"] == []
    assert goal["tasks"][0]["status"] == "PENDING"
    assert goal["acceptance_criteria"][0]["verified"] is False



def test_task_result_collection_rejects_unrelated_diagnostic_rows():
    task_row = {"task_id": "approved-test-task", "status": "PASS"}
    rows = [
        {"task_id": "rea-diagnostic", "status": "INFO"},
        task_row,
        {"stage": "runtime-summary", "status": "INFO"},
    ]
    assert bridge._select_task_result(rows, "approved-test-task") is None
    assert bridge._select_task_result([task_row], "approved-test-task") == task_row


def test_task_result_collection_rejects_duplicate_rows_for_same_task():
    first = {"task_id": "approved-test-task", "status": "PASS"}
    second = {"task_id": "approved-test-task", "status": "FAIL"}
    assert bridge._select_task_result([first, second], "approved-test-task") is None


def test_task_result_collection_rejects_missing_task_row():
    assert bridge._select_task_result(
        [{"task_id": "another-task", "status": "PASS"}],
        "approved-test-task",
    ) is None


def test_task_result_collection_rejects_single_unrelated_row():
    assert bridge._select_task_result(
        [{"task_id": "", "status": "BLOCKED"}],
        "approved-test-task",
    ) is None


def test_malformed_result_line_never_completes_goal_task(tmp_path, monkeypatch):
    queue, catalog, state, results, stop = _inputs(tmp_path)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_QUEUE", str(queue))
    monkeypatch.setattr(bridge, "ROOT", tmp_path)
    monkeypatch.setattr(
        bridge, "_valid_success",
        lambda row, task_id: row.get("task_id") == task_id and row.get("status") == "PASS",
    )

    def fake_run(command, *, cwd, env, check, **kwargs):
        valid = {
            "task_id": "approved-test-task", "status": "PASS", "exit_code": 0,
            "base_sha": "a" * 40, "produced_sha": "b" * 40, "run_nonce": "c" * 32,
        }
        with results.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(valid) + "\n")
            stream.write("{truncated-json\n")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(bridge.subprocess, "run", fake_run)
    goal_output = tmp_path / "goal-pending.json"
    args = SimpleNamespace(
        catalog=catalog, state=state, results=results, stop_file=stop,
        goal_state_output=goal_output, max_tasks=1,
    )

    assert bridge.run(args) == 80
    goal = json.loads(goal_output.read_text(encoding="utf-8"))
    assert goal["tasks"][0]["status"] == "HELD"
    assert "completion_evidence" not in goal["tasks"][0]


def test_failure_evidence_extracts_canonical_safe_failure_code():
    evidence = bridge._failure_evidence(1, {
        "task_id": "approved-test-task",
        "status": "FAIL",
        "exit_code": 1,
        "failure_reason": "invalid_change",
    })
    assert evidence["failure_code"] == "invalid_change"


def test_failure_evidence_uses_only_allowlisted_worker_diagnostic_codes():
    evidence = bridge._failure_evidence(
        1,
        {"task_id": "approved-test-task", "status": "FAIL", "exit_code": 1},
        {"worker_failure_codes": ["outside_allowed_paths", "invalid_change", "provider_network_transient"]},
    )
    assert evidence["failure_code"] == "outside_allowed_paths"


def test_child_halt_marker_is_fixed_and_secret_free():
    from scripts.goal_runtime_bridge import _child_halt_marker

    assert _child_halt_marker(0) is None
    assert _child_halt_marker(78) == (
        "MINIMAL_LOOP:HALT reason=child_runner_nonzero_exit exit_code=78"
    )
    assert _child_halt_marker(1) == (
        "MINIMAL_LOOP:HALT reason=child_runner_nonzero_exit exit_code=1"
    )


def test_child_halt_marker_rejects_non_integer_exit_codes():
    import pytest
    from scripts.goal_runtime_bridge import _child_halt_marker

    with pytest.raises(TypeError, match="child_returncode_must_be_int"):
        _child_halt_marker("1")


def test_safe_runtime_diagnostic_keeps_traceback_shape_but_redacts_raw_output(tmp_path):
    from scripts.goal_runtime_bridge import _safe_runtime_diagnostic

    stdout = tmp_path / "child.stdout"
    stderr = tmp_path / "child.stderr"
    stdout.write_text(
        "ordinary output with token=ghp_supersecret\n"
        "GOAL_AUTOPILOT=BLOCKED reason=rea_preflight_failed\n"
        "MINIMAL_LOOP:HALT reason=child_runner_nonzero_exit exit_code=1\n"
        'GOAL_WORKER_SANDBOX=CHILD_STDERR "invalid_change"\n'
        "MINIMAL_LOOP:GUARDED_RUNTIME_EXIT exit_code=1\n"
        "GOAL_WORKER_SANDBOX=CHILD_EXIT returncode=1\n",
        encoding="utf-8",
    )
    stderr.write_text(
        "Traceback (most recent call last):\n"
        '  File "/runner/work/repo/scripts/worker.py", line 42, in execute\n'
        "RuntimeError: password=hunter2 api_key=secret-value\n",
        encoding="utf-8",
    )

    diagnostic = _safe_runtime_diagnostic(stdout, stderr, 1)
    rendered = json.dumps(diagnostic, sort_keys=True)

    assert diagnostic["exit_code"] == 1
    assert diagnostic["raw_output_included"] is False
    assert diagnostic["stderr_exception_type"] == "RuntimeError"
    assert diagnostic["stderr_traceback_frames"] == [
        {"file": "worker.py", "line": 42, "function": "execute"}
    ]
    assert len(diagnostic["stdout_markers"]) == 4
    assert diagnostic["guarded_runtime_exit_codes"] == [1]
    assert diagnostic["worker_exit_codes"] == [1]
    assert diagnostic["worker_failure_codes"] == ["invalid_change"]
    assert "ghp_supersecret" not in rendered
    assert "hunter2" not in rendered
    assert "secret-value" not in rendered
    assert "/runner/work" not in rendered


def test_safe_runtime_diagnostic_rejects_invalid_exit_code(tmp_path):
    import pytest
    from scripts.goal_runtime_bridge import _safe_runtime_diagnostic

    with pytest.raises(ValueError, match="runtime_diagnostic_exit_code_invalid"):
        _safe_runtime_diagnostic(tmp_path / "stdout", tmp_path / "stderr", "1")


def test_safe_runtime_diagnostic_does_not_treat_plain_stderr_as_exception_type(tmp_path):
    from scripts.goal_runtime_bridge import _safe_runtime_diagnostic

    stdout = tmp_path / "child.stdout"
    stderr = tmp_path / "child.stderr"
    stdout.write_text("ordinary output\n", encoding="utf-8")
    stderr.write_text("SecretSentinel\npassword=do-not-store\n", encoding="utf-8")

    diagnostic = _safe_runtime_diagnostic(stdout, stderr, 1)

    assert diagnostic["stderr_exception_type"] is None
    assert diagnostic["stderr_traceback_frames"] == []
    assert "SecretSentinel" not in json.dumps(diagnostic)
    assert "do-not-store" not in json.dumps(diagnostic)


def test_runtime_diagnostic_call_site_uses_sanitizer_not_raw_output():
    import inspect
    from scripts.goal_runtime_bridge import run

    source = inspect.getsource(run)
    assert "_safe_runtime_diagnostic(" in source
    assert '"stdout_tail"' not in source
    assert '"stderr_tail"' not in source


def test_safe_runtime_diagnostic_extracts_child_stderr_traceback_without_raw_output(tmp_path):
    from scripts.goal_runtime_bridge import _safe_runtime_diagnostic

    stdout = tmp_path / "child.stdout"
    stderr = tmp_path / "child.stderr"
    child_stderr = (
        "Traceback (most recent call last):\n"
        '  File "/runner/work/repo/scripts/worker.py", line 42, in execute\n'
        "WorkerSandboxError: token=ghp_secret password=hidden\n"
    )
    stdout.write_text(
        "GOAL_WORKER_SANDBOX=CHILD_STDERR " + json.dumps(child_stderr) + "\n"
        "GOAL_WORKER_SANDBOX=CHILD_EXIT returncode=1\n",
        encoding="utf-8",
    )
    stderr.write_text("", encoding="utf-8")

    diagnostic = _safe_runtime_diagnostic(stdout, stderr, 1)
    rendered = json.dumps(diagnostic, sort_keys=True)

    assert diagnostic["stderr_exception_type"] == "WorkerSandboxError"
    assert diagnostic["stderr_traceback_frames"] == [
        {"file": "worker.py", "line": 42, "function": "execute"}
    ]
    assert diagnostic["worker_exit_codes"] == [1]
    assert diagnostic["raw_output_included"] is False
    assert "ghp_secret" not in rendered
    assert "hidden" not in rendered
    assert "/runner/work" not in rendered


def test_safe_runtime_diagnostic_falls_back_to_merged_stdout_traceback(tmp_path):
    from scripts.goal_runtime_bridge import _safe_runtime_diagnostic

    stdout = tmp_path / "child.stdout"
    stderr = tmp_path / "child.stderr"
    stdout.write_text(
        "ordinary output with token=ghp_stdout_secret\n"
        "Traceback (most recent call last):\n"
        '  File "/runner/work/repo/scripts/autonomous_worker_sandbox.py", line 611, in run\n'
        "WorkerSandboxError: password=stdout-secret api_key=stdout-key\n",
        encoding="utf-8",
    )
    stderr.write_text(
        "ordinary stderr with password=stderr-secret\n",
        encoding="utf-8",
    )

    diagnostic = _safe_runtime_diagnostic(stdout, stderr, 1)
    rendered = json.dumps(diagnostic, sort_keys=True)

    assert diagnostic["stderr_exception_type"] == "WorkerSandboxError"
    assert diagnostic["stderr_traceback_frames"] == [
        {"file": "autonomous_worker_sandbox.py", "line": 611, "function": "run"}
    ]
    assert diagnostic["raw_output_included"] is False
    for secret in (
        "ghp_stdout_secret", "stdout-secret", "stdout-key", "stderr-secret",
        "/runner/work/repo",
    ):
        assert secret not in rendered


def test_provisional_rea_candidate_with_guarded_worker_exit_stays_pending(tmp_path, monkeypatch):
    queue, catalog, state, results, stop = _inputs(tmp_path)
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_QUEUE", str(queue))
    monkeypatch.setattr(bridge, "ROOT", tmp_path)
    base_sha, produced_sha, patch_digest, diff_digest = "a" * 40, "b" * 40, "c" * 64, "d" * 64

    def fake_run(command, *, cwd, env, check, **kwargs):
        kwargs["stdout"].write(b"MINIMAL_LOOP:GUARDED_RUNTIME_EXIT exit_code=84\n")
        row = {
            "task_id": "approved-test-task",
            "status": "BLOCKED",
            "exit_code": 1,
            "child_exit_code": 84,
            "base_sha": base_sha,
            "produced_sha": produced_sha,
            "failure_reason": "rea_artifact_hold",
            "provisional": True,
            "finalization_state": "PROVISIONAL",
            "task_completed": False,
            "rea_artifact": {
                "status": "HOLD", "reason_code": "verification_incomplete",
                "base_sha": base_sha, "head_sha": produced_sha,
            },
            "goal_worker": {
                "isolation": "PASS", "stop_supervisor": "PASS", "rea_gate": "PASS",
                "base_sha": base_sha, "target_sha": produced_sha,
                "patch_sha256": patch_digest, "changed_paths": ["tests/test_example.py"],
                "execution_authorized": False, "patch_authorized": False,
                "merge_deploy_authorized": False,
            },
            "post_generation_rea": {
                "status": "PASS", "base_sha": base_sha, "target_sha": produced_sha,
                "diff_sha256": diff_digest, "diagnostic_only": False,
                "gate_stage": "pre_publish", "publish_gate_passed": False,
            },
        }
        results.write_text(json.dumps(row) + "\n", encoding="utf-8")
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(bridge.subprocess, "run", fake_run)
    goal_output = tmp_path / "goal-pending.json"
    args = SimpleNamespace(
        catalog=catalog, state=state, results=results, stop_file=stop,
        goal_state_output=goal_output, max_tasks=1,
        runtime_diagnostic_output=tmp_path / "runtime-diagnostic.json",
    )

    assert bridge.run(args) == 0
    goal = json.loads(goal_output.read_text(encoding="utf-8"))
    assert goal["tasks"][0]["status"] == "PENDING"
    assert "hold_reason" not in goal["tasks"][0]
    assert json.loads(state.read_text(encoding="utf-8"))["completed"] == []
