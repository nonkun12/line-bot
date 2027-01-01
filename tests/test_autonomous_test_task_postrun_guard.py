from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scripts.autonomous_task_target_allowlist import TARGETS
from scripts.autonomous_test_task_postrun_guard import (
    verify_append_only_test_change,
    main,
    verify_policy_run,
)


def test_accepts_exactly_one_appended_test_function():
    before = "def test_existing():\n    assert True\n"
    after = before + "\n\ndef test_new_boundary():\n    assert target(0) == 0\n"
    assert verify_append_only_test_change(before, after) == "test_new_boundary"


def test_accepts_only_the_exact_safe_stock_module_import():
    before = "def test_existing():\n    assert True\n"
    after = (
        "from core.stocks import StockQuote, safe_stock_quote\n"
        + before
        + "\ndef test_new():\n    assert safe_stock_quote is not None\n"
    )
    assert verify_append_only_test_change(before, after) == "test_new"


def test_rejects_other_module_level_imports():
    before = "def test_existing():\n    assert True\n"
    after = "import os\n" + before + "\ndef test_new():\n    assert True\n"
    with pytest.raises(ValueError, match="change_must_append_exactly_one"):
        verify_append_only_test_change(before, after)


def test_rejects_modification_of_existing_test():
    before = "def test_existing():\n    assert True\n"
    after = "def test_existing():\n    assert False\n\n\ndef test_new():\n    assert True\n"
    with pytest.raises(ValueError, match="existing_test_file_ast_was_modified"):
        verify_append_only_test_change(before, after)


def test_rejects_removal_of_existing_test():
    before = "def test_existing():\n    assert True\n"
    after = "def test_new():\n    assert True\n"
    with pytest.raises(ValueError, match="change_must_append_exactly_one"):
        verify_append_only_test_change(before, after)


def test_rejects_non_test_top_level_append():
    before = "def test_existing():\n    assert True\n"
    after = before + "\n\nVALUE = 1\n"
    with pytest.raises(ValueError, match="appended_node_is_not"):
        verify_append_only_test_change(before, after)


def test_rejects_network_or_process_api_in_new_test():
    before = "def test_existing():\n    assert True\n"
    after = before + "\n\ndef test_new():\n    subprocess.run(['echo', 'bad'])\n"
    with pytest.raises(ValueError, match="new_test_uses_forbidden"):
        verify_append_only_test_change(before, after)


def test_rejects_import_inside_new_test():
    before = "def test_existing():\n    assert True\n"
    after = before + "\n\ndef test_new():\n    import socket\n"
    with pytest.raises(ValueError, match="new_test_must_not_add_imports"):
        verify_append_only_test_change(before, after)


def test_rejects_pathlib_filesystem_mutation():
    before = "def test_existing():\n    assert True\n"
    after = before + "\n\ndef test_new(tmp_path):\n    tmp_path.joinpath('x').unlink(missing_ok=True)\n"
    with pytest.raises(ValueError, match="new_test_uses_forbidden_attribute"):
        verify_append_only_test_change(before, after)


def test_rejects_direct_builtins_namespace_access():
    before = "def test_existing():\n    assert True\n"
    after = before + "\n\ndef test_new():\n    __builtins__['open']('unexpected.txt')\n"
    with pytest.raises(ValueError, match="new_test_uses_forbidden_escape_hatch"):
        verify_append_only_test_change(before, after)


def test_rejects_dynamic_attribute_escape_hatch():
    before = "def test_existing():\n    assert True\n"
    after = before + "\n\ndef test_new():\n    getattr(__builtins__, 'eval')('1 + 1')\n"
    with pytest.raises(ValueError, match="new_test_uses_forbidden_escape_hatch|new_test_uses_forbidden_attribute"):
        verify_append_only_test_change(before, after)


def test_rejects_os_rename_even_without_direct_os_root_check():
    before = "def test_existing():\n    assert True\n"
    after = before + "\n\ndef test_new():\n    os.rename('a', 'b')\n"
    with pytest.raises(ValueError, match="new_test_uses_forbidden_attribute|new_test_uses_forbidden_os_api"):
        verify_append_only_test_change(before, after)




def test_admitted_source_module_is_derived_from_source_not_test_target():
    from scripts.autonomous_test_task_postrun_guard import _module_name_for_source_path

    assert _module_name_for_source_path("core/obsidian.py") == "core.obsidian"
    assert _module_name_for_source_path("tests/test_obsidian.py") == "tests.test_obsidian"


def test_append_only_guard_requires_exact_admitted_function_import_and_call():
    before = "def test_existing():\n    assert True\n"
    correct = (
        "from core.agent_events import target\n"
        + before
        + "\ndef test_new():\n    assert target(0) == 0\n"
    )
    assert verify_append_only_test_change(
        before, correct, expected_module="core.agent_events", expected_function="target"
    ) == "test_new"
    wrong = (
        "from core.agent_events import other\n"
        + before
        + "\ndef test_new():\n    assert other(0) == 0\n"
    )
    with pytest.raises(ValueError, match="change_must_append_exactly_one|new_test_module_import_not_allowlisted"):
        verify_append_only_test_change(
            before, wrong, expected_module="core.agent_events", expected_function="target"
        )


def test_append_only_guard_accepts_admitted_symbol_in_existing_multi_symbol_import():
    before = (
        "from core.obsidian import ObsidianError, ObsidianVault\n"
        "\ndef test_existing():\n    assert True\n"
    )
    after = before + (
        "\ndef test_new():\n"
        "    vault = ObsidianVault(None)\n"
        "    assert vault.search_notes('needle') == []\n"
    )

    assert verify_append_only_test_change(
        before,
        after,
        expected_module="core.obsidian",
        expected_function="ObsidianVault.search_notes",
    ) == "test_new"


def test_append_only_guard_accepts_agent_event_constructor_for_implicit_post_init():
    before = (
        "from core.agent_events import AgentEvent\n"
        "\ndef test_existing():\n    assert True\n"
    )
    after = before + (
        "\ndef test_new():\n"
        "    event = AgentEvent(event_id='e', task_id='t', agent_id='a', role='r', "
        "event_type='proposal_created', status='COMPLETED', payload=None)\n"
        "    assert dict(event.payload) == {}\n"
    )
    assert verify_append_only_test_change(
        before, after,
        expected_module="core.agent_events",
        expected_function="AgentEvent.__post_init__",
    ) == "test_new"


def test_append_only_guard_does_not_treat_helper_as_agent_event_constructor():
    before = (
        "from core.agent_events import AgentEvent\n"
        "\ndef test_existing():\n    assert True\n"
    )
    after = before + (
        "\ndef test_new():\n"
        "    event = _event(payload=None)\n"
        "    assert dict(event.payload) == {}\n"
    )
    with pytest.raises(ValueError, match="appended_test_does_not_call_admitted_source_function"):
        verify_append_only_test_change(
            before, after,
            expected_module="core.agent_events",
            expected_function="AgentEvent.__post_init__",
        )


def test_append_only_guard_rejects_imported_target_that_is_not_called():
    before = "def test_existing():\n    assert True\n"
    produced = (
        "from core.agent_events import target\n"
        + before
        + "\ndef test_new():\n    assert True\n"
    )
    with pytest.raises(ValueError, match="appended_test_does_not_call_admitted_source_function"):
        verify_append_only_test_change(
            before, produced, expected_module="core.agent_events", expected_function="target"
        )


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def _policy_git_repo(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    target = TARGETS[0][1]
    path = repo / target
    path.parent.mkdir(parents=True, exist_ok=True)
    before = "def test_existing():\n    assert True\n"
    source_path = TARGETS[0][0]
    source = repo / source_path
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("def target(value):\n    return value\n\ndef other(value):\n    return value\n", encoding="utf-8")
    path.write_text(before, encoding="utf-8")
    _git(repo, "add", source_path, target)
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    path.write_text("from core.agent_events import target\n" + before + "\n\ndef test_added():\n    assert target(0) == 0\n", encoding="utf-8")
    _git(repo, "add", target)
    _git(repo, "commit", "-m", "append test")
    produced = _git(repo, "rev-parse", "HEAD")
    policy = {
        "status": "POLICY_ADMITTED",
        "admitted_task_id": "task-1",
        "admitted_allowed_path": target,
        "admitted_source_path": source_path,
        "admitted_source_function": "target",
    }
    rows = [{
        "task_id": "task-1",
        "status": "PASS",
        "exit_code": 0,
        "base_sha": base,
        "produced_sha": produced,
    }]
    return repo, target, base, produced, policy, rows


def test_policy_run_validates_append_only_provisional_candidate_pending_rea(tmp_path):
    repo, target, base, produced, policy, rows = _policy_git_repo(tmp_path)
    row = rows[0]
    row.update({
        "status": "BLOCKED",
        "exit_code": 1,
        "failure_reason": "rea_artifact_hold",
        "provisional": True,
        "finalization_state": "PROVISIONAL",
        "task_completed": False,
        "post_generation_rea": {
            "status": "PASS",
            "base_sha": base,
            "target_sha": produced,
            "diagnostic_only": False,
            "publish_gate_passed": False,
            "diff_sha256": "a" * 64,
        },
        "rea_artifact": {
            "status": "HOLD",
            "reason_code": "verification_incomplete",
            "diff_scan": "PASS",
            "stop_state": "INACTIVE",
            "hold_state": "CLEAR",
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
        "recovery_ai": {"recorded": False, "status": "PROVISIONAL"},
        "control_tower": {
            "recorded": False,
            "orchestration": {
                "phase": "PROVISIONAL",
                "allow_continue": False,
                "repair_executed": False,
            },
        },
    })

    _git(repo, "checkout", "--detach", base)
    result = verify_policy_run(policy, rows, repo, base)

    assert result["status"] == "POLICY_GUARD_PROVISIONAL_PENDING_REA"
    assert result["change"] == "APPENDED_ONE_TEST"
    assert result["test_function"] == "test_added"


def test_policy_run_rejects_provisional_candidate_without_exact_rea_pass(tmp_path):
    repo, target, base, produced, policy, rows = _policy_git_repo(tmp_path)
    row = rows[0]
    row.update({
        "status": "BLOCKED",
        "exit_code": 1,
        "failure_reason": "rea_artifact_hold",
        "provisional": True,
        "finalization_state": "PROVISIONAL",
        "task_completed": False,
        "post_generation_rea": {"status": "BLOCKED", "base_sha": base, "target_sha": produced},
    })
    with pytest.raises(ValueError, match="policy_task_did_not_complete_successfully"):
        verify_policy_run(policy, rows, repo, base)


def test_policy_run_blocks_when_admitted_task_execution_evidence_is_missing(tmp_path):
    repo, target, base, produced, policy, _ = _policy_git_repo(tmp_path)
    with pytest.raises(ValueError, match="policy_task_execution_evidence_missing_or_ambiguous"):
        verify_policy_run(policy, [], repo, base)


def test_policy_run_blocks_when_admitted_task_failed_before_commit(tmp_path):
    repo, target, base, produced, policy, rows = _policy_git_repo(tmp_path)
    rows[0]["status"] = "BLOCKED"
    rows[0]["exit_code"] = 80
    with pytest.raises(ValueError, match="policy_task_did_not_complete_successfully"):
        verify_policy_run(policy, rows, repo, base)


@pytest.mark.parametrize("status", ["NOT_ADMITTED", "POLICY_BLOCKED", "UNKNOWN"])
def test_policy_run_rejects_unknown_or_blocked_policy_status(tmp_path, status):
    repo, target, base, produced, policy, rows = _policy_git_repo(tmp_path)
    policy["status"] = status
    with pytest.raises(ValueError, match="policy_report_status_invalid"):
        verify_policy_run(policy, rows, repo, base)


def test_policy_run_skips_only_explicit_policy_skipped_status(tmp_path):
    repo, target, base, produced, policy, _ = _policy_git_repo(tmp_path)
    policy["status"] = "POLICY_SKIPPED"
    result = verify_policy_run(policy, [], repo, base)
    assert result == {"status": "POLICY_GUARD_SKIPPED", "reason": "no_policy_admission"}


def test_policy_run_requires_produced_commit_to_be_checked_out_head(tmp_path):
    repo, target, base, produced, policy, rows = _policy_git_repo(tmp_path)
    _git(repo, "checkout", "--detach", base)
    with pytest.raises(ValueError, match="produced_sha_is_not_checked_out_head"):
        verify_policy_run(policy, rows, repo, base)


def test_policy_run_rejects_uncommitted_or_untracked_changes(tmp_path):
    repo, target, base, produced, policy, rows = _policy_git_repo(tmp_path)
    (repo / "unexpected.txt").write_text("untracked", encoding="utf-8")
    with pytest.raises(ValueError, match="worktree_not_clean_after_commit"):
        verify_policy_run(policy, rows, repo, base)


def test_policy_run_accepts_exact_clean_sha_bound_append(tmp_path):
    repo, target, base, produced, policy, rows = _policy_git_repo(tmp_path)
    result = verify_policy_run(policy, rows, repo, base)
    assert result["status"] == "POLICY_GUARD_PASS"
    assert result["test_function"] == "test_added"


def test_policy_run_allows_only_known_workflow_diagnostic_artifacts(tmp_path):
    repo, target, base, produced, policy, rows = _policy_git_repo(tmp_path)
    diagnostic = repo / "artifacts" / "maintenance-ai" / "diagnosis.json"
    diagnostic.parent.mkdir(parents=True)
    diagnostic.write_text("{}\n", encoding="utf-8")
    result = verify_policy_run(policy, rows, repo, base)
    assert result["status"] == "POLICY_GUARD_PASS"



def test_cli_skips_missing_results_only_for_explicit_policy_skipped(tmp_path, monkeypatch, capsys):
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps({"status": "POLICY_SKIPPED"}), encoding="utf-8")
    results_path = tmp_path / "missing-results.jsonl"
    monkeypatch.setattr(
        "sys.argv",
        [
            "autonomous_test_task_postrun_guard",
            "--policy-report", str(policy_path),
            "--results", str(results_path),
            "--base-sha", "0" * 40,
        ],
    )

    assert main() == 0
    output = json.loads(capsys.readouterr().out)
    assert output == {"status": "POLICY_GUARD_SKIPPED", "reason": "no_policy_admission"}




@pytest.mark.parametrize("status", ["NOT_ADMITTED", "POLICY_BLOCKED", "UNKNOWN"])
def test_cli_fails_closed_for_unknown_or_blocked_policy_status(tmp_path, monkeypatch, capsys, status):
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps({"status": status}), encoding="utf-8")
    results_path = tmp_path / "missing-results.jsonl"
    monkeypatch.setattr(
        "sys.argv",
        [
            "autonomous_test_task_postrun_guard",
            "--policy-report", str(policy_path),
            "--results", str(results_path),
            "--base-sha", "0" * 40,
        ],
    )

    assert main() == 2
    assert "policy_report_status_invalid" in capsys.readouterr().out


def test_cli_fails_closed_when_admitted_policy_results_file_is_missing(tmp_path, monkeypatch, capsys):
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(
        json.dumps({
            "status": "POLICY_ADMITTED",
            "admitted_task_id": "task-1",
            "admitted_allowed_path": TARGETS[0][1],
        }),
        encoding="utf-8",
    )
    results_path = tmp_path / "missing-results.jsonl"
    monkeypatch.setattr(
        "sys.argv",
        [
            "autonomous_test_task_postrun_guard",
            "--policy-report", str(policy_path),
            "--results", str(results_path),
            "--base-sha", "0" * 40,
        ],
    )

    assert main() == 2
    assert "policy_admitted_results_file_missing" in capsys.readouterr().out

def _render_client_test_only_policy_repo(tmp_path):
    from scripts.autonomous_task_target_allowlist import TEST_ONLY_TASK_SOURCES, TEST_ONLY_TASK_TARGETS

    task_id = "render-client-service-readiness-deadline-timeout-20261231"
    target = TEST_ONLY_TASK_TARGETS[task_id]
    source_path, source_function = TEST_ONLY_TASK_SOURCES[task_id]
    repo = tmp_path / "render-client-policy-repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    source = repo / source_path
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("def wait_for_service_running():\n    return True\n", encoding="utf-8")
    test_file = repo / target
    test_file.parent.mkdir(parents=True, exist_ok=True)
    before = "def test_existing_render_client_case():\n    assert True\n"
    test_file.write_text(before, encoding="utf-8")
    _git(repo, "add", source_path, target)
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    after = (
        "from render_client import wait_for_service_running\n"
        + before
        + "\ndef test_render_client_deadline_boundary_added():\n"
        + "    assert wait_for_service_running() is True\n"
    )
    test_file.write_text(after, encoding="utf-8")
    _git(repo, "add", target)
    _git(repo, "commit", "-m", "append render client test")
    produced = _git(repo, "rev-parse", "HEAD")
    policy = {
        "status": "POLICY_ADMITTED",
        "admitted_task_id": task_id,
        "admitted_allowed_path": target,
        "admitted_source_path": source_path,
        "admitted_source_function": source_function,
    }
    rows = [{
        "task_id": task_id,
        "status": "PASS",
        "exit_code": 0,
        "base_sha": base,
        "produced_sha": produced,
    }]
    return repo, base, policy, rows


def test_policy_run_accepts_exact_render_client_test_only_target(tmp_path):
    repo, base, policy, rows = _render_client_test_only_policy_repo(tmp_path)

    result = verify_policy_run(policy, rows, repo, base)

    assert result["status"] == "POLICY_GUARD_PASS"
    assert result["task_id"] == "render-client-service-readiness-deadline-timeout-20261231"
    assert result["change"] == "APPENDED_ONE_TEST"
    assert result["test_function"] == "test_render_client_deadline_boundary_added"


def test_policy_run_rejects_render_client_target_with_mismatched_task_identity(tmp_path):
    repo, base, policy, rows = _render_client_test_only_policy_repo(tmp_path)
    policy["admitted_task_id"] = "unrelated-task"
    rows[0]["task_id"] = "unrelated-task"

    with pytest.raises(ValueError, match="admitted_source_path_does_not_match_allowlisted_test"):
        verify_policy_run(policy, rows, repo, base)


def test_policy_run_rejects_render_client_target_with_mismatched_source_function(tmp_path):
    repo, base, policy, rows = _render_client_test_only_policy_repo(tmp_path)
    policy["admitted_source_function"] = "other_function"

    with pytest.raises(ValueError, match="admitted_source_path_does_not_match_allowlisted_test"):
        verify_policy_run(policy, rows, repo, base)


def test_append_only_guard_allows_only_exact_http_error_regression_imports():
    before = "def test_existing():\\n    assert True\\n"
    after = (
        "from scripts.universal_app_builder import github_api\\n"
        + before
        + "\\ndef test_github_api_http_error_preserves_status_body_and_cause(monkeypatch):\\n"
        + "    import io\\n"
        + "    from urllib.error import HTTPError\\n"
        + "    from scripts import universal_app_builder\\n"
        + "    error = HTTPError('https://example.invalid', 403, 'Forbidden', hdrs=None, fp=io.BytesIO(b'body'))\\n"
        + "    monkeypatch.setattr(universal_app_builder.urlrequest, 'urlopen', lambda *args, **kwargs: (_ for _ in ()).throw(error))\\n"
        + "    try:\\n"
        + "        github_api('/repos/example/project', 'test-token')\\n"
        + "    except RuntimeError as exc:\\n"
        + "        assert exc.__cause__ is error\\n"
        + "    else:\\n"
        + "        raise AssertionError('expected RuntimeError')\\n"
    )
    assert verify_append_only_test_change(
        before,
        after,
        expected_module="scripts.universal_app_builder",
        expected_function="github_api",
    ) == "test_github_api_http_error_preserves_status_body_and_cause"


def test_http_error_regression_allowlist_does_not_allow_extra_imports():
    before = "def test_existing():\\n    assert True\\n"
    after = (
        "from scripts.universal_app_builder import github_api\\n"
        + before
        + "\\ndef test_github_api_http_error_preserves_status_body_and_cause(monkeypatch):\\n"
        + "    import io\\n"
        + "    from urllib.error import HTTPError\\n"
        + "    from scripts import universal_app_builder\\n"
        + "    import socket\\n"
        + "    github_api('/repos/example/project', 'test-token')\\n"
    )
    with pytest.raises(ValueError, match="new_test_must_not_add_imports"):
        verify_append_only_test_change(
            before,
            after,
            expected_module="scripts.universal_app_builder",
            expected_function="github_api",
        )
