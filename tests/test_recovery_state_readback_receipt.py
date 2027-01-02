import copy
import hashlib
import json

import pytest

from scripts.recovery_state_readback_receipt import create_readback_receipt


TASK = "task-resume-proof"
REPAIR = "a" * 40


def valid_state():
    return {
        "recovery_ai": {
            "tasks": {
                TASK: {
                    "held": False,
                    "resume_requires_review": False,
                    "resume_reviewed_evidence_status": "VERIFIED",
                    "resume_reviewed_repair_sha": REPAIR,
                    "resume_reviewed_failure_run_id": 101,
                    "resume_reviewed_pytest_run_id": 102,
                    "resume_reviewed_rea_run_id": 103,
                }
            }
        }
    }


def create(state=None, **overrides):
    args = {
        "task_id": TASK,
        "repair_sha": REPAIR,
        "failure_run_id": 101,
        "pytest_run_id": 102,
        "rea_run_id": 103,
        "state_commit_sha": "b" * 40,
    }
    args.update(overrides)
    return create_readback_receipt(valid_state() if state is None else state, **args)


def test_receipt_binds_exact_state_commit_task_candidate_and_run_ids():
    receipt = create()
    assert receipt["receipt_type"] == "recovery_state_readback"
    assert receipt["readback_verified"] is True
    assert receipt["state_commit_sha"] == "b" * 40
    assert receipt["repair_sha"] == REPAIR
    assert receipt["receipt_sha256"] == hashlib.sha256(
        json.dumps(
            {key: value for key, value in receipt.items() if key != "receipt_sha256"},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    assert all(receipt[key] is False for key in (
        "execution_authorized", "patch_authorized", "hold_clear_authorized",
        "recovery_ai_resume_authorized", "merge_deploy_authorized",
    ))


@pytest.mark.parametrize("field,value", [
    ("held", True),
    ("resume_requires_review", True),
    ("resume_reviewed_evidence_status", "PENDING"),
    ("resume_reviewed_repair_sha", "c" * 40),
    ("resume_reviewed_failure_run_id", 999),
    ("resume_reviewed_pytest_run_id", 999),
    ("resume_reviewed_rea_run_id", 999),
])
def test_mismatched_durable_task_readback_is_rejected(field, value):
    state = valid_state()
    state["recovery_ai"]["tasks"][TASK][field] = value
    with pytest.raises(ValueError, match="does not match"):
        create(state)


@pytest.mark.parametrize("overrides", [
    {"repair_sha": "not-a-sha"},
    {"state_commit_sha": "not-a-sha"},
    {"failure_run_id": 0},
    {"pytest_run_id": 101},
    {"rea_run_id": True},
    {"task_id": "../unsafe"},
])
def test_invalid_identity_or_digest_is_rejected(overrides):
    with pytest.raises(ValueError):
        create(**overrides)


def test_state_document_digest_changes_when_any_durable_state_changes():
    first = create()
    changed = valid_state()
    changed["unrelated_durable_marker"] = "changed"
    second = create(changed)
    assert first["state_document_sha256"] != second["state_document_sha256"]
    assert first["receipt_sha256"] != second["receipt_sha256"]


def test_input_state_is_not_mutated():
    state = valid_state()
    before = copy.deepcopy(state)
    create(state)
    assert state == before
