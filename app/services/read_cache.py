"""
ReadCache (Phase 6): the read models' JSON, cached in Redis ("cache-aside").

    request -> key -> Redis GET -> hit:  send the stored bytes      (~0.5 ms)
                                -> miss: compute from PostgreSQL,   (5-40 ms)
                                         Redis SET, send

THE HARD PART OF CACHING IS INVALIDATION. Here it's free.
----------------------------------------------------------
The usual way: every write must remember to DELETE the cache entries it
makes stale (check-in -> dashboard, analytics, that habit's calendar...).
Forget one place, and users see old numbers until the TTL runs out.

Momentum already has a number that changes on EVERY write of a user: the
per-user change counter from Phase 4. Put it IN THE KEY:

    momentum:read:v1:<user>:dashboard::<version 812>:<today 2026-12-01>

A check-in makes the counter 813, so the next read builds a NEW key; the
old entry is simply never asked for again and expires (TTL). Nothing to
delete, nothing to forget, and it covers writes from ANY path (online
endpoints, sync pushes, scripts). This is "version-key invalidation".

`today` is in the key too: derived numbers change at the user's midnight
without any write (streak grace, "today", rate windows). Settings changes
(time zone, week start) bump the counter, so they're covered as well.

THE ORDER MATTERS: READ THE VERSION FIRST, THEN COMPUTE
-------------------------------------------------------
If a write commits between the two, the entry stored under version V
contains data NEWER than V. Harmless: every reader that still sees V gets
fresher data, and readers that see V+1 use another key. The other order
(compute, then read the version) could store OLD data under the NEW
version, and serve it until the TTL ran out.

FAIL OPEN: if Redis is down, every read is computed (and a warning logged).
The cache makes things faster; it is never needed to be correct.
"""

import logging
from collections.abc import Awaitable, Callable

from pydantic import BaseModel
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.local_time import local_today
from app.core.metrics import READ_CACHE
from app.core.redis import get_redis
from app.models import User

logger = logging.getLogger(__name__)

# One small query for everything the key needs: the counter and the zone ("today").
KEY_FACTS_SQL = text(
    """
    SELECT coalesce(c.last_version, 0) AS version, s.time_zone
    FROM user_settings s
    LEFT JOIN user_change_counters c ON c.user_id = s.user_id
    WHERE s.user_id = :user_id
    """
)

# Bump when the JSON shape changes, so a deploy never serves the old shape.
SHAPE_VERSION = "v1"


class ReadCache:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user

    async def key(self, name: str, *params: object) -> str:
        facts = (await self.db.execute(KEY_FACTS_SQL, {"user_id": self.user.id})).one()
        today = local_today(facts.time_zone)
        parts = ":".join(str(param) for param in params)
        return f"momentum:read:{SHAPE_VERSION}:{self.user.id}:{name}:{parts}:{facts.version}:{today.isoformat()}"

    async def json(self, name: str, params: tuple, compute: Callable[[], Awaitable[BaseModel]]) -> bytes:
        """The JSON body for this read: from Redis, or computed (and stored)."""
        if not settings.read_cache_enabled:
            return _serialize(await compute())

        key = await self.key(name, *params)  # FIRST the version (see above)
        try:
            cached = await get_redis().get(key)
        except RedisError as error:
            logger.warning("Read cache unavailable (%s): computing %s", type(error).__name__, name)
            READ_CACHE.labels("error").inc()
            return _serialize(await compute())
        if cached is not None:
            READ_CACHE.labels("hit").inc()
            return cached
        READ_CACHE.labels("miss").inc()

        body = _serialize(await compute())
        try:
            await get_redis().set(key, body, ex=settings.read_cache_ttl_seconds)
        except RedisError as error:
            logger.warning("Read cache unavailable (%s): not storing %s", type(error).__name__, name)
        return body


def _serialize(model: BaseModel) -> bytes:
    """Exactly what conditional_json would send (camelCase)."""
    return model.model_dump_json(by_alias=True).encode()
