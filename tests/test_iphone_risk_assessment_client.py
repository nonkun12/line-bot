from types import SimpleNamespace

import pytest

from core.iphone_risk_assessment import IPhoneRiskAssessmentError, diff_sha256
from core.iphone_risk_assessment_client import assess_change_with_iphone

TASK = "risk-task-002"
BASE = "b" * 40
DIFF = "diff --git a/service.py b/service.py\n+return safe\n"


def _reply(**overrides):
    import json

    value = {
        "schema_version": 1,
        "task_id": TASK,
        "base_sha": BASE,
        "diff_sha256": diff_sha256(DIFF),
        "risk": "MEDIUM",
        "verdict": "REVIEW_REQUIRED",
        "findings": ["Manual review of behavior is still needed."],
        "missing_evidence": [],
        "rationale": "Static diff review only.",
    }
    value.update(overrides)
    return json.dumps(value)


class FakeClient:
    model = "qwen3-4b"

    def __init__(self, content=None, error=None):
        self.content = content
        self.error = error
        self.calls = []

        def create(**kwargs):
            self.calls.append(kwargs)
            if self.error:
                raise self.error
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=self.content))]
            )

        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=create)
        )


def test_sends_exact_diff_to_iphone_and_returns_bound_advisory():
    client = FakeClient(_reply())
    result = assess_change_with_iphone(
        client=client, task_id=TASK, base_sha=BASE, diff=DIFF,
        acceptance_criteria="Existing tests must pass.",
    )
    assert len(client.calls) == 1
    sent = client.calls[0]["messages"][1]["content"]
    assert DIFF in sent
    assert diff_sha256(DIFF) in sent
    assert result["task_id"] == TASK
    assert result["risk"] == "MEDIUM"
    assert result["authorizes_merge"] is False
    assert result["control_tower_recommendation"] == "HUMAN_REVIEW_REQUIRED"


def test_missing_iphone_client_fails_closed():
    with pytest.raises(IPhoneRiskAssessmentError, match="iphone_model_unavailable"):
        assess_change_with_iphone(
            client=None, task_id=TASK, base_sha=BASE, diff=DIFF
        )


def test_transport_failure_fails_closed_without_leaking_exception():
    client = FakeClient(error=RuntimeError("secret endpoint and token"))
    with pytest.raises(IPhoneRiskAssessmentError, match="iphone_assessment_request_failed:RuntimeError") as exc:
        assess_change_with_iphone(
            client=client, task_id=TASK, base_sha=BASE, diff=DIFF
        )
    assert "secret" not in str(exc.value)


def test_invalid_or_mismatched_model_reply_is_rejected():
    client = FakeClient(_reply(task_id="another-task"))
    with pytest.raises(IPhoneRiskAssessmentError, match="task_id_mismatch"):
        assess_change_with_iphone(
            client=client, task_id=TASK, base_sha=BASE, diff=DIFF
        )
