from __future__ import annotations

import base64
import hashlib
import json
import subprocess
from pathlib import Path

from scripts.recovery_test_cycle import (
    RecoveryTestCycleError,
    _find_patch_row,
    _pytest_args,
    run_cycle,
    validate_candidate_patch,
)


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, text=True, capture_output=True, check=True,
    )
    return result.stdout.strip()


def _patch_fixture(tmp_path: Path) -> tuple[Path, Path, str, dict]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Cycle Test")
    _git(repo, "config", "user.email", "cycle@example.invalid")
    (repo / "tests").mkdir()
    target = repo / "tests" / "test_candidate.py"
    target.write_text("def test_candidate():\n    assert True\n", encoding="utf-8")
    _git(repo, "add", "tests/test_candidate.py")
    _git(repo, "commit", "-qm", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")
    target.write_text("def test_candidate():\n    assert 2 + 2 == 4\n", encoding="utf-8")
    patch_result = subprocess.run(
        ["git", "diff", "--", "tests/test_candidate.py"],
        cwd=repo, text=True, capture_output=True, check=True,
    )
    _git(repo, "checkout", "--", "tests/test_candidate.py")
    patch = patch_result.stdout.encode()
    task_id = "recovery-cycle-test"
    row = {
        "task_id": task_id,
        "patch_base64": base64.b64encode(patch).decode(),
        "patch_sha256": hashlib.sha256(patch).hexdigest(),
        "changed_paths": ["tests/test_candidate.py"],
    }
    results = tmp_path / "results.json"
    results.write_text(json.dumps({"workers": {task_id: row}}), encoding="utf-8")
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({
        "tasks": [{"id": task_id, "allowed_paths": ["tests/test_candidate.py"]}]
    }), encoding="utf-8")
    return repo, results, base_sha, {"catalog": catalog, "row": row, "task_id": task_id}


def test_candidate_patch_digest_and_scope_are_verified(tmp_path: Path) -> None:
    repo, _results, base_sha, data = _patch_fixture(tmp_path)
    patch, paths = validate_candidate_patch(
        data["row"], task_id=data["task_id"], base_sha=base_sha,
        allowed_paths=["tests/"],
    )
    assert patch
    assert paths == ["tests/test_candidate.py"]
    with __import__("pytest").raises(RecoveryTestCycleError, match="candidate_path_outside_task_allowlist"):
        validate_candidate_patch(
            data["row"], task_id=data["task_id"], base_sha=base_sha,
            allowed_paths=["scripts/"],
        )


def test_cycle_retests_candidate_in_disposable_worktree_and_runs_rea(tmp_path: Path) -> None:
    repo, results, base_sha, data = _patch_fixture(tmp_path)
    output = tmp_path / "cycle.json"
    record = run_cycle(
        results_path=results, catalog_path=data["catalog"], repo_root=repo,
        output_path=output, base_sha=base_sha, pytest_timeout=60,
    )
    assert record["status"] == "PASS", json.dumps(record, sort_keys=True)
    assert record["pytest"] == "PASS"
    assert record["rea"] == "PASS"
    assert record["execution_authorized"] is False
    assert record["retry_authorized"] is False
    assert record["resume_authorized"] is False
    assert record["patch_authorized"] is False
    assert record["hold_clear_authorized"] is False
    assert record["task_completion_authorized"] is False
    assert record["dispatch_authorized"] is False
    assert record["merge_deploy_authorized"] is False
    assert json.loads(output.read_text(encoding="utf-8")) == record
    assert _git(repo, "rev-parse", "HEAD") == base_sha
    assert not (repo / "tests" / "test_candidate.py").read_text().endswith("assert 2 + 2 == 4\n")


def test_missing_patch_is_not_misreported_as_success(tmp_path: Path) -> None:
    repo, results, base_sha, data = _patch_fixture(tmp_path)
    results.write_text(json.dumps({"workers": {data["task_id"]: {"status": "FAILED"}}}), encoding="utf-8")
    output = tmp_path / "cycle.json"
    record = run_cycle(
        results_path=results, catalog_path=data["catalog"], repo_root=repo,
        output_path=output, base_sha=base_sha,
    )
    assert record["status"] == "NOT_RUN"
    assert record["reason_code"] == "candidate_patch_missing"
    assert record["pytest"] == "NOT_RUN"
    assert json.loads(output.read_text(encoding="utf-8")) == record


def test_failed_worker_patch_artifact_is_recovered_by_digest_and_base_sha(tmp_path: Path) -> None:
    repo, _results, base_sha, data = _patch_fixture(tmp_path)
    patch = base64.b64decode(data["row"]["patch_base64"])
    artifact = tmp_path / "goal-worker-fixture.patch"
    artifact.write_bytes(patch)
    artifact.with_suffix(".patch.json").write_text(json.dumps({
        "base_sha": base_sha,
        "patch_sha256": hashlib.sha256(patch).hexdigest(),
        "changed_paths": ["tests/test_candidate.py"],
        "worker_returncode": 84,
    }), encoding="utf-8")
    found = _find_patch_row(
        {data["task_id"]: {"status": "FAILED"}},
        base_sha=base_sha, artifact_dir=tmp_path,
    )
    assert found is not None
    verified, paths = validate_candidate_patch(
        found, task_id=data["task_id"], base_sha=base_sha,
        allowed_paths=["tests/"],
    )
    assert verified == patch
    assert paths == ["tests/test_candidate.py"]


def test_pytest_args_targets_changed_test_files_only_for_test_patches(tmp_path: Path) -> None:
    target = tmp_path / "tests" / "test_example.py"
    target.parent.mkdir()
    target.write_text("def test_example(): pass\\n", encoding="utf-8")

    assert _pytest_args(tmp_path, ["tests/test_example.py"]) == [
        "-m", "pytest", "-q", "tests/test_example.py",
    ]


def test_pytest_args_keeps_full_suite_for_production_or_missing_test_paths(tmp_path: Path) -> None:
    assert _pytest_args(tmp_path, ["scripts/example.py"]) == ["-m", "pytest", "-q"]
    assert _pytest_args(tmp_path, ["tests/test_missing.py"]) == ["-m", "pytest", "-q"]
