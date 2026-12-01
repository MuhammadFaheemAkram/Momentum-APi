"""
AchievementService (Phase 3): the rules engine, and GET /achievements.

RUN INSIDE THE CHECK-IN'S TRANSACTION
-------------------------------------
EntryService.put() calls evaluate() AFTER writing the entry and BEFORE the
commit. Two consequences:
  - the engine's queries see the new entry (same transaction), so the badge
    for the 7th day unlocks with the 7th tick, not on the next request
  - the check-in and the unlock commit TOGETHER: never "badge without the
    check-in" or "check-in, then a crash, badge lost"
The answer to the check-in lists the new badges, so the app can celebrate.

The alternative, a background job that scans for earned badges, would
unlock them seconds or minutes later (and needs Phase 7's job queue).

EXACTLY ONCE: INSERT ... ON CONFLICT DO NOTHING RETURNING
---------------------------------------------------------
Two check-ins of two DIFFERENT habits (two habit locks, so they DON'T take
turns) can run the engine at the same moment, and both decide "first
completion: earned!". Both INSERT the same (user, code):

    request A: INSERT -> a row, RETURNING gives it   -> A reports the badge
    request B: INSERT -> waits for A's transaction, then conflicts -> DO NOTHING,
               RETURNING gives NOTHING                   -> B reports nothing

So exactly one response celebrates, and nobody gets a 409. A plain INSERT
would make B's whole CHECK-IN fail with a unique violation.
tests/test_achievements.py forces that race.

CHEAP WHEN THERE'S NOTHING LEFT: the engine first asks which badges are
still locked. A user who has them all costs one small query per check-in.
"""

import logging

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.notifications import add_achievement_notification
from app.domain.achievements import AchievementFacts, fact_value, is_earned
from app.domain.streaks import StreakUnit
from app.models import AchievementDefinition, EntryStatus, Habit, HabitEntry, User, UserAchievement
from app.repositories.stats_repository import StatsQuery, StatsRepository
from app.schemas.achievement import AchievementResponse
from app.services.settings_service import SettingsService, UserCalendar

logger = logging.getLogger(__name__)


class AchievementService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user

    async def facts(self, calendar: UserCalendar) -> AchievementFacts:
        """Everything the rules read: the stats of all live habits + one count."""
        query = StatsQuery(user_id=self.user.id, today=calendar.today, week_start=calendar.week_start)
        all_stats = (await StatsRepository(self.db).stats_for(query)).values()

        completions = await self.db.scalar(
            select(func.count())
            .select_from(HabitEntry)
            .join(Habit, Habit.id == HabitEntry.habit_id)
            .where(
                HabitEntry.user_id == self.user.id,
                HabitEntry.deleted_at.is_(None),
                Habit.deleted_at.is_(None),
                HabitEntry.status == EntryStatus.DONE,
                HabitEntry.count >= Habit.target_per_day,
            )
        )
        day_streaks = [stats.longest for stats in all_stats if stats.unit == StreakUnit.DAYS]
        return AchievementFacts(
            total_completions=completions or 0,
            longest_day_streak=max(day_streaks, default=0),
            consistency_done=sum(stats.rate_done for stats in all_stats),
            consistency_total=sum(stats.rate_total for stats in all_stats),
        )

    async def evaluate(self, calendar: UserCalendar | None = None, notify: bool = True) -> list[AchievementResponse]:
        """
        Unlock every badge that is earned and not unlocked yet. Returns the
        NEWLY unlocked ones. Does NOT commit: the caller's transaction does.

        Phase 7: each unlock also adds an ACHIEVEMENT push to the outbox, in
        this same transaction (app/jobs/notifications.py). notify=False for
        the backfill and the demo seed: badges for OLD history shouldn't buzz
        thousands of phones at once.
        """
        locked = list(
            await self.db.scalars(
                select(AchievementDefinition)
                .outerjoin(
                    UserAchievement,
                    (UserAchievement.code == AchievementDefinition.code) & (UserAchievement.user_id == self.user.id),
                )
                .where(UserAchievement.code.is_(None))
                .order_by(AchievementDefinition.sort_order)
            )
        )
        if not locked:
            return []

        if calendar is None:
            calendar = await SettingsService(self.db, self.user).calendar()
        facts = await self.facts(calendar)

        unlocked = []
        for definition in locked:
            if not is_earned(definition.rule_kind, definition.threshold, facts):
                continue
            statement = (
                insert(UserAchievement)
                .values(user_id=self.user.id, code=definition.code)
                .on_conflict_do_nothing(index_elements=["user_id", "code"])
                .returning(UserAchievement.unlocked_at)
            )
            unlocked_at = await self.db.scalar(statement)
            if unlocked_at is None:
                continue  # another request unlocked it a moment ago: not ours to report
            logger.info("Achievement unlocked: %s", definition.code)
            if notify:
                await add_achievement_notification(self.db, self.user.id, definition.code)
            unlocked.append(self._response(definition, facts, unlocked_at))
        return unlocked

    async def list(self) -> list[AchievementResponse]:
        """Every badge, in order, with my progress and whether (and when) I unlocked it."""
        rows = await self.db.execute(
            select(AchievementDefinition, UserAchievement.unlocked_at)
            .outerjoin(
                UserAchievement,
                (UserAchievement.code == AchievementDefinition.code) & (UserAchievement.user_id == self.user.id),
            )
            .order_by(AchievementDefinition.sort_order)
        )
        calendar = await SettingsService(self.db, self.user).calendar()
        facts = await self.facts(calendar)
        return [self._response(definition, facts, unlocked_at) for definition, unlocked_at in rows]

    @staticmethod
    def _response(definition: AchievementDefinition, facts: AchievementFacts, unlocked_at) -> AchievementResponse:
        return AchievementResponse(
            code=definition.code,
            title=definition.title,
            description=definition.description,
            icon=definition.icon,
            threshold=definition.threshold,
            progress=min(fact_value(definition.rule_kind, facts), definition.threshold),
            unlocked=unlocked_at is not None,
            unlocked_at=unlocked_at,
        )


async def backfill(session_factory, batch_size: int = 200) -> int:
    """
    Give EVERY user the badges they have already earned (scripts/backfill_achievements.py).

    For a badge added after launch: the migration inserts its definition, and
    this unlocks it for everyone whose history already qualifies. Without
    it, a user with a 120-day streak would only get "100-day streak" at
    their NEXT check-in, and a user who stopped would never get it.

    SAFE TO RUN TWICE (or while users are checking in): it uses the same
    evaluate() as a check-in, so ON CONFLICT DO NOTHING keeps every unlock
    single. One transaction PER USER: a failure halfway keeps the work done,
    and no lock is held for long. Users are read in pages by id (keyset
    paging: "id > the last one", never OFFSET, as in Evently Phase 4).

    Returns the number of new unlocks.
    """
    unlocked = 0
    last_id = None
    while True:
        async with session_factory() as session:
            statement = select(User).where(User.is_active.is_(True)).order_by(User.id).limit(batch_size)
            if last_id is not None:
                statement = statement.where(User.id > last_id)
            users = list(await session.scalars(statement))
        if not users:
            return unlocked
        for user in users:
            async with session_factory() as session:
                new = await AchievementService(session, user).evaluate(notify=False)
                await session.commit()
                unlocked += len(new)
        last_id = users[-1].id
