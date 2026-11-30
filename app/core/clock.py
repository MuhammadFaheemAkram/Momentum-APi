"""
THE CLOCK: the only place the server asks "what time is it?".

Every "today" in Momentum depends on the current moment AND the user's time
zone. Tests must be able to say "it is 23:30 in Karachi on 30 November", so
nothing calls datetime.now() directly: everything calls clock.utc_now(), and
the tests replace it (monkeypatch). Evently's rate limiter taught us this
(its tests failed 1 run in 8 at the turn of a minute).

Android analogy: the apps' own `AppClock` interface (Android) and `clock.now()`
(iOS), injected so tests can pin the time. Same idea, server side.

USE IT AS A MODULE ATTRIBUTE, so a monkeypatch reaches every caller:

    from app.core import clock
    clock.utc_now()             # good: looks the function up at call time

    from app.core.clock import utc_now
    utc_now()                   # bad: keeps the ORIGINAL function, the test can't replace it
"""

from datetime import UTC, datetime


def utc_now() -> datetime:
    """The current moment, as an AWARE datetime in UTC (never a naive one)."""
    return datetime.now(UTC)
