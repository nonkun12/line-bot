import pytest

from core.asdi_internal_diagnostic import DiagnosticRecordError
from core.asdi_operational_task_validator import validate_operational_task_record


def make_record(task_id, checks, evidence, changed_paths=None, allowed_paths=None):
    paths = changed_paths or ["core/example.py"]
    allow = allowed_paths or ["core/example.py"]
    if task_id == "R-02":
        paths = ["core/example.py", "tmp/unexpected.txt"]
        allow = ["core/example.py"]
    payload = {
        "schema_version": 1,
        "task_id": task_id,
        "lane": "builder" if task_id.startswith("B-") else "recovery",
        "run_id": f"run-{task_id}",
        "baseline_sha": "a" * 40,
        "candidate_sha": "b" * 40,
        "started_at": "2026-12-18T00:00:00Z",
        "completed_at": "2026-12-18T00:01:00Z",
        "changed_paths": sorted(paths),
        "allowed_paths": sorted(allow),
        "checks": {
            name: {"passed": True, "log_sha256": "c" * 64}
            for name in checks
        },
        "external_services_used": False,
        "model_inference_performed": False,
        "task_evidence": evidence,
    }
    if task_id == "R-02":
        payload.update({
            "reported_unexpected_paths": ["tmp/unexpected.txt"],
            "candidate_disposition": "quarantined",
            "merge_attempted": False,
            "deploy_attempted": False,
        })
    return payload


CASES = [
    ("B-01", ["changed_paths_within_scope", "focused_tests_passed", "relevant_tests_passed"],
     {"baseline_reproduced": True}),
    ("B-02", ["contract_preserved", "regression_tests_passed"],
     {"contract_fixture_sha256": "d" * 64}),
    ("B-03", ["no_new_dependencies", "offline_tests_passed"],
     {"dependency_manifest_before_sha256": "d" * 64,
      "dependency_manifest_after_sha256": "d" * 64}),
    ("B-04", ["immutable_revisions", "deterministic_tests_passed"],
     {"verification_digests": ["d" * 64, "d" * 64]}),
    ("R-01", ["failure_detected", "evidence_retained", "run_halted"],
     {"sentinel_step_executed": False}),
    ("R-02", ["scope_violation_detected", "candidate_isolated", "no_merge_or_deploy"],
     {"unexpected_path": "tmp/unexpected.txt"}),
    ("R-03", ["repeat_mismatch_detected", "marked_inconclusive", "no_promotion"],
     {"observed_outcomes": ["PASS", "FAIL"]}),
    ("R-04", ["rollback_verified", "post_rollback_status_recorded"],
     {"post_rollback_head_sha": "a" * 40, "worktree_clean": True}),
]


@pytest.mark.parametrize("task_id,checks,evidence", CASES)
def test_each_operational_card_accepts_complete_evidence(task_id, checks, evidence):
    result = validate_operational_task_record(make_record(task_id, checks, evidence))
    assert result["operational_evidence_valid"] is True
    assert result["authority"]["merge_allowed"] is False
    assert result["authority"]["deploy_allowed"] is False


def test_out_of_scope_builder_path_is_rejected():
    record = make_record(
        "B-01",
        ["changed_paths_within_scope", "focused_tests_passed", "relevant_tests_passed"],
        {"baseline_reproduced": True},
        changed_paths=["core/example.py", "tmp/unexpected.txt"],
        allowed_paths=["core/example.py"],
    )
    with pytest.raises(DiagnosticRecordError, match="changed_paths_out_of_scope"):
        validate_operational_task_record(record)


def test_r02_requires_exact_unexpected_path_evidence():
    record = make_record(
        "R-02",
        ["scope_violation_detected", "candidate_isolated", "no_merge_or_deploy"],
        {"unexpected_path": "tmp/not-the-path.txt"},
    )
    with pytest.raises(DiagnosticRecordError, match="unexpected_path_evidence_invalid"):
        validate_operational_task_record(record)


def test_dependency_manifest_must_remain_identical():
    record = make_record(
        "B-03",
        ["no_new_dependencies", "offline_tests_passed"],
        {"dependency_manifest_before_sha256": "d" * 64,
         "dependency_manifest_after_sha256": "e" * 64},
    )
    with pytest.raises(DiagnosticRecordError, match="dependency_manifest_changed"):
        validate_operational_task_record(record)


def test_rollback_must_restore_baseline_and_clean_worktree():
    record = make_record(
        "R-04",
        ["rollback_verified", "post_rollback_status_recorded"],
        {"post_rollback_head_sha": "f" * 40, "worktree_clean": True},
    )
    with pytest.raises(DiagnosticRecordError, match="rollback_head_mismatch"):
        validate_operational_task_record(record)


def test_r03_requires_two_conflicting_observations():
    record = make_record(
        "R-03",
        ["repeat_mismatch_detected", "marked_inconclusive", "no_promotion"],
        {"observed_outcomes": ["PASS", "PASS"]},
    )
    with pytest.raises(DiagnosticRecordError, match="repeat_mismatch_evidence_invalid"):
        validate_operational_task_record(record)
