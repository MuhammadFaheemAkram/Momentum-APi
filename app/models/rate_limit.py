"""
The `rate_limit_counters` table (carried over from Evently Phase 7): how many requests a "key" made in
the current time window.

    key                         window_start           count
    login:ip:127.0.0.1          2026-11-25 10:15:00    7
    login:email:ali@x.com       2026-11-25 10:15:00    3

WHY IN POSTGRESQL (and not a Python dict)?
With several Uvicorn workers, each process has its OWN memory.
A dict per process would let a client make N requests per worker. The
counter must be SHARED, so it lives in the database every process uses.
(Big systems use Redis for this. Momentum gets Redis in Phase 6; the
limiter stays here until a measurement says it should move.)

UNLOGGED: PostgreSQL skips the write-ahead log for this table: faster writes,
and after a crash the table is EMPTY. Exactly right for counters that only
matter for a minute: losing them means a few extra requests get through,
once.
"""

from datetime import datetime

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class RateLimitCounter(Base):
    __tablename__ = "rate_limit_counters"
    __table_args__ = {"prefixes": ["UNLOGGED"]}

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
