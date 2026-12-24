from __future__ import annotations

import pytest

from scripts.l1_pytest_stability import shuffled_repeated_items


def test_stability_order_is_reproducible_for_same_seed():
    items = ["test_a", "test_b", "test_c", "test_d"]
    assert shuffled_repeated_items(items, 101, 2) == shuffled_repeated_items(items, 101, 2)


def test_stability_order_repeats_entire_suite_in_same_process():
    items = ["test_a", "test_b", "test_c"]
    ordered = shuffled_repeated_items(items, 202, 3)
    assert len(ordered) == len(items) * 3
    assert set(ordered) == set(items)
    assert ordered[:3] != []


@pytest.mark.parametrize("seed,repeat_count", [(-1, 2), (1, 1), (1, 6), (True, 2)])
def test_stability_configuration_rejects_invalid_values(seed, repeat_count):
    with pytest.raises(ValueError):
        shuffled_repeated_items(["test_a"], seed, repeat_count)


def test_stability_shuffle_does_not_mutate_collected_items():
    items = ["test_a", "test_b", "test_c"]
    original = list(items)
    shuffled_repeated_items(items, 303, 2)
    assert items == original
