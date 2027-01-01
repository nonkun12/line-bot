import hashlib
import json

import pytest

from scripts import orca_multi_lease_signed_admit as admission
from scripts.orca_multi_lease_queue import new_state


BASE = "c21a9deaef9ae74ac738376242989a5d60aac493"
TASK_SPECS = [
    ("recovery-ai-state-isolation", "tests/test_recovery_ai.py", "Recovery isolation regression."),
    ("router-regression-general-request-metadata", "tests/test_management_router.py", "Router metadata regression."),
    ("english-core-image-rotation-user-isolation", "tests/test_english_learning.py", "English history isolation regression."),
]


def fixture_data():
    catalog_rows = []
    tasks = []
    approvals = []
    for task_id, path, instruction in TASK_SPECS:
        catalog_rows.append({
            "id": task_id,
            "execution_approved": True,
            "instruction": instruction,
            "allowed_paths": [path],
        })
        tasks.append({
            "task_id": task_id,
            "base_sha": BASE,
            "allowed_paths": [path],
            "instruction_sha256": hashlib.sha256(instruction.encode()).hexdigest(),
        })
        approvals.append({"task_id": task_id, "test_signature": "mocked"})
    return tasks, approvals, {"tasks": catalog_rows}


class FakeStore:
    def __init__(self, state=None):
        self.state = state or new_state()
        self.committed = None

    def load(self):
        return "d" * 40, self.state

    def commit(self, *, expected_ref_sha, new_state):
        assert expected_ref_sha == "d" * 40
        self.committed = new_state
        return "e" * 40


@pytest.fixture
def configured(monkeypatch):
    tasks, approvals, catalog = fixture_data()
    monkeypatch.setenv("ORCA_MULTI_LEASE_TASKS_JSON", json.dumps(tasks))
    monkeypatch.setenv("ORCA_MULTI_LEASE_APPROVALS_JSON", json.dumps(approvals))
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", json.dumps(catalog))
    monkeypatch.setenv("ORCA_APPROVAL_PUBLIC_KEYS_JSON", json.dumps({"test-key": "public"}))
    monkeypatch.setenv("GITHUB_SHA", BASE)
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("ORCA_STATE_BRANCH", "orca-state")
    store = FakeStore()
    monkeypatch.setattr(admission, "GitHubMultiLeaseStateStore", lambda **_kwargs: store)
    monkeypatch.setattr(admission, "require_protected_branch", lambda **_kwargs: None)
    monkeypatch.setattr(admission, "verify_ed25519_approval", lambda *_args: True)
    return tasks, approvals, catalog, store


@pytest.mark.parametrize("count", [0, 1, 2, 4])
def test_rejects_any_task_count_other_than_three(configured, monkeypatch, count):
    tasks, approvals, _catalog, store = configured
    invalid_tasks = tasks[:count] if count < 4 else tasks + [dict(tasks[-1], task_id="extra-task")]
    monkeypatch.setenv("ORCA_MULTI_LEASE_TASKS_JSON", json.dumps(invalid_tasks))
    with pytest.raises(SystemExit, match="exactly_three_tasks_required"):
        admission.main()
    assert store.committed is None


def test_rejects_approval_count_mismatch(configured, monkeypatch):
    _tasks, approvals, _catalog, store = configured
    monkeypatch.setenv("ORCA_MULTI_LEASE_APPROVALS_JSON", json.dumps(approvals[:2]))
    with pytest.raises(SystemExit, match="exactly_three_approvals_required"):
        admission.main()
    assert store.committed is None


def test_rejects_catalog_task_without_execution_approval(configured, monkeypatch):
    _tasks, _approvals, catalog, store = configured
    catalog["tasks"][1]["execution_approved"] = False
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", json.dumps(catalog))
    with pytest.raises(SystemExit, match="catalog_task_not_execution_approved"):
        admission.main()
    assert store.committed is None


@pytest.mark.parametrize("field,value", [
    ("allowed_paths", ["tests/other.py"]),
    ("instruction_sha256", "f" * 64),
    ("base_sha", "a" * 40),
])
def test_rejects_scope_or_base_mismatch(configured, monkeypatch, field, value):
    tasks, _approvals, _catalog, store = configured
    tasks[0][field] = value
    monkeypatch.setenv("ORCA_MULTI_LEASE_TASKS_JSON", json.dumps(tasks))
    with pytest.raises(SystemExit, match="catalog_scope_or_base_mismatch"):
        admission.main()
    assert store.committed is None


def test_rejects_duplicate_task_ids(configured, monkeypatch):
    tasks, _approvals, _catalog, store = configured
    tasks[1]["task_id"] = tasks[0]["task_id"]
    monkeypatch.setenv("ORCA_MULTI_LEASE_TASKS_JSON", json.dumps(tasks))
    with pytest.raises(SystemExit, match="task_id_invalid_or_reused"):
        admission.main()
    assert store.committed is None


def test_rejects_signature_failure_before_branch_or_queue_write(configured, monkeypatch):
    _tasks, _approvals, _catalog, store = configured
    monkeypatch.setattr(
        admission, "verify_ed25519_approval",
        lambda *_args: (_ for _ in ()).throw(ValueError("approval_signature_invalid")),
    )
    with pytest.raises(ValueError, match="approval_signature_invalid"):
        admission.main()
    assert store.committed is None


def test_rejects_unprotected_state_branch_before_queue_write(configured, monkeypatch):
    _tasks, _approvals, _catalog, store = configured
    monkeypatch.setattr(
        admission, "require_protected_branch",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("branch_not_protected")),
    )
    with pytest.raises(RuntimeError, match="branch_not_protected"):
        admission.main()
    assert store.committed is None


def test_rejects_held_queue_and_existing_task_without_write(configured, monkeypatch):
    tasks, _approvals, _catalog, store = configured
    store.state = new_state(global_hold=True)
    with pytest.raises(SystemExit, match="multi_lease_queue_held"):
        admission.main()
    store.state = new_state(tasks=[{
        "task_id": tasks[0]["task_id"], "base_sha": BASE, "status": "queued",
        "attempts": 0, "max_attempts": 1, "active_lease_id": None,
        "approval": {"task_id": tasks[0]["task_id"]},
    }])
    with pytest.raises(SystemExit, match="task_already_present"):
        admission.main()
    assert store.committed is None


def test_admits_exactly_three_signed_tasks_in_one_queue_revision(configured, capsys):
    _tasks, _approvals, _catalog, store = configured
    admission.main()
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "THREE_TASKS_ADMITTED_PENDING_WORKER_DISPATCH"
    assert len(receipt["task_ids"]) == 3
    assert receipt["queue_revision"] == 1
    assert receipt["execution_started"] is False
    assert receipt["patch_authorized"] is False
    assert receipt["merge_deploy_authorized"] is False
    assert store.committed["revision"] == 1
    assert [task["status"] for task in store.committed["tasks"]] == ["queued"] * 3
