from core.control_tower_status import (
    build_control_tower_status_reply,
    is_control_tower_status_command,
)


def test_recognizes_explicit_status_commands_only():
    assert is_control_tower_status_command("統括AI 状況確認")
    assert is_control_tower_status_command("統括AIの状況確認")
    assert is_control_tower_status_command("統括AI ステータス")
    assert is_control_tower_status_command("  分散Loop   状況確認 ")
    assert is_control_tower_status_command("分散ループ 状況確認")
    assert not is_control_tower_status_command("こんにちは")
    assert not is_control_tower_status_command("統括AIを強化して")


def test_reports_v3_scheduler_child_loop_and_recovery_separately(monkeypatch):
    monkeypatch.setenv("AUTO_APPLY_PATCH", "false")
    monkeypatch.setenv("AUTO_DEPLOY", "false")
    seen = []

    def fake_get_json(url, *, token=""):
        seen.append(url)
        if "distributed-loop-v3-30m-scheduler.yml/runs" in url:
            return {"workflow_runs": [{
                "id": 101,
                "status": "completed",
                "conclusion": "success",
                "run_number": 42,
                "name": "Distributed Loop v3 Scheduler",
                "created_at": "2026-12-14T00:00:00Z",
                "head_sha": "1234567890abcdef",
                "html_url": "https://github.com/nonkun12/line-bot/actions/runs/101",
            }]}
        if "distributed-autonomous-loop.yml/runs" in url:
            return {"workflow_runs": [{
                "id": 102,
                "status": "completed",
                "conclusion": "failure",
                "run_number": 43,
                "name": "Distributed Autonomous Development Loop",
                "created_at": "2026-12-14T00:05:00Z",
                "head_sha": "abcdef1234567890",
                "html_url": "https://github.com/nonkun12/line-bot/actions/runs/102",
            }]}
        if "distributed-loop-auto-recovery.yml/runs" in url:
            return {"workflow_runs": []}
        raise AssertionError(f"unexpected workflow URL: {url}")

    reply = build_control_tower_status_reply(
        "nonkun12/line-bot", "test-token", get_json=fake_get_json
    )
    assert len(seen) == 3
    assert all("?branch=main&per_page=1" in url for url in seen)
    assert "30分Scheduler: WORKFLOW_SUCCESS" in reply
    assert "開発Loop: FAIL（failure）" in reply
    assert "Recovery AI: UNKNOWN" in reply
    assert "REA／タスク単位のPASS: この概要APIだけでは未確認" in reply
    assert "自動パッチ適用: 無効" in reply
    assert "自動デプロイ: 無効" in reply
    assert "実行・承認・HOLD解除・マージ・デプロイは行いません" in reply


def test_api_failure_is_not_reported_as_success():
    def fail(_url, *, token=""):
        raise RuntimeError("network down")

    reply = build_control_tower_status_reply("nonkun12/line-bot", get_json=fail)
    assert reply.count("UNKNOWN") == 3
    assert "WORKFLOW_SUCCESS" not in reply
    assert "実行・承認・HOLD解除・マージ・デプロイは行いません" in reply


def test_missing_repository_fails_closed():
    reply = build_control_tower_status_reply("")
    assert "状態取得不可" in reply
    assert "成功・正常とは判定しません" in reply


def test_workflow_success_is_not_task_pass(monkeypatch):
    monkeypatch.setenv("AUTO_APPLY_PATCH", "false")
    monkeypatch.setenv("AUTO_DEPLOY", "false")

    def fake_get_json(url, *, token=""):
        return {"workflow_runs": [{
            "id": 103,
            "status": "completed",
            "conclusion": "success",
            "run_number": 44,
            "name": "workflow",
            "created_at": "2026-12-14T00:00:00Z",
            "head_sha": "abcdef1234567890",
            "html_url": "https://github.com/nonkun12/line-bot/actions/runs/103",
        }]}

    reply = build_control_tower_status_reply("nonkun12/line-bot", get_json=fake_get_json)
    assert reply.count("WORKFLOW_SUCCESS（タスクPASSは未確認）") == 3
    assert "REA／タスク単位のPASS: この概要APIだけでは未確認" in reply
    assert "GitHub Loop Control Tower" in reply
