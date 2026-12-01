from __future__ import annotations

import pytest


def test_worker_rejects_missing_or_overlong_learner_ids():
    from agents.english.core_vocabulary import run_core_vocabulary

    with pytest.raises(ValueError, match="non-empty learner id"):
        run_core_vocabulary("", "daily")
    with pytest.raises(ValueError, match="exceeds 200"):
        run_core_vocabulary("x" * 201, "daily")


def test_worker_rejects_unknown_actions():
    from agents.english.core_vocabulary import run_core_vocabulary

    with pytest.raises(ValueError, match="unsupported vocabulary action"):
        run_core_vocabulary("learner-1", "invent")


def test_worker_daily_uses_only_injected_reviewed_entries():
    from agents.english.core_vocabulary import run_core_vocabulary

    selected = [("anchor", "固定するイメージ", "Anchor the rope.")]
    result = run_core_vocabulary(
        "learner-1", "daily", word_selector=lambda user_id, limit: selected
    )

    assert result.status == "READY"
    assert result.action == "daily"
    assert result.registered_word_count > 0
    assert result.independently_verified_word_count == 0
    assert result.target_word_count == 1000
    assert "anchor" in result.text
    assert "固定するイメージ" in result.text
