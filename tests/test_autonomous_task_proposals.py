from __future__ import annotations
import json
import sys
from pathlib import Path
import pytest
from scripts.autonomous_task_proposals import build_proposals, main, SPEC_MARKER


def write(path: Path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def state(completed=None, tasks=None, goal_autopilot=None):
    result = {"completed": completed or [], "recovery_ai": {"schema_version": 1, "tasks": tasks or {}, "checkpoint": None}}
    if goal_autopilot is not None:
        result["goal_autopilot"] = goal_autopilot
    return result


def issue(task_id="fresh-task", labels=("autonomous-task-candidate",), path="tests/test_example.py",
          instruction="Add a focused regression test."):
    spec = {"id": task_id, "instruction": instruction, "allowed_paths": [path]}
    return {"number": 17, "state": "open", "labels": [{"name": x} for x in labels],
            "body": f"{SPEC_MARKER}\n{json.dumps(spec)}\n{SPEC_MARKER}"}


def registered(task_id, instruction="Add a focused regression test.", path="tests/test_example.py"):
    return {"id": task_id, "instruction": instruction, "allowed_paths": [path]}


def run(tmp_path, issues, durable, registered_tasks=(), queue_data=None):
    ip = write(tmp_path / "issues.json", issues)
    qp = write(tmp_path / "queue.json", queue_data or {"version": 1, "max_tasks_per_run": 4, "tasks": []})
    sp = write(tmp_path / "state.json", durable)
    cp = write(tmp_path / "catalog.json", {"version": 1, "tasks": list(registered_tasks)})
    result = build_proposals(ip, qp, sp, tmp_path / "proposals.json", cp)
    return result, qp


def test_generates_review_only_proposal(tmp_path):
    result, _ = run(tmp_path, [issue()], state())
    assert result["status"] == "REVIEW_REQUIRED"
    assert result["proposal_count"] == 1
    assert result["proposals"][0]["status"] == "REVIEW_REQUIRED"
    assert result["proposals"][0]["source_issue"] == 17


def test_skips_completed_held_and_unlabeled_issues(tmp_path):
    result, _ = run(tmp_path, [issue("done"), issue("held"), issue("untrusted", labels=())],
                    state(completed=["done"], tasks={"held": {"held": True}}))
    assert result["proposal_count"] == 0
    assert result["reason"] == "all_candidates_excluded"
    assert result["diagnostics"] == {
        "labeled_open_issue_count": 2,
        "invalid_spec_count": 0,
        "excluded_task_count": 2,
        "invalid_issue_number_count": 0,
    }


@pytest.mark.parametrize("path", ["../secret.env", "app.py", "tests/test_*.py"])
def test_rejects_non_allowlisted_paths(tmp_path, path):
    result, _ = run(tmp_path, [issue(path=path)], state())
    assert result["proposal_count"] == 0


def test_fails_closed_on_missing_recovery_state(tmp_path):
    with pytest.raises(ValueError, match="Recovery AI state"):
        run(tmp_path, [issue()], {"completed": []})


def test_fails_closed_when_true_recovery_flag_masks_malformed_sibling(tmp_path):
    with pytest.raises(ValueError, match="Recovery AI task flags"):
        run(tmp_path, [issue("new-task", labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))],
            state(tasks={"held-task": {"held": True, "resume_requires_review": "invalid"}}))


def test_explicitly_approved_registered_test_only_issue_enters_bounded_runtime_queue(tmp_path):
    result, qp = run(tmp_path, [issue("approved-task", labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))],
                     state(), registered_tasks=[registered("approved-task")])
    queue_after = json.loads(qp.read_text(encoding="utf-8"))
    assert result["status"] == "QUEUED_APPROVED"
    assert result["approved_task_ids"] == ["approved-task"]
    assert result["proposal_count"] == 0
    assert [task["id"] for task in queue_after["tasks"]] == ["approved-task"]
    assert queue_after["tasks"][0]["allowed_paths"] == ["tests/test_example.py"]


def test_candidate_only_issue_never_enters_executable_queue(tmp_path):
    result, qp = run(tmp_path, [issue("candidate-task")], state(),
                     registered_tasks=[registered("candidate-task")])
    assert result["status"] == "REVIEW_REQUIRED"
    assert result["proposal_count"] == 1
    assert json.loads(qp.read_text(encoding="utf-8"))["tasks"] == []


def test_legacy_catalog_approval_label_never_authorizes_queue_admission(tmp_path):
    labels = ("autonomous-task-candidate", "autonomous-task-approved")
    result, qp = run(
        tmp_path, [issue("legacy-approved", labels=labels)], state(),
        registered_tasks=[registered("legacy-approved")],
    )
    assert result["approved_count"] == 0
    assert result["proposal_count"] == 1
    assert result["status"] == "REVIEW_REQUIRED"
    assert json.loads(qp.read_text(encoding="utf-8"))["tasks"] == []


def test_catalog_approval_label_never_authorizes_queue_admission(tmp_path):
    labels = ("autonomous-task-candidate", "autonomous-task-catalog-approved")
    result, qp = run(
        tmp_path, [issue("catalog-approved", labels=labels)], state(),
        registered_tasks=[registered("catalog-approved")],
    )
    assert result["approved_count"] == 0
    assert result["proposal_count"] == 1
    assert json.loads(qp.read_text(encoding="utf-8"))["tasks"] == []



def test_operator_guide_and_registration_pr_use_exact_execution_approval_label():
    guide = Path("docs/rea/AUTONOMOUS_TASK_REGISTRATION.md").read_text(encoding="utf-8")
    workflow = Path(".github/workflows/register-autonomous-task.yml").read_text(encoding="utf-8")

    assert "`autonomous-task-execution-approved`" in guide
    assert "apply `autonomous-task-approved`" not in guide
    assert "`autonomous-task-execution-approved`" in workflow
    assert "apply the approval label" not in workflow


def test_execution_approval_requires_candidate_label(tmp_path):
    labels = ("autonomous-task-execution-approved",)
    result, qp = run(
        tmp_path, [issue("execution-only", labels=labels)], state(),
        registered_tasks=[registered("execution-only")],
    )
    assert result["approved_count"] == 0
    assert result["proposal_count"] == 0
    assert json.loads(qp.read_text(encoding="utf-8"))["tasks"] == []


def test_approved_but_unregistered_issue_is_rejected_before_dispatch(tmp_path):
    result, qp = run(tmp_path, [issue("not-registered", labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))], state())
    assert result["status"] == "APPROVED_TASKS_REJECTED_UNREGISTERED"
    assert result["rejected_approved_count"] == 1
    assert result["rejected_approved_tasks"] == [{
        "id": "not-registered", "source_issue": 17,
        "reason": "not_in_registered_catalog_or_spec_mismatch",
    }]
    assert json.loads(qp.read_text(encoding="utf-8"))["tasks"] == []


def test_approved_issue_spec_must_exactly_match_registered_definition(tmp_path):
    result, qp = run(tmp_path, [issue("registered-task", labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))], state(),
                     registered_tasks=[registered("registered-task", instruction="Different instruction.")])
    assert result["approved_count"] == 0
    assert result["rejected_approved_count"] == 1
    assert json.loads(qp.read_text(encoding="utf-8"))["tasks"] == []


def test_duplicate_approved_issues_with_same_registered_task_id_are_queued_once(tmp_path):
    task_id = "approved-duplicate"
    first = issue(task_id, labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))
    second = issue(task_id, labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))
    second["number"] = 18
    result, qp = run(tmp_path, [first, second], state(), registered_tasks=[registered(task_id)])
    queued = json.loads(qp.read_text(encoding="utf-8"))["tasks"]
    assert result["status"] == "QUEUED_APPROVED"
    assert result["approved_count"] == 1
    assert result["approved_task_ids"] == [task_id]
    assert result["diagnostics"]["excluded_task_count"] == 1
    assert [task["id"] for task in queued] == [task_id]
    assert queued[0]["source_issue"] == 17


def test_invalid_approved_duplicate_does_not_shadow_registered_spec(tmp_path):
    task_id = "approved-shadowing"
    mismatched = issue(
        task_id,
        labels=("autonomous-task-candidate", "autonomous-task-execution-approved"),
        instruction="Unregistered instruction that must not shadow the catalog entry.",
    )
    mismatched["number"] = 16
    valid = issue(task_id, labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))
    valid["number"] = 17
    result, qp = run(
        tmp_path,
        [mismatched, valid],
        state(),
        registered_tasks=[registered(task_id)],
    )
    queued = json.loads(qp.read_text(encoding="utf-8"))["tasks"]
    assert result["approved_count"] == 1
    assert result["approved_task_ids"] == [task_id]
    assert result["rejected_approved_count"] == 1
    assert [task["source_issue"] for task in queued] == [17]


def test_review_only_candidate_does_not_shadow_later_approved_task(tmp_path):
    task_id = "candidate-shadowing"
    candidate = issue(task_id)
    candidate["number"] = 16
    approved = issue(task_id, labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))
    approved["number"] = 17
    result, qp = run(
        tmp_path,
        [candidate, approved],
        state(),
        registered_tasks=[registered(task_id)],
    )
    queued = json.loads(qp.read_text(encoding="utf-8"))["tasks"]
    assert result["approved_count"] == 1
    assert result["approved_task_ids"] == [task_id]
    assert result["proposal_count"] == 1
    assert [task["source_issue"] for task in queued] == [17]


def test_review_proposal_cap_does_not_hide_later_approved_task(tmp_path):
    review_candidates = []
    for index in range(4):
        candidate = issue(f"review-cap-{index}")
        candidate["number"] = 10 + index
        review_candidates.append(candidate)
    approved_id = "approved-after-review-cap"
    approved = issue(
        approved_id,
        labels=("autonomous-task-candidate", "autonomous-task-execution-approved"),
    )
    approved["number"] = 20

    result, qp = run(
        tmp_path,
        [*review_candidates, approved],
        state(),
        registered_tasks=[registered(approved_id)],
    )

    queued = json.loads(qp.read_text(encoding="utf-8"))["tasks"]
    assert result["proposal_count"] == 4
    assert result["approved_count"] == 1
    assert result["approved_task_ids"] == [approved_id]
    assert [task["source_issue"] for task in queued] == [20]


def test_approved_tasks_respect_remaining_queue_capacity(tmp_path):
    existing = {"id": "already-queued", "instruction": "Existing task", "allowed_paths": ["tests/test_existing.py"]}
    issues = [issue("approved-one", labels=("autonomous-task-candidate", "autonomous-task-execution-approved")),
              issue("approved-two", labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))]
    result, qp = run(tmp_path, issues, state(), registered_tasks=[
        registered("approved-one"), registered("approved-two")
    ], queue_data={"version": 1, "max_tasks_per_run": 1, "tasks": [existing]})
    assert result["approved_count"] == 0
    assert [task["id"] for task in json.loads(qp.read_text(encoding="utf-8"))["tasks"]] == ["already-queued"]


def test_approved_task_is_not_requeued_when_completed_or_held(tmp_path):
    issues = [issue("already-done", labels=("autonomous-task-candidate", "autonomous-task-execution-approved")),
              issue("held-task", labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))]
    result, qp = run(tmp_path, issues, state(completed=["already-done"], tasks={"held-task": {"held": True}}),
                     registered_tasks=[registered("already-done"), registered("held-task")])
    assert result["approved_count"] == 0
    assert json.loads(qp.read_text(encoding="utf-8"))["tasks"] == []


@pytest.mark.parametrize("limit", [True, False])
def test_build_proposals_rejects_boolean_runtime_task_limit(tmp_path, limit):
    issues_path = write(tmp_path / "issues.json", [issue()])
    queue_path = write(tmp_path / "queue.json", {"version": 1, "max_tasks_per_run": limit, "tasks": []})
    state_path = write(tmp_path / "state.json", state())
    catalog_path = write(tmp_path / "catalog.json", {"version": 1, "tasks": []})
    with pytest.raises(ValueError, match="invalid runtime task limit"):
        build_proposals(issues_path, queue_path, state_path, tmp_path / "proposals.json", catalog_path)



def test_reports_why_labeled_candidates_were_rejected(tmp_path):
    invalid = issue("invalid-task")
    invalid["body"] = "missing autonomous task spec markers"
    result, qp = run(tmp_path, [invalid], state())
    assert result["status"] == "NO_TRUSTED_CANDIDATES"
    assert result["reason"] == "no_valid_test_only_spec"
    assert result["diagnostics"] == {
        "labeled_open_issue_count": 1,
        "invalid_spec_count": 1,
        "excluded_task_count": 0,
        "invalid_issue_number_count": 0,
    }
    assert json.loads(qp.read_text(encoding="utf-8"))["tasks"] == []


def test_distinguishes_candidates_excluded_by_durable_state(tmp_path):
    result, qp = run(
        tmp_path,
        [issue("already-done", labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))],
        state(completed=["already-done"]),
        registered_tasks=[registered("already-done")],
    )
    assert result["status"] == "NO_TRUSTED_CANDIDATES"
    assert result["reason"] == "all_candidates_excluded"
    assert result["diagnostics"]["excluded_task_count"] == 1
    assert result["diagnostics"]["invalid_spec_count"] == 0
    assert json.loads(qp.read_text(encoding="utf-8"))["tasks"] == []



def test_cli_emits_candidate_exclusion_diagnostics(tmp_path, monkeypatch, capsys):
    # Additional regression: labels may contain non-dict elements; they should be ignored.
    issue_dict = issue("mixed-labels")
    # Replace labels with a mix of a non-dict element and a string (which is not a dict)
    issue_dict["labels"] = [5, "autonomous-task-approved"]
    # Run with this issue and a registered task; since no approved dict is present, it should not be queued.
    result, qp = run(tmp_path, [issue_dict], state(), registered_tasks=[registered("mixed-labels")])
    assert json.loads(qp.read_text(encoding="utf-8")).get("tasks", []) == []
    # The status should reflect that no approved tasks were queued.
    assert result["status"] in ("REVIEW_REQUIRED", "NO_TRUSTED_CANDIDATES")

    issues_path = write(tmp_path / "issues.json", [
        issue("done"),
        issue("bad-spec", path="../secret.py"),
    ])
    queue_path = write(tmp_path / "queue.json", {"version": 1, "max_tasks_per_run": 4, "tasks": []})
    state_path = write(tmp_path / "state.json", state(completed=["done"]))
    output_path = tmp_path / "proposals.json"
    catalog_path = write(tmp_path / "catalog.json", {"version": 1, "tasks": []})
    monkeypatch.setattr(sys, "argv", [
        "autonomous_task_proposals",
        "--issues", str(issues_path),
        "--queue", str(queue_path),
        "--state", str(state_path),
        "--output", str(output_path),
        "--catalog", str(catalog_path),
    ])

    assert main() == 0
    logged = json.loads(capsys.readouterr().out)
    assert logged["status"] == "NO_TRUSTED_CANDIDATES"
    assert logged["diagnostics"] == {
        "labeled_open_issue_count": 2,
        "invalid_spec_count": 1,
        "excluded_task_count": 1,
        "invalid_issue_number_count": 0,
    }
    assert logged["reason"] == "no_valid_test_only_spec"


@pytest.mark.parametrize("issue_number", [True, False])
def test_proposal_rejects_boolean_issue_number(tmp_path, issue_number):
    candidate = issue("boolean-issue-number")
    candidate["number"] = issue_number
    result, queue_path = run(tmp_path, [candidate], state())

    assert result["status"] == "NO_TRUSTED_CANDIDATES"
    assert result["diagnostics"]["invalid_issue_number_count"] == 1
    assert json.loads(queue_path.read_text(encoding="utf-8"))["tasks"] == []


def test_proposals_reject_conflicting_registered_definitions_for_same_task_id(tmp_path):
    with pytest.raises(ValueError, match="conflicting registered task definitions"):
        run(
            tmp_path,
            [issue("conflicting-task")],
            state(),
            registered_tasks=[
                registered("conflicting-task"),
                registered("conflicting-task", instruction="A different registered instruction."),
            ],
        )


@pytest.mark.parametrize("status", ["PENDING", "IN_PROGRESS", "HELD", "FAILED", "COMPLETED"])
def test_task_already_in_goal_autopilot_is_not_reproposed_or_requeued(tmp_path, status):
    task_id = "goal-state-task"
    goal = {
        "goal_id": "distributed-loop-main-goal-v1",
        "tasks": [{"task_id": task_id, "status": status}],
    }
    approved = issue(task_id, labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))
    result, qp = run(
        tmp_path, [approved], state(goal_autopilot=goal),
        registered_tasks=[registered(task_id)],
    )

    assert result["approved_count"] == 0
    assert result["proposal_count"] == 0
    assert result["diagnostics"]["excluded_task_count"] == 1
    assert json.loads(qp.read_text(encoding="utf-8"))["tasks"] == []


def test_paused_goal_autopilot_task_is_not_reproposed_or_requeued(tmp_path):
    task_id = "paused-goal-state-task"
    goal = {
        "goal_id": "distributed-loop-main-goal-v1",
        "tasks": [{"task_id": task_id, "status": "PAUSED"}],
    }
    approved = issue(task_id, labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))
    result, queue_path = run(
        tmp_path, [approved], state(goal_autopilot=goal),
        registered_tasks=[registered(task_id)],
    )

    assert result["approved_count"] == 0
    assert result["proposal_count"] == 0
    assert result["diagnostics"]["excluded_task_count"] == 1
    assert result["reason"] == "all_candidates_excluded"
    assert json.loads(queue_path.read_text(encoding="utf-8"))["tasks"] == []


@pytest.mark.parametrize("goal", [
    [],
    {"goal_id": "wrong-goal", "tasks": []},
    {"goal_id": "distributed-loop-main-goal-v1", "tasks": {}},
    {"goal_id": "distributed-loop-main-goal-v1", "tasks": [{"task_id": "x"}]},
    {"goal_id": "distributed-loop-main-goal-v1", "tasks": [{"task_id": "x", "status": "HELD"}, {"task_id": "x", "status": "PENDING"}]},
])
def test_fails_closed_on_invalid_goal_autopilot_state(tmp_path, goal):
    approved = issue("new-approved-task", labels=("autonomous-task-candidate", "autonomous-task-execution-approved"))
    with pytest.raises(ValueError, match="GoalAutopilot"):
        run(
            tmp_path, [approved], state(goal_autopilot=goal),
            registered_tasks=[registered("new-approved-task")],
        )


@pytest.mark.parametrize(
    "review_only_marker",
    ["Queue admission: not authorized", "実行承認ではありません"],
)
def test_explicitly_review_only_issue_cannot_enter_queue_despite_execution_label(
    tmp_path, review_only_marker
):
    candidate = issue(
        "review-only-with-approval-label",
        labels=("autonomous-task-candidate", "autonomous-task-execution-approved"),
    )
    candidate["body"] = (
        "このIssueは候補の記録です。"
        + review_only_marker
        + "\\n"
        + candidate["body"]
    )

    result, queue_path = run(
        tmp_path,
        [candidate],
        state(),
        registered_tasks=[registered("review-only-with-approval-label")],
    )

    assert result["approved_count"] == 0
    assert result["proposal_count"] == 0
    assert result["diagnostics"]["excluded_task_count"] == 1
    assert result["reason"] == "all_candidates_excluded"
    assert json.loads(queue_path.read_text(encoding="utf-8"))["tasks"] == []


def test_reports_approval_label_body_conflicts_without_queueing(tmp_path):
    candidate = issue(
        "conflicting-approval",
        labels=("autonomous-task-candidate", "autonomous-task-execution-approved"),
    )
    candidate["body"] = "Queue admission: not authorized\\n" + candidate["body"]
    result, queue_path = run(
        tmp_path,
        [candidate],
        state(),
        registered_tasks=[registered("conflicting-approval")],
    )

    assert result["approval_state_conflict_count"] == 1
    assert result["approved_count"] == 0
    assert result["proposal_count"] == 0
    assert result["diagnostics"]["excluded_task_count"] == 1
    assert json.loads(queue_path.read_text(encoding="utf-8"))["tasks"] == []

def test_shared_task_contract_rejects_invalid_identity_instruction_and_paths():
    from scripts.autonomous_task_candidate_contract import validate_task_fields

    valid = {"id": "valid-task-01", "instruction": " Run a test ", "allowed_paths": ["tests/test_example.py"]}
    assert validate_task_fields(valid, instruction_limit=20, max_paths=1) == {
        "id": "valid-task-01", "instruction": "Run a test", "allowed_paths": ["tests/test_example.py"]
    }
    for invalid in (
        {**valid, "id": "../unsafe"},
        {**valid, "instruction": " "},
        {**valid, "allowed_paths": ["../unsafe.py"]},
        {**valid, "allowed_paths": []},
    ):
        with pytest.raises(ValueError):
            validate_task_fields(invalid, instruction_limit=20, max_paths=1)



def test_generates_multiple_distinct_deterministic_review_only_proposals_within_cap(tmp_path):
    candidates = [
        {**issue("candidate-one", path="tests/test_one.py", instruction="Add regression test one."), "number": 17},
        {**issue("candidate-two", path="tests/test_two.py", instruction="Add regression test two."), "number": 18},
        {**issue("candidate-three", path="tests/test_three.py", instruction="Add regression test three."), "number": 19},
    ]
    result, queue_path = run(tmp_path, candidates, state())

    assert result["status"] == "REVIEW_REQUIRED"
    assert result["proposal_count"] == 3
    assert [item["id"] for item in result["proposals"]] == [
        "candidate-one", "candidate-two", "candidate-three"
    ]
    assert all(item["status"] == "REVIEW_REQUIRED" for item in result["proposals"])
    assert [item["source_issue"] for item in result["proposals"]] == [17, 18, 19]
    assert json.loads(queue_path.read_text(encoding="utf-8"))["tasks"] == []
