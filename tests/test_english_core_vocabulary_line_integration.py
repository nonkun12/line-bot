from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.agents import AgentRequest
import agents.english.node as english_node


@pytest.mark.parametrize(
    ("message", "expected_action"),
    [
        ("単語", "daily"),
        ("クイズ", "quiz"),
        ("復習", "review"),
        ("A", "answer"),
        ("answer B", "answer"),
    ],
)
def test_line_english_vocabulary_actions_use_core_worker(monkeypatch, message, expected_action):
    calls = []

    def fake_worker(user_id, action, answer="", word_selector=None):
        calls.append((user_id, action, answer))
        return SimpleNamespace(text=f"worker:{action}")

    monkeypatch.setattr(english_node, "run_core_vocabulary", fake_worker)
    response = english_node.agent.handle(
        AgentRequest(user_id="learner-1", message=message, channel="line")
    )

    assert response.text == f"worker:{expected_action}"
    assert calls[0][0:2] == ("learner-1", expected_action)
    if expected_action == "answer":
        assert calls[0][2] == message.strip().lower().replace("answer ", "")[:1]


def test_line_english_answer_without_active_quiz_is_safe(monkeypatch):
    def reject_answer(user_id, action, answer=""):
        raise ValueError("active quiz is required")

    monkeypatch.setattr(english_node, "run_core_vocabulary", reject_answer)
    response = english_node.agent.handle(
        AgentRequest(user_id="learner-1", message="A", channel="line")
    )

    assert "先に「クイズ」" in response.text
    assert response.metadata["mode"] == "quiz_answer"
