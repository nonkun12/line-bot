import hashlib

import pytest

from scripts.orca_queue_admit import AdmissionError, admit_task


BASE_SHA = "a" * 40
INSTRUCTION = "Add one test-only regression."
TASK = {
    "task_id": "task-admit-1",
    "base_sha": BASE_SHA,
    "allowed_paths": ["tests/test_orca_queue_engine.py"],
    "instruction_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest(),
}
APPROVAL = {
    "approval_id": "approval-admit-1",
    "task_id": TASK["task_id"],
    "base_sha": BASE_SHA,
    "allowed_paths": TASK["allowed_paths"],
    "instruction_sha256": TASK["instruction_sha256"],
    "expires_at": "2099-01-01T00:00:00Z",
}
CATALOG = {"tasks": [{
    "id": TASK["task_id"],
    "instruction": INSTRUCTION,
    "allowed_paths": TASK["allowed_paths"],
    "execution_approved": True,
}]}


class RecordingRuntime:
    def __init__(self):
        self.calls = []

    def admit(self, task, approval):
        self.calls.append((task, approval))
        return "f" * 40


def test_admit_task_persists_only_catalog_bound_approved_task():
    runtime = RecordingRuntime()
    result = admit_task(
        task=TASK, approval=APPROVAL, catalog=CATALOG,
        runtime=runtime, expected_base_sha=BASE_SHA,
    )
    assert result == "f" * 40
    assert runtime.calls == [(TASK, APPROVAL)]


@pytest.mark.parametrize("change,reason", [
    ({"base_sha": "b" * 40}, "admission_base_sha_mismatch"),
    ({"instruction_sha256": "d" * 64}, "admission_catalog_instruction_digest_mismatch"),
    ({"allowed_paths": ["scripts/worker.py"]}, "admission_catalog_path_scope_mismatch"),
])
def test_admit_task_rejects_scope_mismatch_before_store_write(change, reason):
    runtime = RecordingRuntime()
    with pytest.raises(AdmissionError, match=reason):
        admit_task(
            task={**TASK, **change}, approval=APPROVAL, catalog=CATALOG,
            runtime=runtime, expected_base_sha=BASE_SHA,
        )
    assert runtime.calls == []


def test_admit_task_rejects_catalog_entry_without_execution_approval():
    runtime = RecordingRuntime()
    catalog = {"tasks": [{**CATALOG["tasks"][0], "execution_approved": False}]}
    with pytest.raises(AdmissionError, match="admission_catalog_execution_not_approved"):
        admit_task(
            task=TASK, approval=APPROVAL, catalog=catalog,
            runtime=runtime, expected_base_sha=BASE_SHA,
        )
    assert runtime.calls == []


def test_admit_task_rejects_duplicate_catalog_identity():
    runtime = RecordingRuntime()
    catalog = {"tasks": [CATALOG["tasks"][0], CATALOG["tasks"][0]]}
    with pytest.raises(AdmissionError, match="admission_catalog_task_missing_or_ambiguous"):
        admit_task(
            task=TASK, approval=APPROVAL, catalog=catalog,
            runtime=runtime, expected_base_sha=BASE_SHA,
        )
    assert runtime.calls == []
