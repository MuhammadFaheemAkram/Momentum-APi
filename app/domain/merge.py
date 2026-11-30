"""
THE THREE-WAY MERGE (Phase 5): how two devices' offline edits of one row
are combined. Pure Python, no database: the rules are easy to test alone
(tests/test_merge.py), and POST /sync/push (app/services/push_service.py)
calls them.

THREE VERSIONS OF EACH FIELD, LIKE GIT
--------------------------------------
    base    the value the phone had BEFORE its edit (what it last synced)
    mine    the value the phone set offline
    theirs  the value on the server NOW (maybe changed by the tablet meanwhile)

For every field the phone sent, first WHO changed it (compared with base):

    mine == base                the phone didn't really change it (sent it
                                along, e.g. a whole check-in): keep theirs,
                                no conflict
    theirs == base              only the phone changed it: take MINE
    otherwise                   BOTH changed it: the entity's RESOLVER
                                decides (default: keep theirs = the first
                                device to sync wins). Both set the SAME
                                value: no conflict.

No base (the phone created the row) = both count as changed.

WHY "WHO CHANGED IT" COMES BEFORE "ARE THEY EQUAL"
--------------------------------------------------
The first version of this function started with "mine == theirs: nothing
to decide". Fine for a title, wrong for a COUNTER: phone 2 -> 4 (+2) and
tablet 2 -> 4 (+2) are equal VALUES but two separate increments; the total
must be 6. This showed up while writing the convergence harness's
property "final count == the sum of every increment"
(tests/test_convergence.py), which catches it when the shortcut is put back. So equality is now left to the resolver: keep_theirs
returns the (equal) value, add_increments adds.

Fields the phone did NOT change are never sent, so they can never
overwrite the tablet's edits. That is "field-level merge" (decision 4 of the
roadmap): the phone renames a habit, the tablet recolours it, both survive.

WHY BASE VALUES AND NOT A baseVersion?
--------------------------------------
The roadmap sketched `baseVersion` ("my edit started from version 41").
That's enough to know THAT the row changed since, but not WHICH fields
changed (the server keeps only the latest row, not its history). And it
breaks on the most ordinary case: the phone renames a habit offline twice
("Walk" -> "Run" -> "Sprint"). Both mutations say "from version 41"; after
the first is applied the habit is at 42, so the second looks like a
conflict with... the phone's own first edit. With base VALUES the second
says "Run -> Sprint", the server has "Run", so it's simply applied.

THE RESOLVERS (what happens when BOTH changed a field)
------------------------------------------------------
    keep_theirs         the default: the first device to sync wins; the
                        second gets status CONFLICT and the server's value
    done_beats_skip     check-ins: DONE wins over SKIPPED (a done is a real
                        fact; a skip only means "not today"); the count is
                        the larger one; the note is theirs
    add_increments      counters (manual goal progress): both devices'
                        increments are kept: theirs + (mine - base).
                        Phone 2 -> 3 (+1), tablet 2 -> 4 (+2): 5, not 3 or 4.

No resolver ever looks at a phone's clock: "who edited last" by wall-clock
time can't be trusted (a phone set to 2030 would win every conflict). The
order the SERVER receives the changes decides.

Kotlin: the resolvers are plain functions passed around, like a
`(field: String, theirs: Any?, mine: Any?, base: Any?) -> Any?` lambda.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

# A resolver: (field name, theirs, mine, base or MISSING) -> the merged value.
Resolver = Callable[[str, Any, Any, Any], Any]


class _Missing:
    """'The phone sent no base for this field' (different from a base of null)."""

    def __repr__(self) -> str:
        return "MISSING"


MISSING = _Missing()


class Outcome(StrEnum):
    MINE = "MINE"  # the stored value is exactly what the phone sent
    COMBINED = "COMBINED"  # a mix of both (added increments): nothing lost, but not exactly mine
    THEIRS = "THEIRS"  # the phone's value was dropped: the server kept its own


@dataclass
class MergeResult:
    values: dict[str, Any]  # theirs, with the merged fields applied: the row as it should be stored
    outcomes: dict[str, Outcome] = field(default_factory=dict)  # one per field the phone really changed

    @property
    def conflicts(self) -> list[str]:
        """The fields where the phone's value was dropped, sorted (stable answers)."""
        return sorted(name for name, outcome in self.outcomes.items() if outcome == Outcome.THEIRS)

    @property
    def combined(self) -> bool:
        return Outcome.COMBINED in self.outcomes.values()


def three_way(theirs: dict, mine: dict, base: dict | None, resolve: Resolver) -> MergeResult:
    """
    Merge the phone's changed fields (`mine`) into the server's row (`theirs`).

    `base` holds the phone's values BEFORE its edit, for the fields in
    `mine`. None = "I had no copy" (the phone created the row): every field
    then counts as changed, and any difference from theirs is a conflict.
    """
    values = dict(theirs)
    result = MergeResult(values=values)
    for name, my_value in mine.items():
        their_value = theirs.get(name)
        base_value = MISSING if base is None else base.get(name, MISSING)
        changed_by_me = base_value is MISSING or my_value != base_value
        changed_by_them = base_value is MISSING or their_value != base_value

        if not changed_by_me:
            continue  # sent along unchanged: theirs stays, and it's not a conflict
        if not changed_by_them:
            values[name] = my_value  # only the phone changed it
            result.outcomes[name] = Outcome.MINE
            continue

        # Both changed it (maybe to the same value): the entity's rule decides.
        merged = resolve(name, their_value, my_value, base_value)
        values[name] = merged
        if merged == my_value:
            result.outcomes[name] = Outcome.MINE
        elif merged == their_value:
            result.outcomes[name] = Outcome.THEIRS
        else:
            result.outcomes[name] = Outcome.COMBINED
    return result


# ------------------------------------------------------------------ resolvers


def keep_theirs(name: str, theirs: Any, mine: Any, base: Any) -> Any:
    """The default: the first device to sync wins."""
    return theirs


def done_beats_skip(name: str, theirs: Any, mine: Any, base: Any) -> Any:
    """
    Check-ins (status, count, note). Two devices recorded the same day:
      status  DONE if either said DONE ("done beats a stale skip")
      count   the larger count (both saw the same glasses of water; never 0 over a real count)
      note    a written note beats an empty one; two different notes: theirs
    """
    if name == "status":
        return "DONE" if "DONE" in (theirs, mine) else theirs
    if name == "count":
        return max(theirs or 0, mine or 0)
    if name == "note":
        return theirs or mine
    return theirs


def add_increments(name: str, theirs: Any, mine: Any, base: Any) -> Any:
    """
    Counters: keep BOTH devices' increments. theirs + (mine - base).
    No base (both devices created the window's count offline) = from 0.
    Never below 0 (two devices both lowering a count by more than it had).
    """
    if name != "count":
        return theirs
    start = 0 if base is MISSING or base is None else base
    return max(0, theirs + (mine - start))
