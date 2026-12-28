import hashlib

import pytest

from scripts.orca_queue_admit import (
    AdmissionError, _safe_diagnostic_reason, admit_task,
)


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

    def admit(self, task, approval, *, now=None):
        self.calls.append((task, approval))
        return "f" * 40


def test_admit_task_persists_only_catalog_bound_approved_task():
    runtime = RecordingRuntime()
    result = admit_task(
        task=TASK, approval=APPROVAL, catalog=CATALOG,
        runtime=runtime, expected_base_sha=BASE_SHA,
    )
    assert result == "f" * 40
    assert len(runtime.calls) == 1
    assert runtime.calls[0][0] == {**TASK, "max_attempts": 1}
    assert runtime.calls[0][1] == APPROVAL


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


def test_admit_task_rejects_unsigned_caller_controlled_retry_limit():
    runtime = RecordingRuntime()
    with pytest.raises(AdmissionError, match="admission_task_fields_invalid"):
        admit_task(
            task={**TASK, "max_attempts": 3}, approval=APPROVAL, catalog=CATALOG,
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


def test_admission_entrypoint_integrates_real_signature_and_one_time_queue_persistence():
    import base64
    from datetime import datetime, timedelta, timezone

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.orca_approval_verifier import (
        build_ed25519_verifier, canonical_payload,
    )
    from scripts.orca_queue_runtime import OrcaQueueRuntime

    now = datetime.now(timezone.utc)
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    keys = {"admission-test": base64.b64encode(public_key).decode("ascii")}

    class DurableMemoryStore:
        def __init__(self):
            self.sha = "e" * 40
            self.state = {
                "schema_version": 1, "revision": 1, "global_hold": False,
                "emergency_stop": False, "emergency_stop_event": None,
                "tasks": [], "active_lease": None, "consumed_approval_ids": [],
            }

        def load(self):
            return self.sha, self.state

        def commit(self, *, expected_ref_sha, new_state):
            assert expected_ref_sha == self.sha
            self.state = new_state
            self.sha = "f" * 40
            return self.sha

    task = {
        **TASK,
        "base_sha": "a" * 40,
    }
    approval = {
        "schema_version": 1,
        "approval_id": "approval-integrated-1",
        "task_id": task["task_id"],
        "base_sha": task["base_sha"],
        "allowed_paths": task["allowed_paths"],
        "instruction_sha256": task["instruction_sha256"],
        "issued_at": (now - timedelta(minutes=1)).isoformat(),
        "expires_at": (now + timedelta(minutes=15)).isoformat(),
        "key_id": "admission-test",
    }
    approval["signature"] = base64.b64encode(
        private_key.sign(canonical_payload({**approval, "signature": ""}))
    ).decode("ascii")

    store = DurableMemoryStore()
    runtime = OrcaQueueRuntime(
        store=store,
        approval_verifier=build_ed25519_verifier(keys, clock=lambda: now),
    )
    catalog = {
        "tasks": [{
            "id": task["task_id"],
            "instruction": INSTRUCTION,
            "allowed_paths": task["allowed_paths"],
            "execution_approved": True,
        }]
    }

    result = admit_task(
        task=task, approval=approval, catalog=catalog,
        runtime=runtime, expected_base_sha=task["base_sha"], now=now
    )
    assert result == "f" * 40
    assert store.state["tasks"][0]["status"] == "queued"
    assert store.state["tasks"][0]["approval_id"] == approval["approval_id"]
    assert store.state["consumed_approval_ids"] == [approval["approval_id"]]

    replay_task = {**task, "task_id": "task-admit-2"}
    replay_approval = {
        **approval,
        "task_id": replay_task["task_id"],
    }
    replay_approval["signature"] = base64.b64encode(
        private_key.sign(canonical_payload({
            **replay_approval, "signature": "",
        }))
    ).decode("ascii")
    replay_catalog = {
        "tasks": [
            *catalog["tasks"],
            {
                "id": replay_task["task_id"],
                "instruction": INSTRUCTION,
                "allowed_paths": replay_task["allowed_paths"],
                "execution_approved": True,
            },
        ]
    }
    with pytest.raises(ValueError, match="approval_replay_rejected"):
        admit_task(
            task=replay_task, approval=replay_approval, catalog=replay_catalog,
            runtime=runtime, expected_base_sha=replay_task["base_sha"], now=now
        )
    assert len(store.state["tasks"]) == 1


def test_admission_entrypoint_does_not_persist_a_tampered_signature():
    import base64
    from datetime import datetime, timedelta, timezone

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.orca_approval_verifier import (
        build_ed25519_verifier, canonical_payload,
    )
    from scripts.orca_queue_runtime import OrcaQueueRuntime

    now = datetime.now(timezone.utc)
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )

    class EmptyStore:
        def __init__(self):
            self.sha = "e" * 40
            self.state = {
                "schema_version": 1, "revision": 1, "global_hold": False,
                "emergency_stop": False, "emergency_stop_event": None,
                "tasks": [], "active_lease": None, "consumed_approval_ids": [],
            }

        def load(self):
            return self.sha, self.state

        def commit(self, *, expected_ref_sha, new_state):
            self.state = new_state
            self.sha = "f" * 40
            return self.sha

    task = {**TASK, "base_sha": "a" * 40}
    approval = {
        "schema_version": 1,
        "approval_id": "approval-integrated-tampered",
        "task_id": task["task_id"],
        "base_sha": task["base_sha"],
        "allowed_paths": task["allowed_paths"],
        "instruction_sha256": task["instruction_sha256"],
        "issued_at": (now - timedelta(minutes=1)).isoformat(),
        "expires_at": (now + timedelta(minutes=15)).isoformat(),
        "key_id": "admission-test",
    }
    approval["signature"] = base64.b64encode(
        private_key.sign(canonical_payload({**approval, "signature": ""}))
    ).decode("ascii")
    approval["signature"] = base64.b64encode(b"x" * 64).decode("ascii")

    store = EmptyStore()
    runtime = OrcaQueueRuntime(
        store=store,
        approval_verifier=build_ed25519_verifier(
            {"admission-test": base64.b64encode(public_key).decode("ascii")},
            clock=lambda: now,
        ),
    )
    catalog = {
        "tasks": [{
            "id": task["task_id"],
            "instruction": INSTRUCTION,
            "allowed_paths": task["allowed_paths"],
            "execution_approved": True,
        }]
    }

    with pytest.raises(ValueError, match="approval_verification_failed"):
        admit_task(
            task=task, approval=approval, catalog=catalog,
            runtime=runtime, expected_base_sha=task["base_sha"], now=now
        )
    assert store.state["tasks"] == []
    assert store.state["consumed_approval_ids"] == []


def test_admission_script_imports_package_when_invoked_like_workflow(tmp_path):
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[1]
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": ".",
        "ORCA_ADMISSION_TASK_JSON": "{}",
        "ORCA_ADMISSION_APPROVAL_JSON": "{}",
        "ORCA_APPROVAL_PUBLIC_KEYS_JSON": "{}",
        "GITHUB_REPOSITORY": "nonkun12/line-bot",
        "GITHUB_SHA": "a" * 40,
        "GITHUB_TOKEN": "",
    }
    completed = subprocess.run(
        [sys.executable, "scripts/orca_queue_admit.py"],
        cwd=repo_root,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 2
    assert "ModuleNotFoundError" not in completed.stderr
    output = json.loads(completed.stdout.strip().splitlines()[-1])
    assert output["status"] == "BLOCKED"
    assert output["reason_code"] == "admission_github_identity_missing"



def test_safe_diagnostic_reason_preserves_only_known_internal_codes():
    from scripts.orca_approval_verifier import ApprovalVerificationError
    from scripts.orca_github_queue_store import QueueStoreError
    from scripts.orca_state_branch_guard import OrcaStateBranchGuardError

    assert _safe_diagnostic_reason(AdmissionError("admission_catalog_unavailable")) == (
        "admission_catalog_unavailable"
    )
    assert _safe_diagnostic_reason(ApprovalVerificationError("approval_signature_invalid")) == (
        "approval_signature_invalid"
    )
    assert _safe_diagnostic_reason(QueueStoreError("github_api_write_or_read_rejected")) == (
        "github_api_write_or_read_rejected"
    )
    assert _safe_diagnostic_reason(
        OrcaStateBranchGuardError("orca_state_branch_not_protected")
    ) == "orca_state_branch_not_protected"


def test_safe_diagnostic_reason_redacts_unknown_or_unstructured_exception_text():
    class ProviderError(RuntimeError):
        pass

    assert _safe_diagnostic_reason(
        ProviderError("authorization Bearer do-not-log-this")
    ) == "admission_runtime_failed"
    assert _safe_diagnostic_reason(
        AdmissionError("authorization Bearer do-not-log-this")
    ) == "admission_runtime_failed"
