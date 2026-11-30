"""
GoalService (Phase 3): goals counted in period windows.

    PUT    /goals/{id}             create or replace (client id)
    GET    /goals · /goals/{id}    with the CURRENT window's progress
    DELETE /goals/{id}             tombstone
    PUT    /goals/{id}/progress    MANUAL goals: the count for a window

PROGRESS, ONE QUERY FOR ALL GOALS
  MANUAL      the goal_progress row of the current window (none yet = 0)
  HABIT       completed days of that habit inside the window, up to today
  ALL_HABITS  completed habit-days of all live habits inside the window
"Completed" = Phase 2's rule: a DONE entry with count >= targetPerDay.

Each goal has its own window (daily / weekly / monthly), so the three
possible window starts are computed in Python and the query picks one per
goal with CASE.
"""

import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import save
from app.core import clock
from app.core.http_cache import IfMatch, check_if_match
from app.core.exceptions import BusinessRuleError, NotFoundError
from app.domain.periods import window
from app.models import Goal, GoalMode, GoalPeriod, GoalProgress, Habit, User
from app.repositories.synced_repository import SyncedRepository, apply, revive_or_apply
from app.schemas.goal import GoalProgressPut, GoalProgressResponse, GoalPut, GoalResponse
from app.services.common import check_id_is_mine, check_linked_habit, check_recordable_day, owned_and_alive
from app.services.settings_service import SettingsService, UserCalendar

PROGRESS_SQL = text(
    """
SELECT g.id,
       CASE
           WHEN g.mode = 'MANUAL' THEN coalesce((
               SELECT p.count FROM goal_progress p
               WHERE p.goal_id = g.id AND p.deleted_at IS NULL
                 AND p.period_start = CASE g.period
                     WHEN 'DAILY' THEN CAST(:day_start AS date)
                     WHEN 'WEEKLY' THEN CAST(:week_start AS date)
                     ELSE CAST(:month_start AS date) END
           ), 0)
           ELSE (
               SELECT count(*) FROM habit_entries e
               JOIN habits h ON h.id = e.habit_id
               WHERE e.user_id = :user_id
                 AND e.deleted_at IS NULL AND h.deleted_at IS NULL
                 AND e.status = 'DONE' AND e.count >= h.target_per_day
                 AND (g.mode = 'ALL_HABITS' OR e.habit_id = g.habit_id)
                 AND e.local_date <= CAST(:today AS date)
                 AND e.local_date >= CASE g.period
                     WHEN 'DAILY' THEN CAST(:day_start AS date)
                     WHEN 'WEEKLY' THEN CAST(:week_start AS date)
                     ELSE CAST(:month_start AS date) END
           )
       END AS count
FROM goals g
WHERE g.user_id = :user_id AND g.id = ANY(CAST(:goal_ids AS uuid[]))
"""
)


class GoalService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user
        self.goals = SyncedRepository(db, Goal)

    async def list(self) -> list[GoalResponse]:
        statement = (
            select(Goal).where(Goal.user_id == self.user.id, Goal.deleted_at.is_(None)).order_by(Goal.created_at, Goal.id)
        )
        return await self._respond(list(await self.db.scalars(statement)))

    async def get(self, goal_id: uuid.UUID) -> GoalResponse:
        goal = owned_and_alive(await self.db.get(Goal, goal_id), self.user, "Goal")
        return (await self._respond([goal]))[0]

    async def put(
        self, goal_id: uuid.UUID, data: GoalPut, if_match: IfMatch | None = None
    ) -> tuple[GoalResponse, bool]:
        if data.habit_id is not None:
            check_linked_habit(await self.db.get(Habit, data.habit_id), self.user, "habitId")
        values = {
            "title": data.title,
            "description": data.description,
            "period": data.period,
            "target_count": data.target_count,
            "mode": data.mode,
            "habit_id": data.habit_id,
        }
        goal = await self.goals.get_for_update(goal_id)
        created = False
        if goal is None:
            check_if_match(if_match, None)
            goal = await self.goals.insert_if_absent({"id": goal_id, "user_id": self.user.id, **values})
            created = goal is not None
            if goal is None:
                goal = await self.goals.get_for_update(goal_id)
        if not created:
            check_id_is_mine(goal, self.user)
            owned_and_alive(goal, self.user, "Goal")
            check_if_match(if_match, goal.version)
            apply(goal, values)
        await save(self.db)
        return (await self._respond([goal]))[0], created

    async def delete(self, goal_id: uuid.UUID, if_match: IfMatch | None = None) -> None:
        goal = await self.goals.get_for_update(goal_id)
        if goal is None or goal.user_id != self.user.id:
            raise NotFoundError("Goal not found.")
        if goal.deleted_at is None:
            check_if_match(if_match, goal.version)
            goal.deleted_at = clock.utc_now()  # the version comes from app/core/versions.py
        await save(self.db)

    async def set_progress(self, goal_id: uuid.UUID, data: GoalProgressPut) -> GoalResponse:
        goal = owned_and_alive(await self.goals.get_for_update(goal_id), self.user, "Goal")
        if goal.mode != GoalMode.MANUAL:
            raise BusinessRuleError("This goal counts check-ins by itself; only MANUAL goals take a count.")
        calendar = await self._calendar()
        day = data.date or calendar.today
        check_recordable_day(day)
        period_start, _ = window(goal.period, day, calendar.week_start)

        # The goal row is locked, so two progress writes for it take turns.
        row = await self.db.get(GoalProgress, (goal.id, period_start), populate_existing=True)
        if row is None:
            self.db.add(
                GoalProgress(goal_id=goal.id, period_start=period_start, user_id=self.user.id, count=data.count)
            )
        else:
            revive_or_apply(row, {"count": data.count})
        await save(self.db)
        return (await self._respond([goal]))[0]

    # --------------------------------------------------------------- helpers

    async def _calendar(self) -> UserCalendar:
        return await SettingsService(self.db, self.user).calendar()

    async def _respond(self, goals: list[Goal]) -> list[GoalResponse]:
        if not goals:
            return []
        calendar = await self._calendar()
        windows = {period: window(period, calendar.today, calendar.week_start) for period in GoalPeriod}
        result = await self.db.execute(
            PROGRESS_SQL,
            {
                "user_id": self.user.id,
                "goal_ids": [goal.id for goal in goals],
                "today": calendar.today,
                "day_start": windows[GoalPeriod.DAILY][0],
                "week_start": windows[GoalPeriod.WEEKLY][0],
                "month_start": windows[GoalPeriod.MONTHLY][0],
            },
        )
        counts: dict[uuid.UUID, int] = {row.id: row.count for row in result}
        responses = []
        for goal in goals:
            start, end = windows[goal.period]
            count = counts.get(goal.id, 0)
            responses.append(
                GoalResponse(
                    id=goal.id,
                    title=goal.title,
                    description=goal.description,
                    period=goal.period,
                    target_count=goal.target_count,
                    mode=goal.mode,
                    habit_id=goal.habit_id,
                    version=goal.version,
                    created_at=goal.created_at,
                    updated_at=goal.updated_at,
                    progress=GoalProgressResponse(
                        period_start=start,
                        period_end=end,
                        count=count,
                        target=goal.target_count,
                        completed=count >= goal.target_count,
                    ),
                )
            )
        return responses
