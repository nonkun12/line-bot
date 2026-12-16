from __future__ import annotations

import pytest

from scripts.english_core_image_refill import build_refill_plan


def candidate(word):
    return {
        "word": word,
        "pronunciation": "test",
        "core_image": "review this meaning",
        "parts": "source needed",
        "related": [],
        "example": "A source-backed example.",
    }


def test_refill_plan_is_bounded_and_never_authorizes_runtime_mutation():
    candidates = [candidate(word) for word in ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot")]
    plan = build_refill_plan(candidates, set(), limit=4, target=1000)
    assert len(plan["tasks"]) == 4
    assert plan["truncated"] is True
    assert plan["auto_approval"] is False
    assert plan["runtime_lexicon_mutation_authorized"] is False
    assert all(task["status"] == "PENDING_REVIEW" for task in plan["tasks"])
    assert all(task["requires_dictionary_source"] for task in plan["tasks"])


def test_reviewed_words_are_not_refilled_and_candidates_are_deterministic():
    candidates = [candidate("zebra"), candidate("apple"), candidate("mango")]
    a = build_refill_plan(candidates, {"mango"}, limit=4)
    b = build_refill_plan(list(reversed(candidates)), {"mango"}, limit=4)
    assert [x["word"] for x in a["tasks"]] == ["apple", "zebra"]
    assert a["tasks"] == b["tasks"]


def test_duplicate_or_invalid_candidates_are_reported():
    plan = build_refill_plan([candidate("apple"), candidate("apple"), {"word": "../bad"}], set())
    assert plan["duplicate_candidates"] == 1
    assert plan["invalid_candidates"] == 1


@pytest.mark.parametrize("limit", [0, 5, True, 1.5])
def test_refill_plan_rejects_unbounded_or_invalid_limits(limit):
    with pytest.raises(ValueError):
        build_refill_plan([], set(), limit=limit)


def test_refill_plan_reports_gap_without_fabricating_missing_entries():
    plan = build_refill_plan([candidate("apple")], set(), target=1000)
    assert plan["candidate_pool_gap"] == 999
    assert plan["reviewed_gap"] == 1000
    assert len(plan["tasks"]) == 1
    assert plan["tasks"][0]["runtime_lexicon_mutation_authorized"] is False


def test_main_reports_invalid_candidate_json_as_blocked(tmp_path, monkeypatch, capsys):
    import json
    import scripts.english_core_image_refill as refill

    candidates_path = tmp_path / "invalid-candidates.json"
    candidates_path.write_text("{invalid json", encoding="utf-8")
    monkeypatch.setattr(refill, "DEFAULT_CANDIDATES", candidates_path)
    monkeypatch.setattr("sys.argv", ["english_core_image_refill"])

    assert refill.main() == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "BLOCKED"
    assert result["reason_code"] == "catalog_invalid"



def test_main_emits_review_plan_for_valid_candidates(tmp_path, monkeypatch, capsys):
    import json
    import scripts.english_core_image_refill as refill

    candidates_path = tmp_path / "candidates.json"
    candidates_path.write_text(json.dumps([candidate("apple")]), encoding="utf-8")
    monkeypatch.setattr(refill, "DEFAULT_CANDIDATES", candidates_path)
    monkeypatch.setattr("agents.english.core_image._ENTRIES", set())
    monkeypatch.setattr("sys.argv", ["english_core_image_refill", "--limit", "1", "--target", "2"])

    assert refill.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["target_reviewed_words"] == 2
    assert result["pending_review_candidates"] == 1
    assert result["tasks"][0]["word"] == "apple"
    assert result["tasks"][0]["status"] == "PENDING_REVIEW"
    assert result["auto_approval"] is False
    assert result["runtime_lexicon_mutation_authorized"] is False
