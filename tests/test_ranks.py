"""
Fractional ranks (app/domain/ranks.py): pure Python, plus a Hypothesis
property ("whatever you insert wherever, the order holds").
"""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.domain.ranks import is_valid_rank, rank_between, ranks_for


# The Android and iOS ports must produce EXACTLY these (a shared test vector).
@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (None, None, "V"),
        ("V", None, "l"),  # (31 + 62 + 1) // 2 = 47 -> "l": a half rounds UP
        (None, "V", "G"),
        ("V", "l", "d"),
        ("V", "W", "VV"),  # no digit between V and W: one level deeper
        ("V", "W5", "W"),  # "W" < "W5", and "V" < "W"
        ("z", None, "zV"),
        ("VV", "VW", "VVV"),
        ("1", "2", "1V"),
    ],
)
def test_known_ranks(before, after, expected):
    assert rank_between(before, after) == expected


def test_a_new_list():
    assert ranks_for(5) == ["V", "l", "t", "x", "z"]


def test_invalid_ranks():
    assert not is_valid_rank("")
    assert not is_valid_rank("V0")  # trailing zero: "V" and "V0" are the same fraction
    assert not is_valid_rank("V-1")
    assert not is_valid_rank("x" * 65)
    with pytest.raises(ValueError):
        rank_between("l", "V")  # wrong order
    with pytest.raises(ValueError):
        rank_between("V", "V")  # nothing fits between equal ranks


@settings(max_examples=200)
@given(st.lists(st.integers(min_value=0, max_value=10_000), min_size=1, max_size=80))
def test_any_sequence_of_inserts_keeps_the_order(positions):
    """
    Insert at random places, many times: every new rank lands strictly
    between its neighbours, stays valid, and the list stays sorted.
    """
    ranks: list[str] = []
    for position in positions:
        index = position % (len(ranks) + 1)
        before = ranks[index - 1] if index > 0 else None
        after = ranks[index] if index < len(ranks) else None
        new = rank_between(before, after)
        assert is_valid_rank(new)
        assert before is None or before < new
        assert after is None or new < after
        ranks.insert(index, new)
    assert ranks == sorted(ranks)
