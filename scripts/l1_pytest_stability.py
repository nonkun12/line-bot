"""Dependency-free deterministic pytest order shuffling and in-process repetition.

Enabled only when L1_RANDOM_SEED and L1_REPEAT_COUNT are both present.
"""
from __future__ import annotations

import os
import random
from typing import Any


def shuffled_repeated_items(items: list[Any], seed: int, repeat_count: int) -> list[Any]:
    if type(seed) is not int or seed < 0:
        raise ValueError("seed_must_be_nonnegative_integer")
    if type(repeat_count) is not int or not 2 <= repeat_count <= 5:
        raise ValueError("repeat_count_must_be_2_to_5")
    result: list[Any] = []
    for round_index in range(repeat_count):
        round_items = list(items)
        random.Random(seed + round_index).shuffle(round_items)
        result.extend(round_items)
    return result


def pytest_collection_modifyitems(session: Any, config: Any, items: list[Any]) -> None:
    seed_value = os.environ.get("L1_RANDOM_SEED")
    repeat_value = os.environ.get("L1_REPEAT_COUNT")
    if seed_value is None and repeat_value is None:
        return
    if seed_value is None or repeat_value is None:
        raise RuntimeError("both_L1_RANDOM_SEED_and_L1_REPEAT_COUNT_are_required")
    try:
        seed = int(seed_value)
        repeat_count = int(repeat_value)
    except ValueError as exc:
        raise RuntimeError("invalid_L1_stability_configuration") from exc
    items[:] = shuffled_repeated_items(items, seed, repeat_count)


def pytest_report_header(config: Any) -> str | None:
    seed = os.environ.get("L1_RANDOM_SEED")
    repeat_count = os.environ.get("L1_REPEAT_COUNT")
    if seed is None and repeat_count is None:
        return None
    return f"L1 stability: seed={seed}, repeat_count={repeat_count}"
