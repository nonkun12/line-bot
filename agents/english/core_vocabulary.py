"""Bounded, free-only worker for reviewed English core-vocabulary learning.

This is an orchestration boundary only: it reuses the existing local lexicon,
rotation history, and quiz state. It never generates dictionary entries or calls
external services.
"""
from __future__ import annotations

from dataclasses import dataclass

from agents.english.core_image import _ENTRIES
from agents.english.quiz_state import (
    create_quiz,
    grade_pending_quiz,
    select_daily_words,
)

SIDE_ID = "side_5_english_core_vocabulary"
TARGET_WORDS = 1000
MAX_USER_ID_CHARS = 200
ACTIONS = frozenset({"daily", "review", "quiz", "answer"})


@dataclass(frozen=True)
class CoreVocabularyResult:
    side_id: str
    action: str
    status: str
    text: str
    registered_word_count: int
    independently_verified_word_count: int
    target_word_count: int


def _learner_id(user_id: str) -> str:
    value = str(user_id or "").strip()
    if not value:
        raise ValueError("a non-empty learner id is required")
    if len(value) > MAX_USER_ID_CHARS:
        raise ValueError("learner id exceeds 200 characters")
    return value


def run_core_vocabulary(
    user_id: str,
    action: str,
    answer: str = "",
    word_selector=None,
) -> CoreVocabularyResult:
    """Execute one bounded learner action using reviewed local data only."""
    learner = _learner_id(user_id)
    selected_action = str(action or "").strip().lower()
    if selected_action not in ACTIONS:
        raise ValueError("unsupported vocabulary action")

    selector = word_selector or select_daily_words
    if selected_action == "quiz":
        # Use the same per-learner rotation history populated by daily/review.
        message = create_quiz(learner)
    elif selected_action == "answer":
        message = grade_pending_quiz(learner, answer)
        if message is None:
            raise ValueError("answer must be A, B, or C and an active quiz is required")
    elif selected_action in {"daily", "review"}:
        selected = selector(learner, 3)
        if selected_action == "daily":
            lines = ["📘 今日の英単語コアイメージ（確認済みローカル辞書）", ""]
            for word, core_image, example in selected:
                lines.extend((f"• {word}", f"  コアイメージ: {core_image}", f"  例: {example}"))
            lines.extend(("", "クイズを始めるには「クイズ」と送ってください。"))
            message = "\n".join(lines) if selected else "現在、登録済みの確認済み単語がありません。"
        else:
            words = " / ".join(word for word, _, _ in selected)
            first_word = selected[0][0] if selected else "英単語"
            message = (
                "🔁 英語復習モードです。\n\n"
                f"今回の復習語: {words}\n"
                f"まず「{first_word}」を使って英文を1つ作ってください。"
            )

    return CoreVocabularyResult(
        side_id=SIDE_ID,
        action=selected_action,
        status="READY" if _ENTRIES else "BLOCKED",
        text=message,
        registered_word_count=len(_ENTRIES),
        # No independently reviewed attestations are currently registered.
        independently_verified_word_count=0,
        target_word_count=TARGET_WORDS,
    )
