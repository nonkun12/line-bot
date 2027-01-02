from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LOOP = ROOT / ".github" / "workflows" / "distributed-autonomous-loop.yml"
REVIEW = ROOT / ".github" / "workflows" / "register-resume-review.yml"


def test_resume_requests_enter_only_through_owner_reviewed_exact_task_command():
    source = LOOP.read_text(encoding="utf-8")
    job = source.split("jobs:\n", 1)[1].split("    runs-on:", 1)[0]
    assert "github.event.inputs.resume_task_id == ''" in job
    assert "startsWith(github.event.comment.body, '/distributed-loop resume_task_id=')" in job
    assert "github.event.comment.author_association == 'OWNER'" in job
    assert "confirm_cause_fixed=true" in source
    assert "reviewed=true" in source
    assert "--candidate-task-id" in source
    assert "scripts.confirm_recovery_resume_review" not in source

def test_review_registration_is_pending_only_and_never_runs_refill_or_task():
    source = REVIEW.read_text(encoding="utf-8")
    assert "scripts.resume_held_task" in source
    assert "resume_requires_review" in source
    assert "scripts.confirm_recovery_resume_review" not in source
    assert "autonomous_task_refill" not in source
    assert "Run one bounded autonomous task" not in source
    assert "Persist pending review request only" in source
    assert "DURABLE_REVIEW_PENDING" in source


def test_review_registration_uses_supported_run_artifact_listing_endpoint():
    source = REVIEW.read_text(encoding="utf-8")
    assert 'actions/runs/$FAILURE_RUN_ID/artifacts?per_page=100' in source
    assert '/attempts/$attempt/artifacts' not in source
    assert 'item["workflow_run"].get("id") == run_id' in source


def test_review_registration_preserves_goal_hold_and_verifies_durable_readback():
    source = REVIEW.read_text(encoding="utf-8")
    assert 'matching[0].get("status") not in {"HELD", "PENDING"}' in source
    assert "git show origin/autonomous-loop-state:.autonomous-loop-state.json" in source
    assert 'status.get("resume_requires_review") is not True' in source


def test_resume_review_confirmation_accepts_owner_comment_without_workflow_dispatch_ui():
    source = (ROOT / ".github" / "workflows" / "recovery-ai-resume-review.yml").read_text(encoding="utf-8")
    assert "issue_comment:" in source
    assert "github.event.comment.author_association == 'OWNER'" in source
    assert "confirm_resume_review" in source
    assert "confirm_cause_fixed=true" in source
    assert "steps.request.outputs.repair_sha" in source
    assert "workflow_dispatch:" in source


def test_resume_review_comment_requires_exact_sha_bound_evidence_and_owner():
    source = (ROOT / ".github" / "workflows" / "recovery-ai-resume-review.yml").read_text(encoding="utf-8")
    assert 'os.environ.get("AUTHOR_ASSOCIATION") != "OWNER"' in source
    assert r"[0-9a-f]{40}" in source
    assert "len({failure_run_id, pytest_run_id, rea_run_id}) != 3" in source
    assert "python scripts/verify_recovery_resume_evidence.py" in source
    assert "python scripts/confirm_recovery_resume_review.py" in source

def test_review_registration_uses_exact_attempt_scoped_artifact_name():
    source = REVIEW.read_text(encoding="utf-8")
    assert 'export SOURCE_RUN_ATTEMPT="$attempt"' in source
    assert 'expected = f"minimal-autonomous-loop-{run_id}-{attempt}"' in source



def test_resume_review_confirmation_supplies_catalog_for_goal_autopilot_identity():
    source = (ROOT / ".github" / "workflows" / "recovery-ai-resume-review.yml").read_text(encoding="utf-8")
    confirmation = source.split("Confirm and verify review in durable state", 1)[1].split(
        "Commit verified state update", 1
    )[0]
    assert "--catalog-file" in confirmation
    assert ".github/autonomous-loop-task-catalog.json" in confirmation



def test_resume_review_catalog_argument_uses_single_shell_continuation():
    source = (ROOT / ".github" / "workflows" / "recovery-ai-resume-review.yml").read_text(encoding="utf-8")
    confirmation = source.split("Confirm and verify review in durable state", 1)[1].split(
        "Commit verified state update", 1
    )[0]
    lines = confirmation.splitlines()
    index = next(i for i, line in enumerate(lines) if '--rea-run-id "$REA_RUN_ID"' in line)
    assert lines[index].endswith("\\")
    assert not lines[index].endswith("\\\\")
    assert '--complete-task "$COMPLETE_TASK"' in lines[index + 1]
    assert "--verified-evidence" in lines[index + 2]
    assert "--rea-receipt" in lines[index + 3]
    assert "--catalog-file" in lines[index + 4]



def test_manual_resume_workflow_dispatch_is_repository_owner_only():
    source = (ROOT / ".github" / "workflows" / "recovery-ai-resume-review.yml").read_text(encoding="utf-8")
    job = source.split("jobs:\n", 1)[1].split("    runs-on:", 1)[0]
    assert "github.event_name == 'workflow_dispatch' &&" in job
    assert "github.ref == 'refs/heads/main'" in job
    assert "github.actor == 'nonkun12'" in job
    assert "OWNER_LOGIN: ${{ github.actor }}" in source
