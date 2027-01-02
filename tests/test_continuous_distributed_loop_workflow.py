"""Workflow wiring tests for the independent Chain Job AI continuation owner."""
import json
import os
from pathlib import Path
import subprocess
import textwrap
from types import SimpleNamespace


WORKFLOW = (
    Path(__file__).resolve().parents[1]
    / ".github"
    / "workflows"
    / "continuous-distributed-loop.yml"
)


def _active_script():
    source = WORKFLOW.read_text(encoding="utf-8")
    marker = "      - name: Avoid duplicate dispatch while another loop is queued or running"
    start = source.index(marker)
    run = source.index("        run: |\n", start) + len("        run: |\n")
    end = source.index("\n      - name: Dispatch the next bounded loop", run)
    return textwrap.dedent(source[run:end])


def _run_active_check(tmp_path, depth, *, active_count=0):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    gh = fake_bin / "gh"
    gh.write_text(f"#!/bin/sh\nprintf '%s\\n' '{active_count}'\n", encoding="utf-8")
    gh.chmod(0o755)
    output = tmp_path / "github-output"
    env = os.environ.copy()
    env["GATE_DEPTH"] = str(depth)
    env["REPOSITORY"] = "nonkun12/line-bot"
    env["GITHUB_OUTPUT"] = str(output)
    env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
    result = subprocess.run(
        ["bash", "-c", _active_script()],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    return result, output.read_text(encoding="utf-8") if output.exists() else ""


def _row(task_id="task-one", *, status="PASS", exit_code=0):
    return {
        "task_id": task_id,
        "status": status,
        "exit_code": exit_code,
        "control_tower": {
            "recorded": True,
            "orchestration": {"allow_continue": True},
        },
    }


def _run_gate(tmp_path, rows, completed):
    from scripts.chain_job_ai import decide

    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "minimal-autonomous-loop.jsonl").write_text(
        "".join(__import__("json").dumps(row) + chr(10) for row in rows),
        encoding="utf-8",
    )
    (evidence / "autonomous-loop-state.json").write_text(
        __import__("json").dumps({"completed": completed}), encoding="utf-8"
    )
    report = decide(evidence, "continuation_depth=0", "success")
    output = "continue=" + ("true" if report["continue"] else "false")
    reason = (
        "task_status_not_successful"
        if report["reason"] == "task_status_not_verified_pass"
        else report["reason"]
    )
    return SimpleNamespace(returncode=0, stdout=f"CONTINUATION_STOP={reason}"), output


def test_continuation_gate_stops_if_any_task_fails(tmp_path):
    from scripts.chain_job_ai import decide

    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "minimal-autonomous-loop.jsonl").write_text(
        __import__("json").dumps(_row(status="FAIL", exit_code=1)),
        encoding="utf-8",
    )
    (evidence / "autonomous-loop-state.json").write_text(
        __import__("json").dumps({"completed": ["task-one"]}), encoding="utf-8"
    )
    result = decide(evidence, "continuation_depth=0", "success")
    assert result["reason"] == "task_status_not_verified_pass"


def test_continuation_gate_stops_when_task_is_not_run(tmp_path):
    from scripts.chain_job_ai import decide

    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "minimal-autonomous-loop.jsonl").write_text(
        __import__("json").dumps(_row("queue-empty-task", status="NOT_RUN", exit_code=78)),
        encoding="utf-8",
    )
    (evidence / "autonomous-loop-state.json").write_text(
        __import__("json").dumps({"completed": []}), encoding="utf-8"
    )
    result = decide(evidence, "continuation_depth=0", "success")
    assert result["continue"] is False
    assert result["reason"] == "task_status_not_verified_pass"


def test_chain_job_ai_is_the_workflow_continuation_decision_owner():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "uses: actions/checkout@v4" in source
    assert "python scripts/chain_job_ai.py" in source
    assert "--max-cycles 3" in source
    assert '--github-output "$GITHUB_OUTPUT"' in source
    assert "EVIDENCE_DOWNLOAD_OUTCOME:" in source
    assert "KILL_SWITCH:" in source
    assert "Require successful task status plus durable completion evidence" not in source
    assert "scripts.should_continue_distributed_loop" not in source
    assert "evaluate_global_hold_issue" in source


def test_frozen_v2_scheduler_cannot_start_repeated_loops():
    root = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    continuous = WORKFLOW.read_text(encoding="utf-8")
    scheduler = (root / "distributed-loop-30m-scheduler-v2.yml").read_text(encoding="utf-8")
    postrun = (root / "distributed-loop-postrun.yml").read_text(encoding="utf-8")
    distributed = (root / "distributed-autonomous-loop.yml").read_text(encoding="utf-8")

    assert "python scripts/chain_job_ai.py" in continuous
    assert continuous.count("gh workflow run distributed-autonomous-loop.yml") == 1
    assert "CHAINED_LOOP_ENABLED" in continuous
    assert "1|2)" in continuous
    assert "STOPPED_GLOBAL_HOLD" in continuous
    assert "workflow_call:" in scheduler
    assert "schedule:" not in scheduler.split("permissions:", 1)[0]
    assert "workflow_dispatch:" not in scheduler.split("permissions:", 1)[0]
    assert "if: github.run_id == '0'" in scheduler
    assert "gh workflow run distributed-autonomous-loop.yml" not in postrun
    assert "actions/workflows/distributed-autonomous-loop.yml/dispatches" not in distributed
    assert "Dispatch next bounded job when verified work remains" not in distributed


def test_distributed_loop_v2_entrypoint_is_frozen():
    root = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    loop = (root / "distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    scheduler = (root / "distributed-loop-30m-scheduler-v2.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in loop
    assert "issue_comment:" in loop
    assert "schedule:" not in loop.split("permissions:", 1)[0]
    event_block = scheduler.split("on:", 1)[1].split("permissions:", 1)[0]
    assert "workflow_call:" in event_block
    assert "schedule:" not in event_block
    assert "workflow_dispatch:" not in event_block
    assert "if: github.run_id == '0'" in scheduler
    assert "timezone: 'Asia/Tokyo'" not in scheduler
    assert "default: '1'" in loop
    assert "          - '4'" in loop


def test_postrun_verification_does_not_send_a_second_line_report():
    path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "distributed-loop-postrun.yml"
    source = path.read_text(encoding="utf-8")
    assert "Always report the completed Loop to LINE" not in source
    assert "LINE duplicate notification disabled (source loop is authoritative)" in source


def test_line_notification_failure_does_not_block_verified_continuation():
    source = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    notification = source.split("      - name: Notify LINE of distributed loop final report", 1)[1].split("      - name:", 1)[0]
    assert "continue-on-error: true" in notification



def test_scheduled_loop_keeps_task_discovery_out_of_the_execution_lane():
    source = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "distributed-autonomous-loop.yml").read_text(encoding="utf-8")

    discovery_input = source.split("      enable_task_discovery:", 1)[1].split("      request_id:", 1)[0]
    assert "default: false" in discovery_input
    assert "type: boolean" in discovery_input
    assert "TASK_DISCOVERY_ENABLED:" in source
    assert "github.event.inputs.enable_task_discovery == 'true'" in source
    assert "github.event_name == 'schedule'" in source.split("      WORK_FINDER_ENABLED:", 1)[1].split("\n", 1)[0]
    assert "github.event_name == 'workflow_dispatch' && github.event.inputs.enable_task_discovery == 'true'" in source
    assert "github.event_name == 'issue_comment' &&" in source
    assert "github.event.issue.pull_request &&" in source
    assert "!github.event.issue.pull_request &&" in source
    for command in (
        "/distributed-loop",
        "/distributed-loop max_tasks=1",
        "/distributed-loop max_tasks=2",
        "/distributed-loop max_tasks=3",
        "/distributed-loop max_tasks=4",
    ):
        assert f"github.event.comment.body == '{command}'" in source
    assert "github.event.comment.author_association == 'OWNER'" in source
    assert "github.event.comment.author_association == 'MEMBER'" in source
    assert "github.event.comment.author_association == 'COLLABORATOR'" in source
    assert "AUTONOMOUS_LOOP_EXECUTION_ENABLED: ${{ vars.AUTONOMOUS_LOOP_EXECUTION_ENABLED || 'false' }}" in source
    assert "AUTO_APPLY_PATCH: 'false'" in source
    assert "AUTO_DEPLOY: 'false'" in source

    # Scheduled cycles may gather deduplication context and run the read-only
    # analyzer, but must not publish proposals or create issues.
    scheduled_analysis_steps = (
        "Load all existing issues for candidate deduplication",
        "Analyze catalog exhaustion without changing execution state (Work Finder AI)",
    )
    for name in scheduled_analysis_steps:
        block = source.split(f"      - name: {name}", 1)[1].split("      - name:", 1)[0]
        assert "env.WORK_FINDER_ENABLED == 'true'" in block

    issue_mutation_steps = (
        "Publish read-only task review backlog digest",
        "Generate review-only task proposals when catalog is exhausted",
        "Create bounded review-only task issues from analyzer findings",
    )
    for name in issue_mutation_steps:
        block = source.split(f"      - name: {name}", 1)[1].split("      - name:", 1)[0]
        assert "env.TASK_DISCOVERY_ENABLED == 'true'" in block

    assert "WORK_FINDER_ENABLED:" in source
    sandbox = source.split("      - name: Provision and verify network-isolated test sandbox", 1)[1].split("      - name:", 1)[0]
    assert "if: success() && env.TRIGGER_MODE == 'normal'" in sandbox
    assert "steps.runtime_queue.outputs.has_tasks == 'true'" not in sandbox
    assert "env.TASK_DISCOVERY_ENABLED == 'true'" not in sandbox
    assert "env.WORK_FINDER_ENABLED == 'true'" not in sandbox

    assert "      - name: Run one bounded autonomous task" in source
    scheduler = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "distributed-loop-v3-30m-scheduler.yml").read_text(encoding="utf-8")
    assert "-f execution_approval=DENY" not in scheduler
    assert "-f max_tasks=1" in scheduler
    assert "-f enable_three_worker_trial=false" in scheduler
    assert "orca_multi_lease_task_ids_json" not in scheduler
    assert "steps.worker_mode.outputs.ready == 'true'" in scheduler
    assert "enable_three_worker_trial=true" not in scheduler


def test_continuation_download_is_bound_to_exact_source_run_attempt():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "SOURCE_RUN_ATTEMPT: ${{ github.event.workflow_run.run_attempt }}" in source
    assert 'minimal-autonomous-loop-$SOURCE_RUN_ID-$SOURCE_RUN_ATTEMPT' in source


def test_distributed_loop_task_limit_expression_defaults_to_one():
    source = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    step = source.split("      - name: Validate requested task limit", 1)[1].split("        run: |", 1)[0]
    assert "REQUESTED_TASK_LIMIT: ${{ env.MAX_TASKS || '1' }}" in step
    assert 'case "${REQUESTED_TASK_LIMIT}" in' in source
    assert "1|2|3|4)" in source


def test_agent_events_task_has_exact_owner_only_policy_admission():
    from core.distributed_loop_contract import parse_issue_comment, task_source, task_target

    source = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    policy = source.split("      - name: Policy-admit one verified test-only task (run-local only)", 1)[1].split("      - name: Create bounded review-only task issues", 1)[0]
    task_id = "agent-events-empty-payload-immutable-20261230-r1"
    r2 = "agent-events-empty-payload-immutable-20261230-r2"
    command = "/distributed-loop execute_task_id=agent-events-empty-payload-immutable-20261230-r1 confirm_execution=true reviewed=true"
    assert parse_issue_comment(command, "OWNER")["task_id"] == task_id
    assert parse_issue_comment(command, "MEMBER") is None
    assert task_target(task_id) == "tests/test_agent_events.py"
    assert task_target(r2) == "tests/test_agent_events.py"
    assert task_source(task_id) == ("core/agent_events.py", "AgentEvent.__post_init__")
    assert task_source(r2) == ("core/agent_events.py", "AgentEvent.__post_init__")
    assert "parse_issue_comment" in policy
    assert "task_target" in policy
    assert "task_source" in policy
    assert 'max_tasks != "1"' in policy
    assert 'held_tasks_resumed": False' in policy


def test_agent_events_empty_payload_r2_is_catalog_and_workflow_allowlisted():
    from core.distributed_loop_contract import load_contract, task_source, task_target

    root = Path(__file__).resolve().parents[1]
    task_id = "agent-events-empty-payload-immutable-20261230-r2"
    catalog = json.loads((root / ".github" / "autonomous-loop-task-catalog.json").read_text(encoding="utf-8"))
    matches = [task for task in catalog["tasks"] if task.get("id") == task_id]
    assert len(matches) == 1
    assert matches[0]["execution_approved"] is True
    assert matches[0]["allowed_paths"] == ["tests/test_agent_events.py"]

    contract = load_contract()
    assert contract["task_targets"][task_id] == "tests/test_agent_events.py"
    assert task_target(task_id) == matches[0]["allowed_paths"][0]
    assert task_source(task_id) == ("core/agent_events.py", "AgentEvent.__post_init__")

    workflow = (root / ".github" / "workflows" / "distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    admission = workflow.split("      - name: Policy-admit one verified test-only task (run-local only)", 1)[1]
    assert "task_target" in admission
    assert "task_source" in admission
    assert task_id not in admission


def test_runtime_rea_is_rechecked_with_exact_verifier_receipt_and_metadata_after_wait():
    root = Path(__file__).resolve().parents[1]
    source = (root / ".github" / "workflows" / "distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    wait_step = source.split("      - name: Wait for exact independent verification and reconcile evidence", 1)[1].split("\n      - name:", 1)[0]
    finalize_step = source.split("      - name: Re-evaluate runtime REA with exact independent receipt", 1)[1].split("\n      - name:", 1)[0]
    wait_helper = (root / "scripts" / "rea_verification_wait.py").read_text(encoding="utf-8")
    assert '"independent_receipt": receipt' in wait_helper
    assert '"independent_run_metadata": {' in wait_helper
    assert "rea_artifact_runtime_finalize" in finalize_step
    assert "steps.rea_finalization_guard.outcome == 'success'" in finalize_step
    finalize_helper = (root / "scripts" / "rea_artifact_runtime_finalize.py").read_text(encoding="utf-8")
    assert 'result.get("execution_authorized") is not False' in finalize_helper
    assert 'result.get("merge_deploy_authorized") is not False' in finalize_helper


def test_exact_owner_approved_task_does_not_depend_on_work_finder_report():
    root = Path(__file__).resolve().parents[1]
    source = (root / ".github" / "workflows" / "distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    policy = source.split("      - name: Policy-admit one verified test-only task (run-local only)", 1)[1].split("\n      - name:", 1)[0]
    exact = policy.index('elif [ -n "$EXACT_TASK_ID" ]; then')
    analyzer_required = policy.index('elif [ -s /tmp/catalog-exhaustion-report.json ]')
    analyzer_missing = policy.index('reason=analyzer_report_missing')
    assert analyzer_required < exact < analyzer_missing
    assert 'POLICY_BLOCKED' in policy[exact:analyzer_missing]
    assert 'POLICY_SKIPPED' in policy[analyzer_missing:]
    assert 'EXACT_TASK_ID' in policy[analyzer_missing - 1000:analyzer_missing + 1000]


def test_policy_admission_filters_owner_approvals_to_current_candidates_and_cli_bound():
    source = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    policy = source.split("      - name: Policy-admit one verified test-only task (run-local only)", 1)[1].split("      - name: Create bounded review-only task issues", 1)[0]
    assert "approved_candidate_count=0" in policy
    assert '[ "$approved_candidate_count" -lt 5 ]' in policy
    assert 'any(.candidates[]?; .id == $candidate)' in policy
    assert "seen_approved_candidate_ids" in policy
    assert 'admission_args+=(--approved-candidate-id "$candidate_id")' in policy


def test_owner_execution_approval_is_run_local_before_refill_and_reused_by_policy():
    source = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    refill = source.split("      - name: Prepare bounded runtime task refill", 1)[1].split("      - name:", 1)[0]
    policy = source.split("      - name: Policy-admit one verified test-only task (run-local only)", 1)[1].split("      - name:", 1)[0]

    assert "apply_run_local_execution_approval" in refill
    assert "ISSUE_COMMENT_AUTHOR_ASSOCIATION" in refill
    assert "RUN_LOCAL_CATALOG=/tmp/autonomous-loop-run-catalog.json" in refill
    assert '--catalog "$RUN_LOCAL_CATALOG"' in refill
    assert 'cp /tmp/autonomous-loop-run-catalog.json "$POLICY_CATALOG"' in policy
    assert "persistent catalog" in refill.lower()
    assert "execution_approved" not in refill.split("apply_run_local_execution_approval", 1)[1]
