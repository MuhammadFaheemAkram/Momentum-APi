"""
SearchService (Phase 3): GET /search?q= across my habits, goals, routines
and routine steps. Both apps only filtered the Habits list (Android's Search
screen was a static mock).

ILIKE, NOT FULL-TEXT SEARCH (Evently used full-text)
----------------------------------------------------
Evently searched a big SHARED catalogue of long descriptions: full-text
search (stemming, ranking) and its GIN index paid off there. Here every
user searches only their OWN rows, maybe a few hundred short titles. The
user_id index narrows it to those rows, and ILIKE '%run%' over a few
hundred titles takes microseconds. ILIKE also matches inside words
("medit" finds "Meditate"), which is what a search-as-you-type box wants.
(If one user ever had 100,000 rows, a pg_trgm GIN index would make
'%...%' searches indexed. Not needed now: measure first.)

ESCAPE THE WILDCARDS
In LIKE patterns, % means "anything" and _ means "any one character". A
search for "100%" or "my_habit" must find exactly that text, so those
characters (and the escape character itself) are escaped before the
pattern is built. Not a security hole (the value is a bound parameter,
never pasted into SQL), but without it "_" would match every title.

RANKING: title starts with the text, then title contains it, then only the
description contains it; within each group alphabetically.
"""

from sqlalchemy import Uuid, case, cast, literal, null, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Goal, Habit, Routine, RoutineItem, User
from app.schemas.search import SearchResult


def like_pattern(text: str) -> str:
    """'100%_off' -> '%100\\%\\_off%' (backslash = the escape character)."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class SearchService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user

    async def search(self, query: str, limit: int) -> list[SearchResult]:
        pattern = like_pattern(query)
        prefix = like_pattern(query)[1:]  # "starts with": no leading %

        def ranked(model, kind: str, has_description: bool, routine_id_column=None):
            title_match = model.title.ilike(pattern, escape="\\")
            if has_description:
                matched = title_match | model.description.ilike(pattern, escape="\\")
            else:
                matched = title_match
            # 0 = title starts with it, 1 = title contains it, 2 = description only
            rank = case(
                (model.title.ilike(prefix, escape="\\"), 0),
                (title_match, 1),
                else_=2,
            )
            return select(
                literal(kind).label("kind"),
                model.id.label("id"),
                model.title.label("title"),
                # UNION ALL needs the same column types in every part: a typed NULL.
                (routine_id_column if routine_id_column is not None else cast(null(), Uuid)).label("routine_id"),
                rank.label("rank"),
            ).where(model.user_id == self.user.id, model.deleted_at.is_(None), matched)

        habits = ranked(Habit, "HABIT", True)
        goals = ranked(Goal, "GOAL", True)
        routines = ranked(Routine, "ROUTINE", True)
        # A step only counts if its routine is still alive.
        steps = ranked(RoutineItem, "ROUTINE_ITEM", False, RoutineItem.routine_id).where(
            RoutineItem.routine_id.in_(select(Routine.id).where(Routine.deleted_at.is_(None)))
        )
        combined = union_all(habits, goals, routines, steps).subquery()
        statement = (
            select(combined)
            .order_by(combined.c.rank, combined.c.title, combined.c.id)
            .limit(limit)
        )
        rows = await self.db.execute(statement)
        return [
            SearchResult(
                kind=row.kind,
                id=row.id,
                title=row.title,
                routine_id=row.routine_id,
                matched_in="DESCRIPTION" if row.rank == 2 else "TITLE",
            )
            for row in rows
        ]
