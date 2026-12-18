from __future__ import annotations

import json

import scripts.orca_multi_lease_preflight as preflight


def _env(tmp_path):
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    return {
        "GITHUB_TOKEN": "test-token",
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_RUN_ID": "123",
        "GITHUB_ACTOR": "owner",
        "GITHUB_SHA": "a" * 40,
        "ORCA_APPROVAL_PUBLIC_KEYS_JSON": '{"key":"public"}',
        "AUTONOMOUS_LOOP_TASK_CATALOG": str(catalog),
    }


def test_preflight_validates_three_signed_tasks_without_persisting_leases(monkeypatch, tmp_path):
    state = {
        "revision": 7,
        "global_hold": False,
        "emergency_stop": False,
        "tasks": [{"task_id": "a"}, {"task_id": "b"}, {"task_id": "c"}],
    }

    class ReadOnlyStore:
        def __init__(self, **kwargs):
            pass

        def load(self):
            return "b" * 40, state

    def fake_claim_batch(loaded, **kwargs):
        assert loaded is state
        assert len(kwargs["workers"]) == 3
        assert kwargs["max_claims"] == 3
        assert kwargs["approval_verifier"] is not None
        assert kwargs["task_validator"] is not None
        return {"revision": 8}, [{"task_id": "a"}, {"task_id": "b"}, {"task_id": "c"}]

    monkeypatch.setattr(preflight, "GitHubMultiLeaseStateStore", ReadOnlyStore)
    monkeypatch.setattr(preflight, "require_protected_branch", lambda **kwargs: None)
    monkeypatch.setattr(preflight, "build_ed25519_verifier", lambda keys: object())
    monkeypatch.setattr(preflight, "claim_batch", fake_claim_batch)
    monkeypatch.setattr(preflight, "resolve_claimed_instruction", lambda *a, **k: ("instruction", ["tests/"]))

    result = preflight.run_preflight(_env(tmp_path))

    assert result["status"] == "PREFLIGHT_READY"
    assert result["queued_and_verified"] == 3
    assert result["leases_committed"] is False
    assert state["revision"] == 7


def test_preflight_rejects_incomplete_queue_without_claiming(monkeypatch, tmp_path):
    state = {"revision": 0, "global_hold": False, "emergency_stop": False, "tasks": []}

    class ReadOnlyStore:
        def __init__(self, **kwargs):
            pass

        def load(self):
            return "b" * 40, state

    def reject_queue(*args, **kwargs):
        raise ValueError("queue_empty")

    monkeypatch.setattr(preflight, "GitHubMultiLeaseStateStore", ReadOnlyStore)
    monkeypatch.setattr(preflight, "require_protected_branch", lambda **kwargs: None)
    monkeypatch.setattr(preflight, "build_ed25519_verifier", lambda keys: object())
    monkeypatch.setattr(preflight, "claim_batch", reject_queue)

    try:
        preflight.run_preflight(_env(tmp_path))
    except ValueError as exc:
        assert str(exc) == "queue_empty"
    else:
        raise AssertionError("incomplete queue must be rejected")


def test_main_sanitizes_expected_value_error(monkeypatch, capsys):
    monkeypatch.setattr(preflight, "run_preflight", lambda: (_ for _ in ()).throw(ValueError("queue_empty")))
    assert preflight.main() == 80
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "BLOCKED"
    assert output["reason_code"] == "queue_empty"
    assert output["workers_started"] is False
