import hashlib
import json
from types import SimpleNamespace

import pytest

from scripts.opencode_task_admission import (
    AdmissionError,
    decide_task_admission,
)


TASK = {
    "id": "review-coverage-gap-0d0b436268",
    "instruction": "Add one additive pytest boundary test for a missing-file error.",
    "allowed_paths": ["tests/test_example.py"],
}


class FakeClient:
    model = "gemma4-e2b"

    def __init__(self, content):
        self.content = content
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        self.kwargs = kwargs
        type(self).last_kwargs = kwargs
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self.content))]
        )


def test_opencode_approval_is_bound_to_exact_test_task():
    result = decide_task_admission(
        {"tasks": [TASK]}, FakeClient('{"decision":"APPROVE","reason_code":"narrow_test"}')
    )
    assert result["status"] == "APPROVED"
    assert result["task_id"] == TASK["id"]
    assert result["decision_source"] == "litert_lm_local_gemma4_e2b"
    assert FakeClient.last_kwargs["response_format"] == {"type": "json_object"}
    assert FakeClient.last_kwargs["include_reasoning"] is False
    assert result["allowed_paths"] == ["tests/test_example.py"]
    assert len(result["instruction_sha256"]) == 64



@pytest.mark.parametrize(
    ("task", "reason"),
    [
        ({**TASK, "allowed_paths": ["scripts/worker.py"]}, "scope_must_be_test_python_only"),
        ({**TASK, "allowed_paths": ["tests/../worker.py"]}, "scope_must_be_test_python_only"),
        ({**TASK, "instruction": "Deploy to production now"}, "instruction_contains_sensitive_operation"),
        ({**TASK, "instruction": "Modify workflow permissions"}, "instruction_contains_sensitive_operation"),
    ],
)
def test_unsafe_scope_or_instruction_is_rejected_before_model_call(task, reason):
    with pytest.raises(AdmissionError, match=reason):
        decide_task_admission({"tasks": [task]}, FakeClient('{"decision":"APPROVE","reason_code":"ok"}'))


def test_multiple_tasks_are_rejected():
    with pytest.raises(AdmissionError, match="exactly_one_runtime_task_required"):
        decide_task_admission({"tasks": [TASK, TASK]}, FakeClient('{"decision":"APPROVE","reason_code":"ok"}'))



def test_valid_decision_ignores_non_authoritative_extra_model_fields():
    result = decide_task_admission(
        {"tasks": [TASK]},
        FakeClient(
            '{"decision":"APPROVE","reason_code":"narrow_test",'
            '"explanation":"single additive test only"}'
        ),
    )
    assert result["status"] == "APPROVED"
    assert result["task_id"] == TASK["id"]


def test_opencode_rejection_blocks_execution():
    with pytest.raises(AdmissionError, match="opencode_rejected:uncertain"):
        decide_task_admission({"tasks": [TASK]}, FakeClient('{"decision":"REJECT","reason_code":"uncertain"}'))


@pytest.mark.parametrize("content", ["APPROVE", "{}", '{"decision":"APPROVE","reason_code":"bad value"}'])
def test_invalid_model_output_fails_closed(content):
    with pytest.raises(AdmissionError):
        decide_task_admission({"tasks": [TASK]}, FakeClient(content))


def test_workflow_uses_verified_local_gemma4_admission_instead_of_manual_task_approval():
    from pathlib import Path

    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    gate = workflow.index("- name: Admit exact owner-approved task or consult local Gemma 4 E2B")
    runner = workflow.index("- name: Run one bounded autonomous task")
    segment = workflow[gate:runner]
    assert "opencode_task_admission" in segment
    assert "LOCAL_MODEL_PROVIDER" in workflow
    assert "LOCAL_MODEL_INFERENCE_VERIFIED" in workflow
    assert "APPROVAL_DECISION" not in segment
    assert "APPROVAL_TASK_ID" not in segment



POLICY_TASK = {
    "id": "review-coverage-gap-24a2aaa3d3",
    "instruction": (
        "tests/test_self_improvement_state.py の末尾に、read_jsonl "
        "(scripts/self_improvement_state.py:160) の境界条件を検証する新しいpytest "
        "test関数を1つだけ追記してください。"
        "作業前に既存テスト・fixture・間接カバレッジを確認してください。"
        "既存テストが同一の入力・条件・期待結果を検証し、該当するテスト名を具体的に示せる場合に限り"
        "NO_CHANGEを報告してください。"
        "不確実な場合はNO_CHANGEにせず、重複しない別の境界条件を選んで新しいテストを作成してください。"
        "既存の関数・assert・fixture・parametrize・classは変更、削除、改名、移動禁止。"
        "変更可能なのは指定テストファイル1つだけ。"
        "実装コード・CI設定・候補一覧・永続状態は禁止。"
        "ネットワーク、シークレット、外部プロセス、マージ、デプロイは禁止。"
        "テストは決定的かつローカルで完結させ、ファイル操作が必要ならpytestのtmp_path内に限定してください。"
    ),
    "allowed_paths": ["tests/test_self_improvement_state.py"],
}


def test_compact_prompt_preserves_full_decision_contract():
    client = FakeClient('{"decision":"APPROVE","reason_code":"bounded_test_only"}')

    result = decide_task_admission({"tasks": [POLICY_TASK]}, client)

    prompt = client.kwargs["messages"][1]["content"]
    assert result["status"] == "APPROVED"
    assert "tests/test_self_improvement_state.py" in prompt
    assert "read_jsonl" in prompt
    assert "scripts/self_improvement_state.py" in prompt
    # 既存テストの入力・条件・期待結果を調査すること
    assert "indirect coverage" in prompt
    assert "input, condition and expected result" in prompt
    # 同一なら NO_CHANGE とし、何も追加しないこと
    assert "NO_CHANGE" in prompt
    assert "requires NO_CHANGE when an existing test already verifies" in prompt
    # 未カバーの異なる境界条件が確認できた場合だけ1件追加すること
    assert "different, uncovered boundary condition stated in boundary_contract" in prompt
    assert "NOT_SPECIFIED_IN_INSTRUCTION" in prompt
    # 具体的な入力・条件・期待結果が不明なら REJECT すること
    assert "boundary_contract_incomplete" in prompt
    # 既存テスト・fixture・helper・parametrize・class の保持と禁止操作
    assert "fixtures, parametrization, classes, imports and helpers" in prompt
    assert "do not change, delete, rename or move them" in prompt
    assert "any other file edits" in prompt
    assert "operating-system operations" in prompt
    assert "tmp_path" in prompt
    # ハッシュは完全性の証跡であり、意味保持の代替ではない
    assert "original_instruction_sha256" in prompt
    assert "decision_contract" in prompt
    assert "validated_task_instruction" not in prompt
    assert len(prompt) < 3000


def test_no_change_contract_is_represented_for_duplicate_coverage():
    client = FakeClient('{"decision":"APPROVE","reason_code":"no_change_if_duplicate"}')

    result = decide_task_admission({"tasks": [POLICY_TASK]}, client)

    assert result["status"] == "APPROVED"
    assert result["reason_code"] == "no_change_if_duplicate"
    prompt = client.kwargs["messages"][1]["content"]
    assert "same input, condition and expected result" in prompt
    assert "requires NO_CHANGE when an existing test already verifies" in prompt


def test_uncovered_boundary_limits_addition_to_that_condition():
    client = FakeClient('{"decision":"APPROVE","reason_code":"uncovered_boundary"}')

    result = decide_task_admission({"tasks": [POLICY_TASK]}, client)

    prompt = client.kwargs["messages"][1]["content"]
    assert "different, uncovered boundary condition stated in boundary_contract" in prompt
    assert "permits adding exactly one pytest test" in prompt
    # 許可パスと execution approval 境界は拡張しない
    assert result["allowed_paths"] == ["tests/test_self_improvement_state.py"]
    expected = hashlib.sha256(
        json.dumps(["tests/test_self_improvement_state.py"], separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    assert result["allowed_paths_sha256"] == expected


def test_incomplete_boundary_contract_rejects_closed():
    client = FakeClient(
        '{"decision":"REJECT","reason_code":"boundary_contract_incomplete"}'
    )

    with pytest.raises(AdmissionError, match="opencode_rejected:boundary_contract_incomplete"):
        decide_task_admission({"tasks": [POLICY_TASK]}, client)

    prompt = client.kwargs["messages"][1]["content"]
    assert "If boundary_contract is NOT_SPECIFIED_IN_INSTRUCTION" in prompt
    assert "REJECT with reason_code boundary_contract_incomplete" in prompt


def test_concrete_boundary_contract_is_passed_to_model():
    task = dict(POLICY_TASK)
    task["instruction"] = POLICY_TASK["instruction"].replace(
        "の境界条件を検証する",
        "の境界条件を検証する。具体的には、空文字列の行を渡した場合に空行をスキップし有効行のみ返すこと。",
    )
    client = FakeClient('{"decision":"APPROVE","reason_code":"bounded_test_only"}')

    decide_task_admission({"tasks": [task]}, client)

    prompt = client.kwargs["messages"][1]["content"]
    assert '"boundary_contract": "空文字列の行を渡した場合に空行をスキップし有効行のみ返すこと"' in prompt
    assert '"boundary_contract": "NOT_SPECIFIED_IN_INSTRUCTION"' not in prompt


def test_missing_boundary_contract_is_marked_for_fail_closed():
    client = FakeClient('{"decision":"APPROVE","reason_code":"bounded_test_only"}')

    decide_task_admission({"tasks": [POLICY_TASK]}, client)

    prompt = client.kwargs["messages"][1]["content"]
    assert '"boundary_contract": "NOT_SPECIFIED_IN_INSTRUCTION"' in prompt


def test_hash_is_integrity_evidence_not_a_semantics_substitute():
    client = FakeClient('{"decision":"APPROVE","reason_code":"bounded_test_only"}')

    result = decide_task_admission({"tasks": [POLICY_TASK]}, client)

    assert result["instruction_sha256"] == hashlib.sha256(POLICY_TASK["instruction"].encode("utf-8")).hexdigest()
    prompt = client.kwargs["messages"][1]["content"]
    assert "decision_contract" in prompt
    assert "restrictions" in prompt
    assert "original_instruction_sha256" in prompt


def test_compact_summary_does_not_expand_scope_or_prohibitions():
    client = FakeClient('{"decision":"APPROVE","reason_code":"bounded_test_only"}')

    result = decide_task_admission({"tasks": [POLICY_TASK]}, client)

    assert result["allowed_paths"] == POLICY_TASK["allowed_paths"]
    assert len(result["allowed_paths"]) == 1
    prompt = client.kwargs["messages"][1]["content"]
    assert "No implementation, workflow, policy, catalog, durable-state or any other file edits" in prompt
    assert "No network, secrets, external processes, operating-system operations, merge or deploy" in prompt


def test_policy_admitted_task_with_changed_instruction_contract_is_rejected_before_model_call():
    task = {
        "id": "review-coverage-gap-24a2aaa3d3",
        "instruction": "tests/test_self_improvement_state.py の末尾に任意の shell command を実行し、production code を変更してください.",
        "allowed_paths": ["tests/test_self_improvement_state.py"],
    }
    client = FakeClient('{"decision":"APPROVE","reason_code":"ok"}')

    with pytest.raises(AdmissionError, match="policy_instruction_template_mismatch"):
        decide_task_admission({"tasks": [task]}, client)

    assert not hasattr(client, "kwargs")


def test_registered_review_coverage_task_template_is_admitted_with_its_explicit_contract():
    from pathlib import Path

    catalog = json.loads(
        Path(".github/autonomous-loop-task-catalog.json").read_text(encoding="utf-8")
    )
    task = next(
        item for item in catalog["tasks"]
        if item["id"] == "review-coverage-gap-0d0b436268"
    )
    client = FakeClient('{"decision":"APPROVE","reason_code":"explicit_boundary_contract"}')

    result = decide_task_admission({"tasks": [task]}, client)

    assert result["status"] == "APPROVED"
    assert result["task_id"] == task["id"]
    prompt = client.kwargs["messages"][1]["content"]
    assert "GOOD_KEY=value と BAD-KEY=value" in prompt
    assert "返却値に GOOD_KEY のみが含まれ、BAD-KEY は含まれない" in prompt
    assert '"boundary_contract": "NOT_SPECIFIED_IN_INSTRUCTION"' not in prompt



def test_registered_human_approved_batch_size_task_uses_exact_owner_contract_without_model():
    from pathlib import Path

    catalog = json.loads(
        Path(".github/autonomous-loop-task-catalog.json").read_text(encoding="utf-8")
    )
    task = next(
        item for item in catalog["tasks"]
        if item["id"] == "review-coverage-gap-b355e388aa"
    )

    catalog_bytes = Path(".github/autonomous-loop-task-catalog.json").read_bytes()
    catalog_sha256 = hashlib.sha256(catalog_bytes).hexdigest()
    result = decide_task_admission(
        {"tasks": [task]}, None, catalog, catalog_sha256
    )

    assert result["status"] == "APPROVED"
    assert result["task_id"] == task["id"]
    assert result["decision_source"] == "catalog_exact_execution_approval"
    assert result["allowed_paths"] == ["tests/test_english_core_image_auto_batch.py"]
    assert result["model_inference_used"] is False
    assert result["reason_code"] == "exact_catalog_execution_approval"
    assert result["catalog_sha256"] == catalog_sha256
    assert result["task_id_sha256"] == hashlib.sha256(task["id"].encode()).hexdigest()
    assert result["instruction_sha256"] == hashlib.sha256(task["instruction"].encode()).hexdigest()
    assert result["allowed_paths_sha256"] == hashlib.sha256(
        json.dumps(task["allowed_paths"], separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def test_main_skips_model_for_exact_owner_approved_batch_size_candidate(monkeypatch, tmp_path):
    import sys
    from scripts import opencode_task_admission as admission
    from pathlib import Path

    catalog = json.loads(
        Path(".github/autonomous-loop-task-catalog.json").read_text(encoding="utf-8")
    )
    task = next(
        item for item in catalog["tasks"]
        if item["id"] == "review-coverage-gap-b355e388aa"
    )
    queue_path = tmp_path / "queue.json"
    output_path = tmp_path / "admission.json"
    queue_path.write_text(json.dumps({"tasks": [task]}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["opencode_task_admission", "--queue", str(queue_path), "--catalog", ".github/autonomous-loop-task-catalog.json", "--output", str(output_path)])
    monkeypatch.setattr(admission, "create_local_model_client_from_env", lambda: pytest.fail("model must not be created"))

    assert admission.main() == 0
    result = json.loads(output_path.read_text(encoding="utf-8"))
    assert result["decision_source"] == "catalog_exact_execution_approval"
    assert result["model_inference_used"] is False


def test_batch_size_candidate_with_modified_instruction_fails_closed():
    from pathlib import Path

    catalog = json.loads(
        Path(".github/autonomous-loop-task-catalog.json").read_text(encoding="utf-8")
    )
    task = dict(next(
        item for item in catalog["tasks"]
        if item["id"] == "review-coverage-gap-b355e388aa"
    ))
    task["instruction"] += " Also deploy to production."
    with pytest.raises(AdmissionError, match="instruction_contains_sensitive_operation"):
        decide_task_admission({"tasks": [task]}, None)


def test_batch_size_candidate_with_modified_or_broadened_instruction_fails_closed():
    from pathlib import Path

    catalog = json.loads(
        Path(".github/autonomous-loop-task-catalog.json").read_text(encoding="utf-8")
    )
    task = dict(next(
        item for item in catalog["tasks"]
        if item["id"] == "review-coverage-gap-b355e388aa"
    ))
    task["instruction"] = task["instruction"].replace(
        "--batch-size 0", "run deploy to production"
    )
    client = FakeClient('{"decision":"APPROVE","reason_code":"unsafe"}')

    with pytest.raises(AdmissionError, match="instruction_contains_sensitive_operation"):
        decide_task_admission({"tasks": [task]}, client)

    assert not hasattr(client, "kwargs")


def test_registered_human_approved_macos_readiness_task_uses_exact_owner_contract_without_model():
    task = {
        "id": "review-coverage-gap-90e348f039",
        "instruction": "人手レビュー後に限り、tests/test_macos_kanban_obsidian_readiness.py に main (scripts/macos_kanban_obsidian_readiness.py:254) の境界条件を検証する新しい回帰テストを1件追加してください。まず既存テストと間接カバレッジを確認し、重複する場合は変更せず理由を報告してください。既存テスト関数・assert・fixture・parametrize・classは変更、削除、改名、並べ替え禁止。ファイル末尾に新しいpytest test関数を1つだけ追記し、既存定義を一切変更しないでください。安全な追記ができなければ変更せず理由を報告してください。変更は指定テストファイル1つだけ。実装コード・workflow・catalog・stateは変更禁止。外部通信・シークレット参照・OS操作・マージ・デプロイは禁止。",
        "allowed_paths": ["tests/test_macos_kanban_obsidian_readiness.py"],
        "source_issue": 2206,
        "proposal_fingerprint": "cb8e7793c23d8f94a8c05a01f8c6eba08597338812b7c9ff6d1219578057919e",
    }

    client = FakeClient('{"decision":"APPROVE","reason_code":"narrow_test"}')
    result = decide_task_admission({"tasks": [task]}, client)

    assert result["status"] == "APPROVED"
    assert result["decision_source"] == "litert_lm_local_gemma4_e2b"
    assert result["task_id"] == task["id"]
    assert result["allowed_paths"] == ["tests/test_macos_kanban_obsidian_readiness.py"]
    assert result["model_inference_used"] is True


def test_registered_human_approved_macos_task_requires_exact_approval_evidence():
    task = {
        "id": "review-coverage-gap-90e348f039",
        "instruction": "人手レビュー後に限り、tests/test_macos_kanban_obsidian_readiness.py に main (scripts/macos_kanban_obsidian_readiness.py:254) の境界条件を検証する新しい回帰テストを1件追加してください。まず既存テストと間接カバレッジを確認し、重複する場合は変更せず理由を報告してください。既存テスト関数・assert・fixture・parametrize・classは変更、削除、改名、並べ替え禁止。ファイル末尾に新しいpytest test関数を1つだけ追記し、既存定義を一切変更しないでください。安全な追記ができなければ変更せず理由を報告してください。変更は指定テストファイル1つだけ。実装コード・workflow・catalog・stateは変更禁止。外部通信・シークレット参照・OS操作・マージ・デプロイは禁止。",
        "allowed_paths": ["tests/test_macos_kanban_obsidian_readiness.py"],
        "source_issue": 2207,
        "proposal_fingerprint": "cb8e7793c23d8f94a8c05a01f8c6eba08597338812b7c9ff6d1219578057919e",
    }

    with pytest.raises(AdmissionError, match="manual_approval_evidence_mismatch"):
        decide_task_admission({"tasks": [task]}, None)


def test_main_skips_model_for_exact_owner_approved_manual_candidate(monkeypatch, tmp_path):
    import sys
    from scripts import opencode_task_admission as admission

    task = {
        "id": "review-coverage-gap-90e348f039",
        "instruction": "人手レビュー後に限り、tests/test_macos_kanban_obsidian_readiness.py に main (scripts/macos_kanban_obsidian_readiness.py:254) の境界条件を検証する新しい回帰テストを1件追加してください。まず既存テストと間接カバレッジを確認し、重複する場合は変更せず理由を報告してください。既存テスト関数・assert・fixture・parametrize・classは変更、削除、改名、並べ替え禁止。ファイル末尾に新しいpytest test関数を1つだけ追記し、既存定義を一切変更しないでください。安全な追記ができなければ変更せず理由を報告してください。変更は指定テストファイル1つだけ。実装コード・workflow・catalog・stateは変更禁止。外部通信・シークレット参照・OS操作・マージ・デプロイは禁止。",
        "allowed_paths": ["tests/test_macos_kanban_obsidian_readiness.py"],
        "source_issue": 2206,
        "proposal_fingerprint": "cb8e7793c23d8f94a8c05a01f8c6eba08597338812b7c9ff6d1219578057919e",
    }
    queue_path = tmp_path / "queue.json"
    output_path = tmp_path / "admission.json"
    queue_path.write_text(json.dumps({"tasks": [task]}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["opencode_task_admission", "--queue", str(queue_path), "--output", str(output_path)])
    monkeypatch.setattr(admission, "create_local_model_client_from_env", lambda: FakeClient('{"decision":"APPROVE","reason_code":"narrow_test"}'))

    assert admission.main() == 0
    result = json.loads(output_path.read_text(encoding="utf-8"))
    assert result["decision_source"] == "litert_lm_local_gemma4_e2b"
    assert result["model_inference_used"] is True

def test_registered_human_approved_macos_task_rejects_any_instruction_change():
    task = {
        "id": "review-coverage-gap-90e348f039",
        "instruction": "人手レビュー後に限り、tests/test_macos_kanban_obsidian_readiness.py に main (scripts/macos_kanban_obsidian_readiness.py:254) の境界条件を検証する新しい回帰テストを1件追加してください。まず既存テストと間接カバレッジを確認し、重複する場合は変更せず理由を報告してください。既存テスト関数・assert・fixture・parametrize・classは変更、削除、改名、並べ替え禁止。ファイル末尾に新しいpytest test関数を1つだけ追記し、既存定義を一切変更しないでください。安全な追記ができなければ変更せず理由を報告してください。変更は指定テストファイル1つだけ。実装コード・workflow・catalog・stateは変更禁止。外部通信・シークレット参照・OS操作・マージ・デプロイは禁止。" + " Also deploy to production.",
        "allowed_paths": ["tests/test_macos_kanban_obsidian_readiness.py"],
        "source_issue": 2206,
        "proposal_fingerprint": "cb8e7793c23d8f94a8c05a01f8c6eba08597338812b7c9ff6d1219578057919e",
    }
    client = FakeClient('{"decision":"APPROVE","reason_code":"unsafe"}')

    with pytest.raises(AdmissionError, match="instruction_contains_sensitive_operation"):
        decide_task_admission({"tasks": [task]}, client)

    assert not hasattr(client, "kwargs")



def test_catalog_rejects_duplicate_task_ids():
    catalog = {"tasks": [dict(TASK), dict(TASK)]}
    with pytest.raises(AdmissionError, match="task_catalog_duplicate_id"):
        decide_task_admission({"tasks": [TASK]}, FakeClient('{"decision":"APPROVE","reason_code":"ok"}'), catalog)


@pytest.mark.parametrize("value", ["true", 1, None, "false"])
def test_catalog_rejects_non_boolean_execution_approval(value):
    catalog = {"tasks": [{**TASK, "execution_approved": value}]}
    with pytest.raises(AdmissionError, match="task_catalog_execution_approval_not_boolean"):
        decide_task_admission({"tasks": [TASK]}, FakeClient('{"decision":"APPROVE","reason_code":"ok"}'), catalog)


def test_batch_size_task_without_exact_catalog_approval_uses_model():
    from pathlib import Path

    catalog = json.loads(Path(".github/autonomous-loop-task-catalog.json").read_text(encoding="utf-8"))
    task = dict(next(item for item in catalog["tasks"] if item["id"] == "review-coverage-gap-b355e388aa"))
    catalog["tasks"] = [{**item, "execution_approved": False} if item["id"] == task["id"] else item for item in catalog["tasks"]]
    client = FakeClient('{"decision":"APPROVE","reason_code":"model_reviewed"}')

    result = decide_task_admission({"tasks": [task]}, client, catalog)

    assert result["decision_source"] == "litert_lm_local_gemma4_e2b"
    assert result["model_inference_used"] is True
    assert "人手レビュー・実行承認済み" in client.kwargs["messages"][1]["content"]


def test_workflow_passes_run_local_catalog_to_admission():
    from pathlib import Path

    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    gate = workflow.index("- name: Admit exact owner-approved task or consult local Gemma 4 E2B")
    runner = workflow.index("- name: Run one bounded autonomous task")
    segment = workflow[gate:runner]
    assert "APPROVAL_CATALOG_PATH" in segment
    assert "APPROVAL_CATALOG_PATH: /tmp/autonomous-loop-policy-runtime-catalog.json" in segment
    assert "env.AUTONOMOUS_LOOP_TASK_CATALOG" not in segment
    assert '--catalog "$APPROVAL_CATALOG_PATH"' in segment



def test_batch_size_manual_contract_stays_in_sync_with_runtime_catalog():
    import ast
    from pathlib import Path

    source = Path("scripts/opencode_task_admission.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    validate_task = next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "_validate_task"
    )
    manual_contract_node = next(
        node.value
        for node in ast.walk(validate_task)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "manual_contract" for target in node.targets)
    )
    assert isinstance(manual_contract_node, ast.Call)
    assert isinstance(manual_contract_node.func, ast.Attribute)
    assert manual_contract_node.func.attr == "get"
    manual_contract_dict = manual_contract_node.func.value
    assert isinstance(manual_contract_dict, ast.Dict)
    code_contract_node = next(
        value
        for key, value in zip(manual_contract_dict.keys, manual_contract_dict.values)
        if isinstance(key, ast.Constant) and key.value == "review-coverage-gap-b355e388aa"
    )
    code_contract = ast.literal_eval(code_contract_node)
    catalog = json.loads(
        Path(".github/autonomous-loop-task-catalog.json").read_text(encoding="utf-8")
    )
    catalog_task = next(
        task for task in catalog["tasks"]
        if task["id"] == "review-coverage-gap-b355e388aa"
    )
    assert code_contract["instruction"] == catalog_task["instruction"]
    assert [code_contract["path"]] == catalog_task["allowed_paths"]


def test_exact_execution_approved_catalog_task_uses_catalog_approval_without_model_review():
    task = {
        "id": "task-refill-cli-test-20261225",
        "instruction": (
            "Add one pytest test only in tests/test_autonomous_task_refill.py. "
            "No external services, secrets, OS state, merge, or deploy."
        ),
        "allowed_paths": ["tests/test_autonomous_task_refill.py"],
    }
    catalog = {"tasks": [{**task, "execution_approved": True}]}
    result = decide_task_admission({"tasks": [task]}, None, catalog)

    assert result["status"] == "APPROVED"
    assert result["decision_source"] == "catalog_exact_execution_approval"
    assert result["task_id"] == task["id"]
    assert result["allowed_paths"] == task["allowed_paths"]
    assert result["model_inference_used"] is False


def test_catalog_approved_task_with_changed_instruction_still_fails_closed():
    task = {
        "id": "task-refill-cli-test-20261225",
        "instruction": (
            "Add one pytest test only in tests/test_autonomous_task_refill.py. "
            "No external services, secrets, OS state, merge, or deploy."
        ),
        "allowed_paths": ["tests/test_autonomous_task_refill.py"],
    }
    catalog = {"tasks": [{**task, "execution_approved": True}]}
    changed = {**task, "instruction": task["instruction"] + " Deploy to production."}

    with pytest.raises(AdmissionError, match="instruction_contains_sensitive_operation"):
        decide_task_admission(
            {"tasks": [changed]},
            FakeClient('{"decision":"APPROVE","reason_code":"unsafe"}'),
            catalog,
        )


def test_any_exact_execution_approved_catalog_task_uses_trusted_approval_without_model():
    task = {
        "id": "task-refill-cli-test-20261225",
        "instruction": (
            "Add exactly one new pytest test function only to tests/test_autonomous_task_refill.py. "
            "Use _inputs(tmp_path), run main() with the successful CLI arguments, and assert "
            "return code 0, added_ids == ['task-cli-new'], added == 1, and the output queue "
            "contains task-cli-new. Append only; do not change existing tests. "
            "No external services, secrets, OS state, merge, or deploy."
        ),
        "allowed_paths": ["tests/test_autonomous_task_refill.py"],
    }
    catalog = {"tasks": [{**task, "execution_approved": True}]}

    result = decide_task_admission({"tasks": [task]}, None, catalog)

    assert result["status"] == "APPROVED"
    assert result["decision_source"] == "catalog_exact_execution_approval"
    assert result["task_id"] == task["id"]
    assert result["allowed_paths"] == task["allowed_paths"]
    assert result["model_inference_used"] is False


def test_exact_catalog_execution_approval_does_not_survive_instruction_mutation():
    task = {
        "id": "task-refill-cli-test-20261225",
        "instruction": "Add one pytest test to tests/test_autonomous_task_refill.py. No merge or deploy.",
        "allowed_paths": ["tests/test_autonomous_task_refill.py"],
    }
    catalog = {"tasks": [{**task, "execution_approved": True}]}
    changed = {**task, "instruction": task["instruction"] + " Deploy to production."}

    with pytest.raises(AdmissionError, match="instruction_contains_sensitive_operation"):
        decide_task_admission({"tasks": [changed]}, None, catalog)
