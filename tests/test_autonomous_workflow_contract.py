from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "overnight-development.yml"
REA_HANDOFF_WORKFLOW = ROOT / ".github" / "workflows" / "rea-verification-handoff.yml"
LOOP_WORKFLOW = ROOT / ".github" / "workflows" / "distributed-autonomous-loop.yml"

def test_autonomous_workflow_is_frozen_as_reusable_only():
    text = WORKFLOW.read_text(encoding="utf-8")
    event_block = text.split("on:", 1)[1].split("permissions:", 1)[0]
    assert "workflow_call:" in event_block
    assert "workflow_dispatch:" not in event_block
    assert "schedule:" not in event_block
    assert "push:" not in event_block

def test_autonomous_workflow_does_not_escape_github_or_shell_variables():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "\\${{" not in text
    assert "\\${AUTONOMOUS_" not in text
    assert "GOOGLE_SHEETS_SPREADSHEET_ID: ${{ secrets.GOOGLE_SHEETS_SPREADSHEET_ID }}" in text
    assert 'if [ -z "${GOOGLE_SHEETS_SPREADSHEET_ID:-}" ]; then' in text
    assert 'if [ -z "${GOOGLE_SHEETS_SERVICE_ACCOUNT_JSON:-}" ]; then' in text
    assert '\\${GOOGLE_SHEETS_SPREADSHEET_ID' not in text
    assert '\\${GOOGLE_SHEETS_SERVICE_ACCOUNT_JSON' not in text
    assert "GROQ_API_KEY: ${{ secrets.GROQ_API_KEY }}" in text
    assert 'export AUTONOMOUS_SAFETY_GATE_RESULT="${AUTONOMOUS_SAFETY_GATE_RESULT:-BLOCKED}"' in text
    assert 'SHEETS_LOGGING_RESULT: ${{ env.AUTONOMOUS_LOGGING_RESULT }}' in text

def test_autonomous_workflow_surfaces_google_sheets_failures():
    text = WORKFLOW.read_text(encoding="utf-8")
    audit_start = text.index("- name: Record autonomous development result to Google Sheets")
    audit_end = text.index("- name: Notify Slack", audit_start)
    audit = text[audit_start:audit_end]
    assert "if: always()" in audit
    assert "continue-on-error: true" not in audit
    assert "set -euo pipefail" in audit
    assert "Google Sheets logging verification failed" in audit


def test_autonomous_workflow_pins_hermes_release_installer():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "345cd2b057a452236de401d3534b8502a7465e8d/scripts/install.sh" in text
    assert "--commit 345cd2b057a452236de401d3534b8502a7465e8d" in text
    assert "--skip-computer-use" in text

def test_autonomous_workflow_reuses_the_worker_pushed_branch_for_pr_creation():
    text = WORKFLOW.read_text(encoding="utf-8")
    guard = text[text.index("- name: Create GitHub PR"):text.index("- name: Persist self-improvement history")]
    assert "gh pr list" in guard
    assert '--head "${BRANCH}"' in guard
    assert "--base main" in guard
    assert 'if [ -z "$PR_URL" ]; then' in guard
    assert "gh pr create" in guard
    assert 'Autonomous PR already exists: ${PR_URL}' in guard
    assert 'git ls-remote --exit-code origin "refs/heads/${BRANCH}"' not in guard


def test_nightly_autonomous_worker_is_frozen_as_reusable_only():
    worker = ROOT / ".github" / "workflows" / "nightly-autonomous-worker.yml"
    text = worker.read_text(encoding="utf-8")
    event_block = text.split("on:", 1)[1].split("permissions:", 1)[0]
    assert "workflow_call:" in event_block
    assert "workflow_dispatch:" not in event_block
    assert "schedule:" not in event_block


def test_autonomous_workflow_has_final_safety_gate_before_pr_creation():
    text = WORKFLOW.read_text(encoding="utf-8")
    gate = text[text.index("- name: Validate autonomous result and Safety Gate"):text.index("- name: Create GitHub PR")]
    assert "git diff --check" in gate
    assert "AUTONOMOUS_SAFETY_GATE_RESULT=PASS" in gate
    assert "AUTONOMOUS_SUMMARY_PATH" in gate


def test_autonomous_workflow_does_not_hardcode_one_development_target():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "tests/test_management_router.py に固定" not in text
    assert "安全な候補から現在のコードとテストに基づいて改善対象を1ファイルだけ選び" in text

def test_autonomous_workflow_persists_self_improvement_history_between_runs():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "Find previous completed autonomous run" in text
    assert "Verify autonomous ledger configuration" in text
    assert "missing GOOGLE_SHEETS_SPREADSHEET_ID" in text
    assert "missing GOOGLE_SHEETS_SERVICE_ACCOUNT_JSON" in text
    assert "gh run list --workflow overnight-development.yml --branch main --status completed --limit 20" in text
    assert "--json databaseId,conclusion" in text
    assert 'select(.conclusion != "skipped")' in text
    assert "--jq" in text
    assert "Restore previous self-improvement history" in text
    assert "uses: actions/download-artifact@v4" in text
    assert "run-id:" in text
    assert "SELF_IMPROVEMENT_HISTORY_PATH:" in text
    assert "self-improvement-state/self-improvement.jsonl" in text
    assert "Persist self-improvement history" in text
    assert "uses: actions/upload-artifact@v4" in text
    assert "name: autonomous-self-improvement-state" in text
    assert "if: always()" in text
    restore = text[text.index("Restore previous self-improvement history"):text.index("Record autonomous starting commit")]
    assert "workflow: overnight-development.yml" not in restore
    assert "branch: main" not in restore


def test_autonomous_workflow_is_not_triggered_directly():
    text = WORKFLOW.read_text(encoding="utf-8")
    event_block = text.split("on:", 1)[1].split("permissions:", 1)[0]
    assert "workflow_call:" in event_block
    assert "workflow_dispatch:" not in event_block
    assert "push:" not in event_block
    assert "schedule:" not in event_block



def test_rea_handoff_ignores_push_runs_and_accepts_only_bound_active_loop_sources():
    text = REA_HANDOFF_WORKFLOW.read_text(encoding="utf-8")
    assert "github.event.workflow_run.event == 'workflow_dispatch'" in text
    assert 'source_run.get("path") != ".github/workflows/distributed-autonomous-loop.yml"' in text
    assert 'source_run.get("head_branch") != "main"' in text
    assert 'source_run.get("event") not in {"workflow_dispatch", "issue_comment"}' in text
    assert 'source_status not in {"in_progress", "completed"}' in text
    assert '(source_status == "in_progress" and source_conclusion not in (None, ""))' in text
    assert '(source_status == "completed" and source_conclusion != "success")' in text
    assert 'parents[0].get("sha") != source_sha' in text
    assert 'row.get("base_sha") != source_sha' in text
    assert 'diff_scan = artifact_json(' in text
    assert '"rea-diff-scan.json"' in text
    assert "validate_independent_diff_evidence(" in text
    assert "validate_candidate_row_identity(" in text
    validator = (ROOT / "scripts" / "rea_handoff_evidence.py").read_text(encoding="utf-8")
    assert 'receipt.get("schema_version") != 2' in validator
    assert 'diff_scan.get("status") != "PASS"' in validator
    assert 'finding_count != 0' in validator
    assert 'verification_run.get("run_attempt")' in validator
    assert 'patches_tasks_hold_merge_deploy' in validator


def test_distributed_loop_refill_receives_only_the_verified_local_gemma4_e2b_lane():
    text = LOOP_WORKFLOW.read_text(encoding="utf-8")
    start = text.index("- name: Prepare bounded runtime task refill")
    end = text.index("- name: Check whether the bounded runtime queue has work", start)
    refill = text[start:end]
    assert "RSI_MODEL_PROVIDER: litert-local" in refill
    assert "AUTONOMOUS_RUN_SOURCE: distributed-loop" in refill
    assert "RSI_LOCAL_TASK_MODEL_NAME: gemma4-e2b-32k" in refill
    assert "RSI_LOCAL_MODEL_BASE_URL: http://127.0.0.1:11434" in refill
    assert "RSI_LOCAL_MODEL_PROTOCOL: litert-local" in refill
    assert text.index("- name: Install and verify Gemma 4 E2B on hosted CPU") < start
