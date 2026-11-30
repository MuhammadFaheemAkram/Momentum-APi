"""
FRACTIONAL INDEXING: ordering a list so that a MOVE changes ONE row.

THE PROBLEM WITH sortOrder = 0, 1, 2, 3
---------------------------------------
Both apps store routine items with an integer position (Android's
`sortOrder`, iOS's `order`). Moving "Plan the day" from 4th to 1st means
renumbering EVERY item in between:

    before   0 Make the bed   1 Water   2 Stretch   3 Plan the day
    after    0 Plan the day   1 Make the bed   2 Water   3 Stretch      ← 4 rows changed

Now two phones, offline. The phone moves "Plan the day" to the top (4 rows
change); the tablet moves "Stretch" to the bottom (2 rows change). Both
sync: the rows they both renumbered conflict, and whichever wins, one
person's move is partly undone. The list can even end with two items at
position 1.

THE FIX: A RANK BETWEEN ITS NEIGHBOURS
--------------------------------------
Give each item a string "rank" and order by it. To put an item between two
others, give it a rank that sorts BETWEEN their ranks. Nothing else changes:

    "V" Make the bed   "l" Water   "t" Stretch
    move Stretch to the top: a rank before "V" -> "G"                    ← 1 row changed
    "G" Stretch   "V" Make the bed   "l" Water

Like numbering with decimals: between 1 and 2 there's 1.5, between 1 and
1.5 there's 1.25, forever. Here the "decimals" are base-62 digits
(0-9, A-Z, a-z), which sort in exactly that order as plain ASCII bytes.

Two devices moving DIFFERENT items each change one different row: both
moves survive the sync. (Moving the SAME item twice is a real conflict:
Phase 5 picks the newer version.)

The trade-off: ranks grow when you keep inserting in the same gap (about
one character per ~6 inserts at the same spot). Real apps occasionally
"rebalance" (re-space all ranks in one go). With ~10 items per routine
that never matters here.

The algorithm is the `midpoint` function of the open-source
"fractional-indexing" library (rocicorp, used by Figma-style editors),
without its integer prefix. The apps will port these ~20 lines to Kotlin
and Swift so they can compute ranks OFFLINE; the server checks them.

DATABASE WARNING: compare ranks with COLLATE "C" (byte order). A normal
text collation like en_US sorts "a" before "Z" (it ignores case at first),
which scrambles base-62 order. See app/models/routine.py.
"""

DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
BASE = len(DIGITS)
MAX_RANK_LENGTH = 64


def is_valid_rank(rank: str) -> bool:
    """
    Non-empty, only base-62 digits, and NOT ending in "0".

    Why no trailing "0"? "V" and "V0" are the same fraction (0.V = 0.V0),
    but different strings. There would be no rank strictly between them,
    and the midpoint below could loop forever.
    """
    return (
        0 < len(rank) <= MAX_RANK_LENGTH
        and all(character in DIGITS for character in rank)
        and not rank.endswith("0")
    )


def rank_between(before: str | None, after: str | None) -> str:
    """
    A rank that sorts strictly between `before` and `after`.
        before=None  -> the start of the list
        after=None   -> the end of the list

        rank_between(None, None)  -> "V"    (the first item ever)
        rank_between("V", None)   -> "l"    (append)
        rank_between(None, "V")   -> "G"    (prepend)
        rank_between("V", "W")    -> "VV"   (no digit fits between V and W: go one level deeper)
    """
    if before is not None and not is_valid_rank(before):
        raise ValueError(f"Invalid rank: {before!r}")
    if after is not None and not is_valid_rank(after):
        raise ValueError(f"Invalid rank: {after!r}")
    if before is not None and after is not None and before >= after:
        raise ValueError(f"{before!r} must sort before {after!r}")
    return _midpoint(before or "", after)


def _midpoint(low: str, high: str | None) -> str:
    """Base-62 fractions 0.low and 0.high ("" = 0, None = 1)."""
    if high is not None:
        # Skip the common prefix: between "VAx" and "VAz" is "VA" + between "x" and "z".
        shared = 0
        while shared < len(high) and (low[shared] if shared < len(low) else "0") == high[shared]:
            shared += 1
        if shared > 0:
            return high[:shared] + _midpoint(low[shared:], high[shared:])

    low_digit = DIGITS.index(low[0]) if low else 0
    high_digit = DIGITS.index(high[0]) if high is not None else BASE
    if high_digit - low_digit > 1:
        # Room for a digit in between: take the middle one, rounding a half UP.
        # NOT Python's round(): it rounds halves to EVEN (round(2.5) == 2),
        # while Kotlin's roundToInt, Swift's .rounded() and JavaScript's
        # Math.round give 3. The phones must compute the SAME ranks as the
        # server, so the rounding is spelled out in integer maths.
        return DIGITS[(low_digit + high_digit + 1) // 2]
    # Neighbouring digits (like V and W).
    if high is not None and len(high) > 1:
        # high is longer (e.g. "W5"): its first digit alone ("W") already sorts below it.
        return high[0]
    # Keep low's digit and look for room one level deeper.
    return DIGITS[low_digit] + _midpoint(low[1:], None)


def ranks_for(count: int) -> list[str]:
    """`count` evenly growing ranks for a new list, in order (used by the demo seed)."""
    ranks = []
    previous = None
    for _ in range(count):
        previous = rank_between(previous, None)
        ranks.append(previous)
    return ranks
