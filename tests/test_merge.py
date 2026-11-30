"""
Phase 5: the three-way merge rules (app/domain/merge.py), with no database.
The first tests are examples; the last ones are Hypothesis PROPERTIES that
must hold for any values.
"""

from hypothesis import given
from hypothesis import strategies as st

from app.domain.merge import MISSING, Outcome, add_increments, done_beats_skip, keep_theirs, three_way

HABIT = {"title": "Walk", "color": "#4CAF50", "icon": "walk"}


def test_only_i_changed_it_so_mine_is_taken():
    result = three_way(HABIT, mine={"title": "Run"}, base={"title": "Walk"}, resolve=keep_theirs)

    assert result.values == {"title": "Run", "color": "#4CAF50", "icon": "walk"}
    assert result.outcomes == {"title": Outcome.MINE}
    assert result.conflicts == []


def test_different_fields_on_two_devices_both_survive():
    """The tablet recoloured it (theirs); the phone renamed it (mine). Field-level merge keeps both."""
    theirs = HABIT | {"color": "#FF5722"}

    result = three_way(theirs, mine={"title": "Run"}, base={"title": "Walk"}, resolve=keep_theirs)

    assert result.values == {"title": "Run", "color": "#FF5722", "icon": "walk"}
    assert result.conflicts == []


def test_the_same_field_on_two_devices_keeps_theirs_by_default():
    theirs = HABIT | {"title": "Jog"}

    result = three_way(theirs, mine={"title": "Run"}, base={"title": "Walk"}, resolve=keep_theirs)

    assert result.values["title"] == "Jog"  # the first device to sync wins
    assert result.conflicts == ["title"]


def test_two_offline_edits_in_a_row_never_conflict_with_each_other():
    """
    The case that rules out a single baseVersion: Walk -> Run -> Sprint on ONE
    phone. After the first is applied, the second's base ("Run") is what the
    server has, so it's applied too.
    """
    first = three_way(HABIT, mine={"title": "Run"}, base={"title": "Walk"}, resolve=keep_theirs)
    second = three_way(first.values, mine={"title": "Sprint"}, base={"title": "Run"}, resolve=keep_theirs)

    assert second.values["title"] == "Sprint"
    assert second.conflicts == []


def test_both_devices_made_the_same_change():
    theirs = HABIT | {"title": "Run"}

    result = three_way(theirs, mine={"title": "Run"}, base={"title": "Walk"}, resolve=keep_theirs)

    assert (result.values["title"], result.conflicts) == ("Run", [])


def test_no_base_means_i_created_it_so_any_difference_is_a_conflict():
    theirs = {"status": "SKIPPED", "count": 0, "note": "flight"}

    result = three_way(theirs, mine={"status": "SKIPPED", "count": 0, "note": "jet lag"}, base=None, resolve=keep_theirs)

    assert result.values["note"] == "flight"
    assert result.conflicts == ["note"]


# ------------------------------------------------------------------ resolvers


def test_done_beats_a_concurrent_skip_in_both_orders():
    done = {"status": "DONE", "count": 1, "note": ""}
    skip = {"status": "SKIPPED", "count": 0, "note": ""}

    skip_synced_first = three_way(skip, mine=done, base=None, resolve=done_beats_skip)
    done_synced_first = three_way(done, mine=skip, base=None, resolve=done_beats_skip)

    assert skip_synced_first.values == done == done_synced_first.values
    assert skip_synced_first.conflicts == []  # my DONE won
    assert done_synced_first.conflicts == ["count", "status"]  # my SKIP lost


def test_an_intended_change_from_done_to_skipped_is_not_a_conflict():
    """The phone SAW the done (base) and changed its mind: that's an edit, not a stale skip."""
    done = {"status": "DONE", "count": 1, "note": ""}

    result = three_way(done, mine={"status": "SKIPPED", "count": 0}, base={"status": "DONE", "count": 1}, resolve=done_beats_skip)

    assert result.values["status"] == "SKIPPED"


def test_two_counts_keep_the_larger():
    assert done_beats_skip("count", 3, 5, MISSING) == 5
    assert done_beats_skip("count", 5, 3, MISSING) == 5


def test_counter_increments_from_two_devices_add_up():
    """Base 2. The tablet synced 4 (+2); the phone has 3 (+1). Both increments count: 5."""
    result = three_way({"count": 4}, mine={"count": 3}, base={"count": 2}, resolve=add_increments)

    assert result.values == {"count": 5}
    assert result.outcomes == {"count": Outcome.COMBINED}
    assert result.combined and result.conflicts == []


def test_two_equal_increments_still_add_up():
    """
    Phone 2 -> 4 and tablet 2 -> 4: equal VALUES, but two increments of +2.
    The first version of three_way() said "equal: nothing to decide" and
    ended at 4 (app/domain/merge.py, "why who-changed-it comes first").
    """
    result = three_way({"count": 4}, mine={"count": 4}, base={"count": 2}, resolve=add_increments)

    assert result.values == {"count": 6}


def test_a_field_sent_unchanged_is_not_a_conflict():
    """Check-ins are sent whole: only the note changed here; the tablet's DONE stays, quietly."""
    theirs = {"status": "DONE", "count": 2, "note": ""}
    seen = {"status": "SKIPPED", "count": 0, "note": ""}

    result = three_way(theirs, mine=seen | {"note": "rain"}, base=seen, resolve=done_beats_skip)

    assert result.values == {"status": "DONE", "count": 2, "note": "rain"}
    assert result.conflicts == []


def test_a_written_note_beats_an_empty_one():
    assert done_beats_skip("note", "", "with lemon", MISSING) == "with lemon"
    assert done_beats_skip("note", "first", "second", MISSING) == "first"


def test_counters_created_on_two_devices_start_from_zero_and_never_go_negative():
    assert add_increments("count", 2, 3, MISSING) == 5
    assert add_increments("count", 1, 0, 5) == 0  # both lowered it by more than it had


# ------------------------------------------------------------------ properties

values = st.one_of(st.none(), st.integers(-3, 3), st.sampled_from(["a", "b", "c"]))
rows = st.dictionaries(st.sampled_from(["f1", "f2", "f3"]), values, min_size=3)


@given(rows, rows)
def test_when_nobody_else_changed_anything_mine_always_wins(theirs, mine):
    """base == theirs for every field = the server still has what I saw: my edit applies exactly."""
    base = {name: theirs[name] for name in mine}

    result = three_way(theirs, mine, base, keep_theirs)

    assert result.values == theirs | mine
    assert result.conflicts == []


@given(rows, rows, rows)
def test_fields_i_did_not_send_are_never_touched(theirs, mine, base):
    sent = {name: mine[name] for name in ("f1",)}

    result = three_way(theirs, sent, base, keep_theirs)

    assert result.values["f2"] == theirs["f2"] and result.values["f3"] == theirs["f3"]


@given(rows, rows, rows)
def test_merging_twice_changes_nothing_more(theirs, mine, base):
    """Applying the same mutation again (if it ever slipped through) is harmless with keep_theirs."""
    once = three_way(theirs, mine, base, keep_theirs).values
    twice = three_way(once, mine, base, keep_theirs).values

    assert twice == once
