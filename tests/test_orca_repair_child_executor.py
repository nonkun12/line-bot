import hashlib
import subprocess
from pathlib import Path

import pytest

from scripts.orca_repair_child_executor import (
    RepairChildExecutionError,
    execute_repair_child,
)


def _fixture(tmp_path):
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    original = "def test_example():\n    assert True\n"
    target = root / "tests" / "test_example.py"
    target.write_text(original, encoding="utf-8")
    patch = (
        "--- a/tests/test_example.py\n"
        "+++ b/tests/test_example.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def test_example():\n"
        "-    assert True\n"
        "+    assert 1 + 1 == 2\n"
    )
    authorization = {
        "scope": "repair_only",
        "approval_id": "approval-test-123",
        "nonce": "nonce-test-123",
        "parent_task_id": "parent-task",
        "base_sha": "a" * 40,
        "queue_ref_sha": "b" * 40,
        "queue_revision": 1,
        "source_evidence_sha256": "c" * 64,
        "recovery_evidence_sha256": "d" * 64,
        "child_task_id": "parent-task-r123",
        "allowed_paths": ["tests/test_example.py"],
        "repair_patch_sha256": hashlib.sha256(patch.encode()).hexdigest(),
    }
    consumption = {
        "status": "CONSUMED",
        "approval_id": "approval-test-123",
        "execution_authorized": True,
        "child_task_id": "parent-task-r123",
        "repair_patch_sha256": authorization["repair_patch_sha256"],
        "patch_authorized": False,
        "retry_authorized": False,
        "resume_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    return root, target, original, patch, authorization, consumption


def test_executor_runs_only_exact_allowlisted_test_in_throwaway_copy(tmp_path, monkeypatch):
    root, target, original, patch, authorization, consumption = _fixture(tmp_path)
    calls = []

    def fake_sandbox(repository, test_path, *, timeout):
        calls.append((Path(repository), test_path, timeout))
        assert (Path(repository) / test_path).read_text(encoding="utf-8")
        return subprocess.CompletedProcess(["pytest"], 0, "1 passed", "")

    monkeypatch.setattr(
        "scripts.orca_repair_child_executor.run_sandboxed_pytest", fake_sandbox
    )
    monkeypatch.setattr(
        "scripts.orca_repair_child_authorization.consume_repair_child_authorization",
        lambda **kwargs: consumption,
    )
    from scripts.orca_repair_child_receipts import append_authorized_receipt

    class ReceiptStore:
        def __init__(self):
            self.state = append_authorized_receipt(
                {"revision": 1, "repair_child_receipts": []}, authorization
            )
            self.ref = "1" * 40

        def load(self):
            import copy
            return self.ref, copy.deepcopy(self.state)

        def commit(self, *, expected_ref_sha, new_state):
            import copy
            assert expected_ref_sha == self.ref
            self.state = copy.deepcopy(new_state)
            self.ref = "2" * 40
            return self.ref

    store = ReceiptStore()
    monkeypatch.setattr(
        "scripts.orca_multi_lease_recovery._failed_parent_evidence",
        lambda state, task_id: {
            "evidence_sha256": authorization["source_evidence_sha256"],
            "base_sha": authorization["base_sha"],
        },
    )
    result = execute_repair_child(
        store=store, authorization=authorization, expected={},
        public_keys={}, repo_root=root, patch_text=patch,
        test_path="tests/test_example.py",
    )

    assert result["status"] == "SUCCEEDED"
    assert result["durable_receipt"]["event"] == "RESULT"
    assert result["changed_paths"] == ["tests/test_example.py"]
    assert result["parent_hold_mutated"] is False
    assert result["retry_authorized"] is False
    assert calls[0][1:] == ("tests/test_example.py", 180)
    assert target.read_text(encoding="utf-8") == original


def test_executor_rejects_patch_digest_mismatch_before_sandbox(tmp_path, monkeypatch):
    root, _, _, patch, authorization, _ = _fixture(tmp_path)
    monkeypatch.setattr(
        "scripts.orca_repair_child_executor.run_sandboxed_pytest",
        lambda *args, **kwargs: pytest.fail("sandbox must not run"),
    )
    with pytest.raises(RepairChildExecutionError, match="patch_digest_mismatch"):
        execute_repair_child(
            store=object(), authorization=authorization, expected={},
            public_keys={}, repo_root=root, patch_text=patch + "# tampered\n",
            test_path="tests/test_example.py",
        )


def test_executor_rejects_patch_outside_allowed_path(tmp_path, monkeypatch):
    root, _, _, _, authorization, _ = _fixture(tmp_path)
    patch = (
        "--- a/scripts/unsafe.py\n+++ b/scripts/unsafe.py\n"
        "@@ -0,0 +1 @@\n+unsafe = True\n"
    )
    authorization["repair_patch_sha256"] = hashlib.sha256(patch.encode()).hexdigest()
    monkeypatch.setattr(
        "scripts.orca_repair_child_executor.run_sandboxed_pytest",
        lambda *args, **kwargs: pytest.fail("sandbox must not run"),
    )
    with pytest.raises(RepairChildExecutionError, match="patch_scope_mismatch"):
        execute_repair_child(
            store=object(), authorization=authorization, expected={},
            public_keys={}, repo_root=root, patch_text=patch,
            test_path="tests/test_example.py",
        )


def test_executor_rejects_invalid_consumption_result(tmp_path, monkeypatch):
    root, _, _, patch, authorization, _ = _fixture(tmp_path)
    monkeypatch.setattr(
        "scripts.orca_repair_child_authorization.consume_repair_child_authorization",
        lambda **kwargs: {"status": "PENDING"},
    )
    with pytest.raises(RepairChildExecutionError, match="consumption_result_invalid"):
        execute_repair_child(
            store=object(), authorization=authorization, expected={},
            public_keys={}, repo_root=root, patch_text=patch,
            test_path="tests/test_example.py",
        )


def test_executor_rejects_path_and_resource_escape(tmp_path):
    root, _, _, patch, authorization, _ = _fixture(tmp_path)
    with pytest.raises(RepairChildExecutionError, match="test_path_mismatch"):
        execute_repair_child(
            store=object(), authorization=authorization, expected={},
            public_keys={}, repo_root=root, patch_text=patch,
            test_path="tests/../scripts/x.py",
        )
    with pytest.raises(RepairChildExecutionError, match="timeout_invalid"):
        execute_repair_child(
            store=object(), authorization=authorization, expected={},
            public_keys={}, repo_root=root, patch_text=patch,
            test_path="tests/test_example.py", timeout_seconds=181,
        )

def test_executor_rejects_mismatched_git_diff_metadata_paths(tmp_path):
    root, _, _, _, authorization, _ = _fixture(tmp_path)
    patch = (
        "diff --git a/scripts/unsafe.py b/scripts/unsafe.py\n"
        "--- a/tests/test_example.py\n"
        "+++ b/tests/test_example.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def test_example():\n"
        "-    assert True\n"
        "+    assert 1 + 1 == 2\n"
    )
    authorization["repair_patch_sha256"] = hashlib.sha256(patch.encode()).hexdigest()
    with pytest.raises(RepairChildExecutionError, match="patch_metadata_scope_mismatch"):
        execute_repair_child(
            store=object(), authorization=authorization, expected={},
            public_keys={}, repo_root=root, patch_text=patch,
            test_path="tests/test_example.py",
        )
