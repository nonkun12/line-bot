from __future__ import annotations

import copy

import pytest

from scripts.loop_continuation_policy import (
    evaluate_continuation,
    sign_evidence,
    verify_signature,
)

KEY = b"test-only-continuation-secret-key-32bytes"
SHA = "a" * 40
NOW = 1_800_000_000


def valid_evidence() -> dict:
    evidence = {
        "schema_version": 1,
        "issued_at": NOW - 30,
        "expires_at": NOW + 300,
        "source_run_id": 12345,
        "cycle_index": 1,
        "max_cycles": 3,
        "task_id": "task.safe-change",
        "task_count": 1,
        "task_status": "PASS",
        "final_outcome": "PASS",
        "rea_status": "PASS",
        "human_review_required": False,
        "hold_clear_authorized": False,
        "merge_authorized": False,
        "deploy_authorized": False,
        "produced_sha": SHA,
    }
    evidence["signature"] = sign_evidence(evidence, KEY)
    return evidence


def evaluate(evidence: dict, **overrides):
    args = {
        "key": KEY,
        "expected_sha": SHA,
        "now": NOW,
        "chain_enabled": True,
        "emergency_stop": False,
        "billing_guard_confirmed": True,
        "budget_ok": True,
        "next_task_available": True,
        "duplicate_dispatch": False,
    }
    args.update(overrides)
    return evaluate_continuation(evidence, **args)


def test_valid_signed_single_task_pass_allows_bounded_next_cycle():
    result = evaluate(valid_evidence())
    assert result["decision"] == "CONTINUE"
    assert result["next_cycle_index"] == 2
    assert result["max_cycles"] == 3
    assert result["dispatch_authorized"] is True
    assert result["merge_authorized"] is False
    assert result["deploy_authorized"] is False
    assert result["requires_fresh_task_approval"] is True


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("final_outcome", "BLOCKED", "source_loop_not_pass"),
        ("task_status", "FAIL", "task_status_not_eligible"),
        ("task_count", 2, "exactly_one_task_required"),
        ("rea_status", "HOLD", "rea_not_passed"),
        ("rea_status", "VERIFIED_PENDING_REVIEW", "rea_not_passed"),
        ("human_review_required", True, "human_review_required"),
        ("hold_clear_authorized", True, "hold_clear_authority_must_not_be_inherited"),
        ("merge_authorized", True, "merge_authority_must_not_be_inherited"),
        ("deploy_authorized", True, "deploy_authority_must_not_be_inherited"),
    ],
)
def test_unsafe_evidence_never_chains(field, value, reason):
    evidence = valid_evidence()
    evidence[field] = value
    evidence["signature"] = sign_evidence(evidence, KEY)
    result = evaluate(evidence)
    assert result["decision"] == "STOP"
    assert result["reason"] == reason
    assert result["dispatch_authorized"] is False


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"chain_enabled": False}, "chain_disabled"),
        ({"emergency_stop": True}, "emergency_stop"),
        ({"billing_guard_confirmed": False}, "billing_guard_unconfirmed"),
        ({"budget_ok": False}, "budget_limit"),
        ({"next_task_available": False}, "no_next_task"),
        ({"duplicate_dispatch": True}, "duplicate_dispatch"),
        ({"expected_sha": "b" * 40}, "source_sha_mismatch"),
    ],
)
def test_runtime_guard_failure_stops(override, reason):
    result = evaluate(valid_evidence(), **override)
    assert result["decision"] == "STOP"
    assert result["reason"] == reason
    assert result["dispatch_authorized"] is False



def test_malformed_unhashable_task_status_fails_closed():
    evidence = valid_evidence()
    evidence["task_status"] = ["PASS"]
    evidence["signature"] = sign_evidence(evidence, KEY)
    result = evaluate(evidence)
    assert result["decision"] == "STOP"
    assert result["reason"] == "task_status_not_eligible"

def test_signature_tampering_is_rejected():
    evidence = valid_evidence()
    evidence["task_status"] = "FAIL"
    assert verify_signature(evidence, KEY) is False
    assert evaluate(evidence)["reason"] == "signature_invalid"


def test_expired_evidence_is_rejected():
    evidence = valid_evidence()
    evidence["expires_at"] = NOW - 1
    evidence["signature"] = sign_evidence(evidence, KEY)
    assert evaluate(evidence)["reason"] == "evidence_expired_or_future"


def test_evidence_with_excessive_ttl_is_rejected():
    evidence = valid_evidence()
    evidence["expires_at"] = evidence["issued_at"] + 901
    evidence["signature"] = sign_evidence(evidence, KEY)
    assert evaluate(evidence)["reason"] == "evidence_ttl_exceeds_limit"


def test_cycle_limit_stops_at_last_cycle():
    evidence = valid_evidence()
    evidence["cycle_index"] = 3
    evidence["signature"] = sign_evidence(evidence, KEY)
    assert evaluate(evidence)["reason"] == "cycle_limit_reached_or_invalid"


def test_invalid_key_is_rejected():
    with pytest.raises(ValueError):
        sign_evidence(valid_evidence(), b"short")


def test_signature_is_bound_to_all_fields():
    evidence = valid_evidence()
    altered = copy.deepcopy(evidence)
    altered["source_run_id"] += 1
    assert not verify_signature(altered, KEY)
