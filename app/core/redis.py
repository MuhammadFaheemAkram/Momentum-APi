"""
The Redis connection (Phase 6), shared by the whole process.

redis.asyncio is the async client from the `redis` package: every call is
`await`ed, like asyncpg. One client holds a connection POOL, so it's created
once and reused (Kotlin: a single OkHttpClient for the app). Created lazily
on first use; closed when the app shuts down (app/main.py).

SHORT TIMEOUTS ON PURPOSE: Redis is an optimization here. If it's down or
slow, a request must not hang waiting for it; it should give up within
~0.2 s and compute the answer from PostgreSQL instead (app/services/read_cache.py).
"""

from redis.asyncio import Redis

from app.core.config import settings

_client: Redis | None = None


def get_redis() -> Redis:
    global _client
    if _client is None:
        _client = Redis.from_url(
            settings.redis_url,
            socket_timeout=0.2,
            socket_connect_timeout=0.2,
            health_check_interval=30,
        )
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
