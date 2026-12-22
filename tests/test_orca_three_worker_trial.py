import json

import pytest

from scripts import orca_three_worker_trial as trial


def test_run_post_execution_pipeline_runs_stages_in_order(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime.json"
    runtime.write_text(json.dumps({"status": "FINISHED_WITH_ISOLATED_RESULTS"}), encoding="utf-8")
    catalog_dir = tmp_path / ".github"
    catalog_dir.mkdir()
    (catalog_dir / "autonomous-loop-task-catalog.json").write_text(
        json.dumps({"tasks": []}), encoding="utf-8"
    )
    calls = []

    def build_plan(**kwargs):
        calls.append(("plan", kwargs["source_run_id"], kwargs["base_sha"]))
        return {"status": "PLAN", "execution_authorized": False}

    def publish(plan, *, repo_root):
        calls.append(("publish", plan["status"], repo_root))
        return {"status": "PUBLISHED", "candidates": []}

    def finalize(**kwargs):
        calls.append(("finalize", kwargs["run_id"], kwargs["token"]))
        return {
            "status": "THREE_TASKS_VERIFIED_PENDING_HUMAN_REVIEW",
            "results": [{}, {}, {}],
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "recovery_ai_resume_authorized": False,
            "merge_deploy_authorized": False,
        }

    monkeypatch.setattr(trial, "build_candidate_plan_from_runtime", build_plan)
    monkeypatch.setattr(trial, "publish_candidate_commits", publish)
    monkeypatch.setattr(trial, "finalize_three_worker_candidates", finalize)

    result = trial.run_post_execution_pipeline(
        runtime_path=str(runtime),
        plan_path=str(tmp_path / "plan.json"),
        published_path=str(tmp_path / "published.json"),
        recovery_state_path=str(tmp_path / "recovery.json"),
        final_path=str(tmp_path / "final.json"),
        repo_root=str(tmp_path),
        run_id="123",
        base_sha="a" * 40,
        token="test-token",
    )

    assert [row[0] for row in calls] == ["plan", "publish", "finalize"]
    assert result["execution_authorized"] is False
    assert json.loads((tmp_path / "plan.json").read_text())["status"] == "PLAN"
    assert json.loads((tmp_path / "published.json").read_text())["status"] == "PUBLISHED"


def test_pipeline_stops_if_candidate_publication_fails(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime.json"
    runtime.write_text("{}", encoding="utf-8")
    catalog_dir = tmp_path / ".github"
    catalog_dir.mkdir()
    (catalog_dir / "autonomous-loop-task-catalog.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        trial, "build_candidate_plan_from_runtime",
        lambda **kwargs: {"status": "PLAN"},
    )

    def fail_publish(*args, **kwargs):
        raise RuntimeError("publication blocked")

    monkeypatch.setattr(trial, "publish_candidate_commits", fail_publish)
    finalized = []
    monkeypatch.setattr(
        trial, "finalize_three_worker_candidates",
        lambda **kwargs: finalized.append(True),
    )

    with pytest.raises(RuntimeError, match="publication blocked"):
        trial.run_post_execution_pipeline(
            runtime_path=str(runtime),
            plan_path=str(tmp_path / "plan.json"),
            published_path=str(tmp_path / "published.json"),
            recovery_state_path=str(tmp_path / "recovery.json"),
            final_path=str(tmp_path / "final.json"),
            repo_root=str(tmp_path),
            run_id="123",
            base_sha="b" * 40,
            token="test-token",
        )

    assert finalized == []
