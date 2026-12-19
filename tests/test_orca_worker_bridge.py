from datetime import datetime, timezone
import hashlib

import pytest

from scripts.orca_queue_runtime import OrcaQueueRuntime
from scripts.orca_worker_bridge import (
    OrcaWorkerBridge,
    OrcaWorkerBridgeError,
    resolve_claimed_instruction,
)


NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
BASE_SHA = "b" * 40
PRODUCED_SHA = "c" * 40
INSTRUCTION = "tests/test_example.py のみに回帰テストを追加してください。"
DIGEST = hashlib.sha256(INSTRUCTION.encode("utf-8")).hexdigest()


class MemoryStore:
    def __init__(self):
        self.sha = "a" * 40
        self.state = {
            "schema_version": 1,
            "revision": 1,
            "global_hold": False,
            "emergency_stop": False,
            "emergency_stop_event": None,
            "tasks": [],
            "active_lease": None,
            "consumed_approval_ids": [],
        }

    def load(self):
        return self.sha, self.state

    def commit(self, *, expected_ref_sha, new_state):
        assert expected_ref_sha == self.sha
        self.state = new_state
        self.sha = chr(ord(self.sha[0]) + 1) * 40
        return self.sha


def valid_result(task_id="catalog-task-001"):
    run_nonce = "d" * 32
    return {
        "task_id": task_id,
        "status": "PASS",
        "exit_code": 0,
        "base_sha": BASE_SHA,
        "produced_sha": PRODUCED_SHA,
        "run_nonce": run_nonce,
        "recovery_ai": {
            "recorded": True,
            "verified": True,
            "status": "PASS",
            "evidence": {
                "task_id": task_id,
                "base_sha": BASE_SHA,
                "produced_sha": PRODUCED_SHA,
                "run_nonce": run_nonce,
            },
        },
        "control_tower": {
            "recorded": True,
            "orchestration": {
                "phase": "REPORT",
                "next_action": "REPORT_VERIFIED_SUCCESS",
                "reason_code": "verified_success",
                "allow_continue": True,
                "task_id": task_id,
                "repair_executed": False,
            },
        },
        "rea": {
            "gate": "PASS",
            "mode": "OBSERVE_ONLY",
            "target_sha": BASE_SHA,
            "scanner_status": "PASS",
            "finding_count": 0,
            "critical_count": 0,
            "blocking_count": 0,
            "findings_truncated": False,
            "findings": [],
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
        "rea_artifact": {"status": "PASS"},
    }


def valid_receipt(task_id="catalog-task-001"):
    return {
        "task_id": task_id,
        "base_sha": BASE_SHA,
        "instruction_sha256": DIGEST,
        "allowed_paths": ["tests/test_example.py"],
        "result": valid_result(task_id),
    }

def setup_bridge(worker):
    store = MemoryStore()
    runtime = OrcaQueueRuntime(store=store, approval_verifier=lambda *_: True)
    paths = ["tests/test_example.py"]
    task = {
        "task_id": "catalog-task-001",
        "base_sha": BASE_SHA,
        "allowed_paths": paths,
        "instruction_sha256": DIGEST,
    }
    approval = {
        "approval_id": "approval-001",
        "task_id": task["task_id"],
        "base_sha": BASE_SHA,
        "allowed_paths": paths,
        "instruction_sha256": DIGEST,
        "expires_at": "2026-12-08T13:00:00Z",
    }
    runtime.admit(task, approval, now=NOW)
    catalog = {
        "version": 1,
        "tasks": [{
            "id": task["task_id"],
            "instruction": INSTRUCTION,
            "allowed_paths": paths,
        }],
    }
    return store, runtime, OrcaWorkerBridge(runtime=runtime, worker=worker), catalog


def test_resolve_claimed_instruction_binds_exact_catalog_text_and_paths():
    task = {
        "task_id": "catalog-task-001",
        "base_sha": BASE_SHA,
        "allowed_paths": ["tests/test_example.py"],
        "instruction_sha256": DIGEST,
    }
    catalog = {
        "tasks": [{
            "id": task["task_id"],
            "instruction": INSTRUCTION,
            "allowed_paths": ["tests/test_example.py"],
        }]
    }
    assert resolve_claimed_instruction(
        task, catalog, expected_base_sha=BASE_SHA,
    ) == (INSTRUCTION, ["tests/test_example.py"])


def test_bridge_fails_closed_until_cryptographic_completion_attestation_is_wired():
    seen = []
    store, _, bridge, catalog = setup_bridge(
        lambda instruction, paths: seen.append((instruction, paths)) or valid_receipt()
    )
    with pytest.raises(OrcaWorkerBridgeError, match="completion_attestation_provider_unavailable"):
        bridge.run_one(
            owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
            catalog=catalog, now=NOW,
        )
    assert seen == [(INSTRUCTION, ["tests/test_example.py"])]
    assert store.state["tasks"][0]["status"] == "quarantined"
    assert store.state["tasks"][0]["quarantine_reason"] == "completion_attestation_provider_unavailable"
    assert store.state["active_lease"]["task_id"] == "catalog-task-001"


def test_bridge_passes_exact_supervisor_attestation_to_runtime():
    store, runtime, _, catalog = setup_bridge(
        lambda instruction, paths: valid_receipt()
    )
    runtime.completion_attestation_identity = (
        lambda task, lease, owner, run_id: {
            "task_id": task["task_id"],
            "base_sha": task["base_sha"],
            "lease_id": lease["lease_id"],
            "owner": owner,
            "run_id": run_id,
        }
    )
    runtime.completion_attestation_verifier = (
        lambda raw, *, expected: {
            "status": "VERIFIED",
            **expected,
            "envelope_sha256": "e" * 64,
        } if raw == b"trusted-supervisor-envelope" else {"status": "REJECTED"}
    )
    observed = {}

    def provide_attestation(task, lease, receipt):
        observed["task_id"] = task["task_id"]
        observed["lease_id"] = lease["lease_id"]
        observed["receipt_task_id"] = receipt["task_id"]
        return b"trusted-supervisor-envelope"

    bridge = OrcaWorkerBridge(
        runtime=runtime,
        worker=lambda instruction, paths: valid_receipt(),
        completion_attestation_provider=provide_attestation,
    )
    result = bridge.run_one(
        owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
        catalog=catalog, now=NOW,
    )

    assert result["status"] == "COMPLETED"
    assert observed == {
        "task_id": "catalog-task-001",
        "lease_id": store.state["tasks"][0]["completion_evidence"]["lease_id"],
        "receipt_task_id": "catalog-task-001",
    }
    evidence = store.state["tasks"][0]["completion_evidence"]
    assert evidence["status"] == "VERIFIED"
    assert evidence["envelope_sha256"] == "e" * 64
    assert evidence["task_id"] == "catalog-task-001"
    assert evidence["owner"] == "worker-1"
    assert evidence["run_id"] == "run-1"


def test_bridge_rejects_non_bytes_attestation_provider_output():
    store, runtime, _, catalog = setup_bridge(
        lambda instruction, paths: valid_receipt()
    )
    bridge = OrcaWorkerBridge(
        runtime=runtime,
        worker=lambda instruction, paths: valid_receipt(),
        completion_attestation_provider=lambda *_: "not-bytes",
    )
    with pytest.raises(OrcaWorkerBridgeError, match="completion_attestation_bytes_invalid"):
        bridge.run_one(
            owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
            catalog=catalog, now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "quarantined"
    assert store.state["active_lease"]["task_id"] == "catalog-task-001"


def test_bridge_rejects_boolean_success_without_receipt(monkeypatch):
    store, _, bridge, catalog = setup_bridge(lambda *_: True)
    with pytest.raises(OrcaWorkerBridgeError, match="worker_receipt_invalid"):
        bridge.run_one(
            owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
            catalog=catalog, now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "quarantined"
    assert store.state["active_lease"]["task_id"] == "catalog-task-001"


def test_bridge_rejects_receipt_identity_substitution():
    store, _, bridge, catalog = setup_bridge(lambda *_: valid_receipt("other-task"))
    with pytest.raises(OrcaWorkerBridgeError, match="worker_receipt_identity_mismatch"):
        bridge.run_one(
            owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
            catalog=catalog, now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "quarantined"
    assert store.state["active_lease"]["task_id"] == "catalog-task-001"


@pytest.mark.parametrize(
    ("mutate", "value"),
    [
        ("gate", "BLOCKED"),
        ("target_sha", "e" * 40),
        ("execution_authorized", True),
        ("patch_authorized", True),
        ("hold_clear_authorized", True),
        ("merge_deploy_authorized", True),
        ("extra_field", "unexpected"),
    ],
)
def test_bridge_rejects_invalid_real_rea_publication_evidence(mutate, value):
    receipt = valid_receipt()
    rea = receipt["result"]["rea"]
    if mutate == "extra_field":
        rea[mutate] = value
    else:
        rea[mutate] = value
    store, _, bridge, catalog = setup_bridge(lambda *_: receipt)
    with pytest.raises(OrcaWorkerBridgeError, match="worker_publish_gates_invalid"):
        bridge.run_one(
            owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
            catalog=catalog, now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "quarantined"
    assert store.state["active_lease"]["task_id"] == "catalog-task-001"


def test_bridge_rejects_missing_rea_evidence_and_fails_closed():
    receipt = valid_receipt()
    receipt["result"]["rea_artifact"] = {"status": "BLOCKED"}
    store, _, bridge, catalog = setup_bridge(lambda *_: receipt)
    with pytest.raises(OrcaWorkerBridgeError, match="worker_rea_evidence_missing"):
        bridge.run_one(
            owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
            catalog=catalog, now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "quarantined"
    assert store.state["active_lease"]["task_id"] == "catalog-task-001"


def test_bridge_rejects_catalog_instruction_substitution_and_fails_task_closed():
    store, _, bridge, catalog = setup_bridge(lambda *_: pytest.fail("worker must not run"))
    catalog["tasks"][0]["instruction"] = "substituted instruction"
    with pytest.raises(OrcaWorkerBridgeError, match="instruction_digest_mismatch"):
        bridge.run_one(
            owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
            catalog=catalog, now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "queued"
    assert store.state["tasks"][0]["attempts"] == 0
    assert store.state["active_lease"] is None


def test_bridge_rejects_wrong_base_sha_before_worker_execution():
    store, _, bridge, catalog = setup_bridge(lambda *_: pytest.fail("worker must not run"))
    with pytest.raises(OrcaWorkerBridgeError, match="task_base_sha_mismatch"):
        bridge.run_one(
            owner="worker-1", run_id="run-1", expected_base_sha="c" * 40,
            catalog=catalog, now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "queued"
    assert store.state["tasks"][0]["attempts"] == 0
    assert store.state["active_lease"] is None


def test_bridge_rejects_catalog_path_scope_expansion():
    task = {
        "task_id": "catalog-task-001",
        "base_sha": BASE_SHA,
        "allowed_paths": ["tests/test_example.py"],
        "instruction_sha256": DIGEST,
    }
    catalog = {
        "tasks": [{
            "id": task["task_id"],
            "instruction": INSTRUCTION,
            "allowed_paths": ["tests/test_example.py", "scripts/unsafe.py"],
        }]
    }
    with pytest.raises(OrcaWorkerBridgeError, match="task_path_scope_mismatch"):
        resolve_claimed_instruction(task, catalog, expected_base_sha=BASE_SHA)


def test_orca_claim_hands_exact_task_to_goal_runtime_and_completes_from_its_row(tmp_path, monkeypatch):
    import json
    from scripts.orca_goal_runtime_adapter import GoalRuntimeWorker
    from scripts.orca_worker_bridge import OrcaWorkerBridge

    for key in (
        "AUTONOMOUS_LOOP_EXECUTION_ENABLED",
        "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY",
        "AUTONOMOUS_TEST_ADMISSION_POLICY",
        "ORCA_GLOBAL_HOLD_CLEAR",
        "ORCA_BUDGET_EVIDENCE_VERIFIED",
    ):
        monkeypatch.setenv(key, "true")
    monkeypatch.setenv("AUTO_APPLY_PATCH", "false")
    monkeypatch.setenv("AUTO_DEPLOY", "false")
    monkeypatch.setenv("CONTROL_TOWER_KILL_SWITCH", "false")
    monkeypatch.setenv("GITHUB_SHA", BASE_SHA)
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_RUN_ID", "48210000000")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    from scripts.orca_budget_attestation import build_attestation
    budget_evidence = build_attestation(
        repository="nonkun12/line-bot",
        repository_private=False,
        runner_label="ubuntu-24.04",
        owner_confirmed="false",
        run_id="48210000000",
        run_attempt="1",
        base_sha=BASE_SHA,
        provider="ollama",
        model="lfm3:1.7b-qad-q4_0",
        endpoint="http://127.0.0.1:11434",
        inference_verified="true",
    )
    budget_path = tmp_path / "orca-budget-attestation.json"
    budget_path.write_text(json.dumps(budget_evidence), encoding="utf-8")
    monkeypatch.setenv("ORCA_BUDGET_ATTESTATION_PATH", str(budget_path))

    store, runtime, _, catalog = setup_bridge(lambda *_: pytest.fail("legacy worker must not run"))
    catalog["tasks"][0]["execution_approved"] = True
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")

    state_path = tmp_path / "autonomous-state.json"
    state_path.write_text(json.dumps({"completed": []}), encoding="utf-8")
    result_row = valid_result()

    def real_goal_runtime_entrypoint(args):
        # Test the existing Goal Runtime entrypoint contract without executing code.
        queue_path = args.task_queue
        queued = json.loads(__import__("pathlib").Path(queue_path).read_text())
        assert queued["max_tasks_per_run"] == 1
        assert queued["tasks"][0]["id"] == "catalog-task-001"
        args.results.write_text(json.dumps(result_row) + "\n", encoding="utf-8")
        return 0

    worker = GoalRuntimeWorker(
        catalog_path=catalog_path,
        state_path=state_path,
        stop_file=tmp_path / "stop",
        goal_state_output=tmp_path / "goal-state.json",
        results_path=tmp_path / "goal-results.jsonl",
        runner=real_goal_runtime_entrypoint,
        current_sha=lambda: BASE_SHA,
    )
    bridge = OrcaWorkerBridge(runtime=runtime, worker=worker)
    with pytest.raises(OrcaWorkerBridgeError, match="completion_attestation_provider_unavailable"):
        bridge.run_one(
            owner="goal-worker",
            run_id="goal-run-1",
            expected_base_sha=BASE_SHA,
            catalog=catalog,
            now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "quarantined"
    assert store.state["active_lease"]["task_id"] == "catalog-task-001"


def test_goal_runtime_adapter_refuses_claim_without_sandbox_attestation(tmp_path, monkeypatch):
    import json
    from scripts.orca_goal_runtime_adapter import run_one, GoalRuntimeAdapterError

    for key in (
        "AUTONOMOUS_LOOP_EXECUTION_ENABLED",
        "AUTONOMOUS_TEST_ADMISSION_POLICY",
        "ORCA_GLOBAL_HOLD_CLEAR",
        "ORCA_BUDGET_EVIDENCE_VERIFIED",
    ):
        monkeypatch.setenv(key, "true")
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY", "false")
    monkeypatch.setenv("AUTO_APPLY_PATCH", "false")
    monkeypatch.setenv("AUTO_DEPLOY", "false")
    monkeypatch.setenv("CONTROL_TOWER_KILL_SWITCH", "false")
    monkeypatch.setenv("GITHUB_SHA", BASE_SHA)

    store, runtime, _, catalog = setup_bridge(lambda *_: pytest.fail("worker must not run"))
    catalog["tasks"][0]["execution_approved"] = True
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    with pytest.raises(GoalRuntimeAdapterError, match="execution_gate_missing:autonomous_test_admission_sandbox_ready"):
        run_one(
            runtime=runtime,
            catalog_path=catalog_path,
            state_path=tmp_path / "state.json",
            stop_file=tmp_path / "stop",
            goal_state_output=tmp_path / "goal-state.json",
            results_path=tmp_path / "results.jsonl",
            owner="goal-worker",
            run_id="goal-run-2",
            expected_base_sha=BASE_SHA,
            runner=lambda _args: pytest.fail("Goal Runtime must not start"),
            current_sha=lambda: BASE_SHA,
        )
    assert store.state["tasks"][0]["status"] == "queued"
    assert store.state["active_lease"] is None


def _set_orca_budget_gate_env(monkeypatch, evidence_path):
    for key in (
        "AUTONOMOUS_LOOP_EXECUTION_ENABLED",
        "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY",
        "AUTONOMOUS_TEST_ADMISSION_POLICY",
        "ORCA_GLOBAL_HOLD_CLEAR",
        "ORCA_BUDGET_EVIDENCE_VERIFIED",
    ):
        monkeypatch.setenv(key, "true")
    monkeypatch.setenv("AUTO_APPLY_PATCH", "false")
    monkeypatch.setenv("AUTO_DEPLOY", "false")
    monkeypatch.setenv("CONTROL_TOWER_KILL_SWITCH", "false")
    monkeypatch.setenv("ORCA_BUDGET_ATTESTATION_PATH", str(evidence_path))
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_RUN_ID", "48210000000")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("GITHUB_SHA", BASE_SHA)


def test_adapter_refuses_budget_gate_without_evidence_file(tmp_path, monkeypatch):
    from scripts.orca_goal_runtime_adapter import (
        GoalRuntimeAdapterError,
        validate_execution_environment,
    )

    _set_orca_budget_gate_env(monkeypatch, tmp_path / "missing-budget-evidence.json")
    with pytest.raises(GoalRuntimeAdapterError, match="budget_attestation_invalid"):
        validate_execution_environment()


def test_adapter_refuses_budget_evidence_bound_to_another_run(tmp_path, monkeypatch):
    import json
    from scripts.orca_budget_attestation import build_attestation
    from scripts.orca_goal_runtime_adapter import (
        GoalRuntimeAdapterError,
        validate_execution_environment,
    )

    evidence = build_attestation(
        repository="nonkun12/line-bot",
        repository_private=False,
        runner_label="ubuntu-24.04",
        owner_confirmed="false",
        run_id="48210000001",
        run_attempt="1",
        base_sha=BASE_SHA,
        provider="ollama",
        model="lfm3:1.7b-qad-q4_0",
        endpoint="http://127.0.0.1:11434",
        inference_verified="true",
    )
    evidence_path = tmp_path / "substituted-budget-evidence.json"
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
    _set_orca_budget_gate_env(monkeypatch, evidence_path)

    with pytest.raises(GoalRuntimeAdapterError, match="budget_attestation_invalid"):
        validate_execution_environment()


def test_verified_handoff_rejects_mismatch_without_releasing_live_lease():
    store, _, bridge, catalog = setup_bridge(lambda *_: valid_receipt())
    _, task = bridge.runtime.claim(
        owner="worker-1", run_id="run-1",
        task_validator=lambda candidate: resolve_claimed_instruction(
            candidate, catalog, expected_base_sha=BASE_SHA
        ) is not None,
        now=NOW,
    )
    with pytest.raises(OrcaWorkerBridgeError, match="rea_handoff"):
        bridge.finalize_verified_handoff_pending_review(
            task=task,
            candidate_evidence="{}\\n",
            handoff={"schema_version": 1, "gate": "REVIEW_REQUIRED"},
            receipt={},
            diff_scan={},
            verification_run={},
            owner="worker-1",
            run_id="run-1",
            now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "claimed"
    assert store.state["active_lease"]["task_id"] == task["task_id"]


def test_verified_handoff_api_is_explicitly_review_only():
    assert "only to review_pending" in (
        OrcaWorkerBridge.finalize_verified_handoff_pending_review.__doc__ or ""
    )


def test_provisional_rea_result_preserves_exact_orca_lease():
    class ProvisionalWorker:
        def run_claimed_task(self, *, task, instruction, allowed_paths):
            return {
                "task_id": task["task_id"],
                "base_sha": task["base_sha"],
                "instruction_sha256": task["instruction_sha256"],
                "allowed_paths": allowed_paths,
                "result": {
                    "task_id": task["task_id"],
                    "base_sha": task["base_sha"],
                    "produced_sha": PRODUCED_SHA,
                    "run_nonce": "d" * 32,
                    "status": "BLOCKED",
                    "finalization_state": "PROVISIONAL",
                    "failure_reason": "rea_artifact_hold",
                    "orca_lease": task["orca_lease"],
                },
            }

    store, _, bridge, catalog = setup_bridge(ProvisionalWorker())
    result = bridge.run_one(
        owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
        catalog=catalog, now=NOW,
    )
    assert result["status"] == "PROVISIONAL_PENDING_REA"
    assert result["completion_authorized"] is False
    assert store.state["tasks"][0]["status"] == "claimed"
    assert store.state["active_lease"]["task_id"] == "catalog-task-001"
    assert store.state["active_lease"]["owner"] == "worker-1"
    assert store.state["active_lease"]["run_id"] == "run-1"


def test_verified_handoff_success_moves_exact_lease_to_review_pending():
    import json
    from scripts.rea_handoff_evidence import validate_independent_diff_evidence, validate_orca_lease_binding

    store, _, bridge, catalog = setup_bridge(lambda *_: valid_receipt())
    source_run_id = 900000000
    verification_run_id = 900000001
    owner = "worker-1"
    run_id = str(source_run_id)
    _, task = bridge.runtime.claim(
        owner=owner, run_id=run_id,
        task_validator=lambda candidate: resolve_claimed_instruction(
            candidate, catalog, expected_base_sha=BASE_SHA
        ) is not None,
        now=NOW,
    )
    lease = store.state["active_lease"]
    nonce = "d" * 32
    row = {
        "task_id": task["task_id"],
        "status": "BLOCKED",
        "exit_code": 1,
        "base_sha": BASE_SHA,
        "produced_sha": PRODUCED_SHA,
        "run_nonce": nonce,
        "failure_reason": "rea_artifact_hold",
        "provisional": True,
        "finalization_state": "PROVISIONAL",
        "task_completed": False,
        "instruction_sha256": DIGEST,
        "allowed_paths_sha256": "a" * 64,
        "rea": {
            "status": "HOLD", "reason_code": "verification_incomplete",
            "tests": "UNKNOWN", "risk": "LOW", "diff_scan": "PASS",
            "stop_state": "INACTIVE", "hold_state": "CLEAR",
            "changed_file_count": 1, "execution_authorized": False,
            "patch_authorized": False, "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
        "rea_artifact": {
            "status": "HOLD", "reason_code": "verification_incomplete",
            "tests": "UNKNOWN", "risk": "LOW", "diff_scan": "PASS",
            "stop_state": "INACTIVE", "hold_state": "CLEAR",
            "changed_file_count": 1, "execution_authorized": False,
            "patch_authorized": False, "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
        "recovery_ai": {"recorded": False, "status": "PROVISIONAL"},
        "control_tower": {
            "recorded": False,
            "orchestration": {
                "phase": "PROVISIONAL", "allow_continue": False,
                "repair_executed": False,
            },
        },
        "execution_approval": {
            "gate": "PASS", "execution_authorized": True, "scope": "execution",
            "task_id": task["task_id"], "base_sha": BASE_SHA,
            "instruction_sha256": DIGEST, "allowed_paths_sha256": "a" * 64,
            "consumption": {
                "gate": "PASS", "reason_code": "approval_consumed_once",
                "marker_sha": BASE_SHA,
                "marker_ref": "refs/heads/rsi-approval-consumed/" + "b" * 64,
            },
        },
        "orca_lease": {
            "lease_id": lease["lease_id"], "owner": owner, "run_id": run_id,
            "expires_at": lease["expires_at"], "source_run_attempt": 1,
        },
    }
    candidate_evidence = json.dumps(row, sort_keys=True) + "\n"
    receipt = {
        "schema_version": 2, "run_id": verification_run_id, "run_attempt": 1,
        "verified_sha": PRODUCED_SHA, "base_sha": BASE_SHA,
        "identity_outcome": "SUCCESS", "test_outcome": "SUCCESS", "risk": "LOW",
        "risk_basis": "trusted_default_branch_scanner_read_only_commit_diff_scan",
        "rea_diff_sha256": "c" * 64, "rea_finding_count": 0,
        "execution_authorized": False, "patch_authorized": False,
        "hold_clear_authorized": False, "merge_deploy_authorized": False,
    }
    diff_scan = {
        "schema_version": 1, "scanner": "rea-readonly-diff", "complete": True,
        "status": "PASS", "base_sha": BASE_SHA, "target_sha": PRODUCED_SHA,
        "diff_sha256": "c" * 64, "risk": "LOW", "findings_count": 0,
        "findings": [],
        "capabilities": {
            "read_only": True, "executes_project_code": False, "runs_tests": False,
            "network_access": False, "patches_tasks_hold_merge_deploy": False,
        },
    }
    verification_run = {"id": verification_run_id, "run_attempt": 1}
    lease_binding = validate_orca_lease_binding(
        {**row, "source_run_id": source_run_id, "source_run_attempt": 1},
        store.state, now=NOW,
    )
    diff_digest = validate_independent_diff_evidence(
        receipt, diff_scan, verification_run,
        expected_run_id=verification_run_id,
        expected_base_sha=BASE_SHA, expected_target_sha=PRODUCED_SHA,
    )
    handoff = {
        "schema_version": 1, "gate": "REVIEW_REQUIRED",
        "reason_code": "independent_diff_scan_passed_human_review_required",
        "task_id": task["task_id"], "base_sha": BASE_SHA,
        "produced_sha": PRODUCED_SHA, "run_nonce": nonce,
        "source_run_id": source_run_id, "source_run_attempt": 1,
        "candidate_branch": f"rea-candidate/{source_run_id}",
        "verification_run_id": verification_run_id,
        "verification_run_attempt": 1, "lease_binding": lease_binding,
        "test_outcome": "SUCCESS", "risk": "LOW",
        "candidate_evidence_sha256": hashlib.sha256(candidate_evidence.encode()).hexdigest(),
        "receipt_sha256": hashlib.sha256(
            json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "diff_scan_sha256": diff_digest, "diff_sha256": diff_scan["diff_sha256"],
        "execution_authorized": False, "patch_authorized": False,
        "hold_clear_authorized": False, "merge_deploy_authorized": False,
    }

    result = bridge.finalize_verified_handoff_pending_review(
        task=task, candidate_evidence=candidate_evidence, handoff=handoff,
        receipt=receipt, diff_scan=diff_scan, verification_run=verification_run,
        owner=owner, run_id=run_id, now=NOW,
    )

    assert result["status"] == "VERIFIED_PENDING_REVIEW"
    assert result["human_review_required"] is True
    assert result["completion_authorized"] is False
    assert store.state["tasks"][0]["status"] == "review_pending"
    assert store.state["tasks"][0]["review_evidence"]["lease_id"] == lease["lease_id"]
    assert store.state["active_lease"] is None
