import pytest

from core.distributed_loop_contract import (
    OBSIDIAN_TASK_ID,
    RECOVERY_STATE_CLEAR,
    RECOVERY_STATE_HOLD,
    RECOVERY_STATE_RESUME_REVIEW_PENDING,
    get_policy_admitted_test_task,
    is_valid_task_id,
    parse_comment_command,
    recovery_task_state,
    require_task_id,
    validate_recovery_transition,
)


@pytest.mark.parametrize("task_id", [
    "task-refill-cli-test-20261102",
    "obsidian-search-notes-invalid-utf8-boundary-20261230-r2",
    "review-coverage-gap-14d64a3a45",
])
def test_canonical_task_id_accepts_catalog_shapes(task_id):
    assert is_valid_task_id(task_id)
    assert require_task_id(task_id) == task_id


@pytest.mark.parametrize("task_id", ["", "ab", "Upper-case-task", "bad/task", "has space", "x" * 101])
def test_canonical_task_id_rejects_invalid_shapes(task_id):
    assert not is_valid_task_id(task_id)
    with pytest.raises(ValueError, match="invalid task ID"):
        require_task_id(task_id)


def test_exact_select_execute_and_resume_commands_share_task_id_contract():
    task_id = OBSIDIAN_TASK_ID
    assert parse_comment_command(f"/distributed-loop task_id={task_id}") == {
        "command": "select_task", "task_id": task_id
    }
    assert parse_comment_command(
        f"/distributed-loop execute_task_id={task_id} confirm_execution=true reviewed=true"
    ) == {"command": "execute_task", "task_id": task_id}
    assert parse_comment_command(
        f"/distributed-loop resume_task_id={task_id} confirm_cause_fixed=true reviewed=true"
    ) == {"command": "resume_task", "task_id": task_id}


def test_resume_review_commands_share_exact_field_order_and_validate_run_ids():
    task_id = OBSIDIAN_TASK_ID
    request = parse_comment_command(
        f"/distributed-loop request_resume_review task_id={task_id} "
        "failure_run_id=52737904264 confirm_cause_fixed=true"
    )
    assert request == {
        "command": "request_resume_review",
        "task_id": task_id,
        "failure_run_id": "52737904264",
    }
    confirmation = parse_comment_command(
        f"/distributed-loop confirm_resume_review task_id={task_id} "
        "failure_run_id=52737904264 repair_sha=" + "a" * 40
        + " pytest_run_id=52741046893 rea_run_id=52741620711 confirm_cause_fixed=true"
    )
    assert confirmation == {
        "command": "confirm_resume_review",
        "task_id": task_id,
        "failure_run_id": "52737904264",
        "repair_sha": "a" * 40,
        "pytest_run_id": "52741046893",
        "rea_run_id": "52741620711",
    }
    assert parse_comment_command(
        f"/distributed-loop confirm_resume_review task_id={task_id} "
        "failure_run_id=0 repair_sha=" + "a" * 40
        + " pytest_run_id=2 rea_run_id=3 confirm_cause_fixed=true"
    ) is None
    assert parse_comment_command(
        f"/distributed-loop confirm_resume_review task_id={task_id} "
        "failure_run_id=2 repair_sha=" + "a" * 40
        + " pytest_run_id=2 rea_run_id=3 confirm_cause_fixed=true"
    ) is None


def test_unknown_or_malformed_commands_do_not_parse_as_authority():
    assert parse_comment_command("/distributed-loop execute_task_id=bad reviewed=true") is None
    assert parse_comment_command("/distributed-loop resume_task_id=Upper confirm_cause_fixed=true reviewed=true") is None
    assert parse_comment_command("/distributed-loop execute_task_id=task-valid confirm_execution=false reviewed=true") is None
    assert parse_comment_command("/distributed-loop request_resume_review task_id=task-valid failure_run_id=0 confirm_cause_fixed=true") is None
    assert parse_comment_command("/unrelated command") is None


def test_policy_admitted_test_task_spec_is_single_source_and_copy_safe():
    spec = get_policy_admitted_test_task(OBSIDIAN_TASK_ID)
    assert spec == {
        "policy_version": "test-only-append-v1",
        "allowed_paths": ["tests/test_obsidian.py"],
        "source_path": "core/obsidian.py",
        "source_function": "ObsidianVault.search_notes",
    }
    spec["allowed_paths"].append("other.py")
    assert get_policy_admitted_test_task(OBSIDIAN_TASK_ID)["allowed_paths"] == ["tests/test_obsidian.py"]
    assert get_policy_admitted_test_task("other-valid-task-id") is None


def test_recovery_state_transitions_are_canonical_and_fail_closed():
    clear = {"held": False, "resume_requires_review": False}
    held = {"held": True, "resume_requires_review": False}
    pending = {"held": False, "resume_requires_review": True}
    assert recovery_task_state(clear) == RECOVERY_STATE_CLEAR
    assert recovery_task_state(held) == RECOVERY_STATE_HOLD
    assert recovery_task_state(pending) == RECOVERY_STATE_RESUME_REVIEW_PENDING
    assert validate_recovery_transition(clear, held) == (RECOVERY_STATE_CLEAR, RECOVERY_STATE_HOLD)
    assert validate_recovery_transition(held, pending) == (RECOVERY_STATE_HOLD, RECOVERY_STATE_RESUME_REVIEW_PENDING)
    assert validate_recovery_transition(pending, clear) == (
        RECOVERY_STATE_RESUME_REVIEW_PENDING, RECOVERY_STATE_CLEAR
    )
    with pytest.raises(ValueError, match="invalid recovery state transition"):
        validate_recovery_transition(held, clear)
    with pytest.raises(ValueError, match="ambiguous"):
        recovery_task_state({"held": False, "resume_requires_review": "false"})
