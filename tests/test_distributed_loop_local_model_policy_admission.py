from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "distributed-autonomous-loop.yml"


def test_policy_admission_uses_verified_local_gemma4_without_paid_router_key():
    text = WORKFLOW.read_text(encoding="utf-8")
    inference = text.index('- name: Start and verify local Gemma 4 E2B inference')
    admission = text.index('- name: Policy-admit one verified test-only task')
    proof = text.index('LOCAL_MODEL_INFERENCE_VERIFIED=true', inference, admission)
    gate = text.index('LOCAL_MODEL_INFERENCE_VERIFIED:-false', admission)
    assert inference < proof < admission < gate
    assert 'LOCAL_MODEL_PROVIDER=litert-lm' in text[inference:admission]
    assert 'LOCAL_MODEL_PROVIDER:-' in text[admission:]
    assert 'reason=local_model_inference_unverified' in text[admission:]
    assert 'OPENROUTER_API_KEY' not in text[admission:text.index('- name: Run one bounded autonomous task', admission)]


def test_local_gemma4_policy_admission_remains_fail_closed():
    text = WORKFLOW.read_text(encoding="utf-8")
    admission = text.index('- name: Policy-admit one verified test-only task')
    runner = text.index('- name: Run one bounded autonomous task', admission)
    block = text[admission:runner]
    assert 'AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY:-false' in block
    assert 'sandbox_not_provisioned' in block
    assert 'emergency_stop_active_or_unverifiable' in block
    assert 'persistent_catalog_modified":false' in block
    assert 'durable_state_modified":false' in block
    assert 'held_tasks_resumed":false' in block


def test_distributed_loop_task_client_receives_verified_gemma4_timeout():
    text = WORKFLOW.read_text(encoding="utf-8")
    task = text.index('- name: Run one bounded autonomous task')
    next_step = text.find('\n      - name:', task + 1)
    block = text[task:] if next_step < 0 else text[task:next_step]
    assert 'RSI_LOCAL_MODEL_TIMEOUT: "240"' in block


def test_issue_comment_loop_trigger_enables_only_bounded_trusted_discovery():
    text = WORKFLOW.read_text(encoding="utf-8")
    discovery = next(line for line in text.splitlines() if line.strip().startswith("TASK_DISCOVERY_ENABLED:"))
    finder = next(line for line in text.splitlines() if line.strip().startswith("WORK_FINDER_ENABLED:"))
    for line in (discovery, finder):
        assert "github.event_name == 'issue_comment'" in line
        assert "github.event.issue.pull_request" in line
        assert "github.event.comment.author_association == 'OWNER'" in line
        assert "github.event.comment.author_association == 'MEMBER'" in line
        assert "github.event.comment.author_association == 'COLLABORATOR'" in line
        assert "github.event.comment.body == '/distributed-loop max_tasks=1'" in line
        assert "github.event.comment.body == '/distributed-loop max_tasks=4'" in line
        assert "github.event.comment.body == '/distributed-loop task_id='" not in line
    assert "inputs.enable_task_discovery" in discovery
    assert "inputs.enable_task_discovery" in finder


def test_task_api_chat_preflight_runs_before_local_model_proof():
    text = WORKFLOW.read_text(encoding="utf-8")
    inference = text.index("- name: Start and verify local Gemma 4 E2B inference")
    api_check = text.index("python -m scripts.local_model_smoke_test", inference)
    proof = text.index("LOCAL_MODEL_INFERENCE_VERIFIED=true", inference)
    admission = text.index("- name: Policy-admit one verified test-only task", inference)
    assert inference < api_check < proof < admission
    assert "RSI_LOCAL_MODEL_PROTOCOL: openai-compatible" in text[inference:proof]
    assert "RSI_LOCAL_MODEL_NAME: gemma4-e2b" in text[inference:proof]



def test_exact_catalog_task_admission_is_bound_and_discovery_still_requires_analyzer_report():
    text = WORKFLOW.read_text(encoding="utf-8")
    admission = text.index("- name: Policy-admit one verified test-only task")
    next_step = text.find("\\n      - name:", admission + 1)
    block = text[admission:] if next_step < 0 else text[admission:next_step]
    env_start = block.index("        env:\n")
    run_start = block.index("        run: |", env_start)
    admission_env = block[env_start:run_start]
    assert "ISSUE_COMMENT_AUTHOR_ASSOCIATION:" in admission_env
    assert "github.event.comment.author_association || ''" in admission_env
    from core.distributed_loop_contract import parse_issue_comment, task_target, task_source

    admission = "/distributed-loop task_id=obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    execution = "/distributed-loop execute_task_id=obsidian-search-notes-invalid-utf8-boundary-20261230-r2 confirm_execution=true reviewed=true"
    assert parse_issue_comment(admission, "OWNER")["kind"] == "catalog_admission"
    assert parse_issue_comment(admission, "MEMBER")["kind"] == "catalog_admission"
    assert parse_issue_comment(admission, "COLLABORATOR")["kind"] == "catalog_admission"
    assert parse_issue_comment(execution, "OWNER")["kind"] == "execution_approval"
    assert parse_issue_comment(execution, "MEMBER") is None
    assert task_target("obsidian-search-notes-invalid-utf8-boundary-20261230-r2") == "tests/test_obsidian.py"
    assert task_source("obsidian-search-notes-invalid-utf8-boundary-20261230-r2") == ("core/obsidian.py", "ObsidianVault.search_notes")
    assert "parse_issue_comment" in block
    assert "task_target" in block
    assert "task_source" in block
    assert 'registered.get("execution_approved") is not True' in block
    assert 'max_tasks != "1"' in block
    assert 'queue.get("max_tasks_per_run") != 1' in block
    assert 'queued != expected' in block
    assert 'AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY:-false' in block
    assert 'LOCAL_MODEL_INFERENCE_VERIFIED:-false' in block
    assert 'get_status(os.environ.get("AI_REPORT_GITHUB_REPO"' in block
    exact_admission = block.index('elif [ -n "$EXACT_TASK_ID" ]')
    analyzer_admission = block.index('elif [ -s /tmp/catalog-exhaustion-report.json ] && python -c')
    assert exact_admission < analyzer_admission
    assert '--report /tmp/catalog-exhaustion-report.json' in block
    assert '--report /tmp/catalog-exhaustion-report.json' in block
    assert 'reason=analyzer_report_missing' in block


def test_postrun_guard_accepts_only_tmp_path_direct_writes_and_class_method_target():
    import ast
    from scripts.autonomous_test_task_postrun_guard import (
        _reject_unsafe_test_body,
        verify_append_only_test_change,
    )

    before = "from core.obsidian import ObsidianVault\n"
    after = before + (
        "\ndef test_search_notes_invalid_utf8_boundary(tmp_path):\n"
        "    (tmp_path / 'a-invalid.md').write_bytes(bytes([255]))\n"
        "    (tmp_path / 'z-valid.md').write_text('needle', encoding='utf-8')\n"
        "    vault = ObsidianVault(tmp_path)\n"
        "    assert vault.search_notes('needle') == ['z-valid.md']\n"
    )
    assert verify_append_only_test_change(
        before,
        after,
        expected_module="core.obsidian",
        expected_function="ObsidianVault.search_notes",
    ) == "test_search_notes_invalid_utf8_boundary"

    unsafe = ast.parse(
        "def test_escape(tmp_path):\n"
        "    (tmp_path.parent / 'outside.md').write_text('blocked', encoding='utf-8')\n"
    ).body[0]
    try:
        _reject_unsafe_test_body(unsafe)
    except ValueError:
        pass
    else:
        raise AssertionError("tmp_path parent write must remain blocked")


def test_policy_task_comment_uses_goal_runtime_and_does_not_select_orca():
    text = WORKFLOW.read_text(encoding="utf-8")
    resolver = text.index("- name: Resolve exact single-task dispatch identity")
    runner = text.index("- name: Run one bounded autonomous task", resolver)
    block = text[resolver:runner]
    assert 'r"/orca-task task_id=([a-z0-9][a-z0-9._-]{2,99})"' in block
    assert 'r"/distributed-loop task_id=' not in block
    assert 'DISPATCH_TASK_ID: ${{ inputs.orca_task_id || \'\' }}' in block
    assert 'ORCA_EXPECTED_TASK_ID=' in block
    # The policy admission step remains the sole route for the exact task comment.
    admission = text.index("- name: Policy-admit one verified test-only task")
    admission_end = text.index("- name: Create bounded review-only task issues", admission)
    policy_block = text[admission:admission_end]
    from core.distributed_loop_contract import parse_issue_comment
    assert parse_issue_comment("/distributed-loop task_id=obsidian-search-notes-invalid-utf8-boundary-20261230-r2", "OWNER")["kind"] == "catalog_admission"
    assert parse_issue_comment("/distributed-loop task_id=obsidian-search-notes-invalid-utf8-boundary-20261230-r2", "MEMBER")["kind"] == "catalog_admission"
    assert parse_issue_comment("/distributed-loop task_id=obsidian-search-notes-invalid-utf8-boundary-20261230-r2", "COLLABORATOR")["kind"] == "catalog_admission"
    assert "parse_issue_comment" in policy_block
    assert 'status": "POLICY_ADMITTED"' in policy_block



def test_owner_reviewed_resume_command_enters_exact_catalog_policy_admission():
    from core.distributed_loop_contract import parse_issue_comment, task_source, task_target

    task_id = "render-client-service-readiness-deadline-timeout-20261231"
    command = (
        "/distributed-loop resume_task_id="
        + task_id
        + " confirm_cause_fixed=true reviewed=true"
    )
    parsed = parse_issue_comment(command, "OWNER")
    assert parsed == {"kind": "resume", "task_id": task_id, "max_tasks": 1}
    assert parse_issue_comment(command, "MEMBER") is None
    assert task_target(task_id) == "tests/test_render_client.py"
    assert task_source(task_id) == ("render_client.py", "wait_for_service_running")

    workflow = WORKFLOW.read_text(encoding="utf-8")
    admission = workflow.index("- name: Policy-admit one verified test-only task")
    runner = workflow.index("- name: Run one bounded autonomous task", admission)
    block = workflow[admission:runner]
    assert 'parsed.get("kind") in {"catalog_admission", "execution_approval", "resume"}' in block
    assert 'EXACT_TASK_ID="$parsed_admission"' in block
    assert 'elif [ -n "$EXACT_TASK_ID" ]' in block


def test_policy_json_snapshots_are_normalized_and_report_newlines_are_real():
    text = WORKFLOW.read_text(encoding="utf-8")
    admission = text.split("- name: Policy-admit one verified test-only task", 1)[1].split(
        "- name: Run one bounded autonomous task", 1
    )[0]
    assert 'json.loads(path.read_text(encoding="utf-8"))' in admission
    assert 'json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\\n"' in admission
    assert "POLICY_JSON_INPUT=BLOCKED" in admission
    assert "held_tasks_resumed" + chr(92) * 2 + "n\'" not in admission
    assert "held_tasks_resumed" + chr(92) + "n\'" in admission
    assert "POLICY_JSON_INPUT=PASS" in admission
