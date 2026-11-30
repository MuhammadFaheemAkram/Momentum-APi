"""
THE COMMIT-ORDER GAP (Phase 4), reproduced, and the per-user counter that
prevents it. Explained in app/core/versions.py.

Both tests use two REAL concurrent transactions (two sessions, two
connections) and a "phone" that reads `version > since` between them.
"""

import asyncio
import uuid

import pytest
from sqlalchemy import text

from app.core.versions import next_version
from app.models import User
from tests.conftest import TestSessionLocal, test_engine


@pytest.fixture
async def demo_table():
    """A throwaway table + a GLOBAL sequence, only for the first test."""
    async with test_engine.begin() as connection:
        await connection.execute(text("CREATE SEQUENCE gap_demo_seq"))
        await connection.execute(text("CREATE TABLE gap_demo (version BIGINT PRIMARY KEY, what TEXT)"))
    yield
    async with test_engine.begin() as connection:
        await connection.execute(text("DROP TABLE gap_demo"))
        await connection.execute(text("DROP SEQUENCE gap_demo_seq"))


async def test_a_global_sequence_loses_a_row_forever(demo_table):
    """
    A takes number 1 but commits LAST; B takes 2 and commits first. A phone
    syncing in between sees 2, remembers "up to 2", and never gets 1.
    """
    async with TestSessionLocal() as slow_a, TestSessionLocal() as fast_b, TestSessionLocal() as phone:
        a_version = await slow_a.scalar(text("SELECT nextval('gap_demo_seq')"))
        await slow_a.execute(text("INSERT INTO gap_demo VALUES (:v, 'A: the slow check-in')"), {"v": a_version})
        # A is still busy (not committed)...

        b_version = await fast_b.scalar(text("SELECT nextval('gap_demo_seq')"))
        await fast_b.execute(text("INSERT INTO gap_demo VALUES (:v, 'B: a quick rename')"), {"v": b_version})
        await fast_b.commit()

        seen = list(await phone.scalars(text("SELECT version FROM gap_demo WHERE version > 0 ORDER BY version")))
        await phone.commit()
        since = max(seen)  # the phone remembers the highest version it got

        await slow_a.commit()  # A finally commits, with the SMALLER number
        later = list(await phone.scalars(text("SELECT version FROM gap_demo WHERE version > :s"), {"s": since}))

    assert (a_version, b_version) == (1, 2)
    assert seen == [2]
    assert since == 2
    assert later == []  # row 1 is NEVER delivered: the gap


async def test_the_per_user_counter_hands_out_versions_in_commit_order():
    """
    The same race with the counter row: B's UPDATE of the counter WAITS
    until A commits, so B can't get a higher number while A's is invisible.
    """
    async with TestSessionLocal() as session:
        user = User(email=f"{uuid.uuid4()}@example.com", full_name="Gap", hashed_password="x")
        session.add(user)
        await session.commit()

    async with TestSessionLocal() as slow_a, TestSessionLocal() as fast_b:
        a_version = await next_version(slow_a, user.id)  # A locks the counter row

        b_task = asyncio.create_task(next_version(fast_b, user.id))
        await asyncio.sleep(0.3)
        assert not b_task.done()  # B is WAITING for A's lock: it can't overtake

        await slow_a.commit()  # A commits...
        b_version = await asyncio.wait_for(b_task, timeout=5)  # ...and only now B gets its number
        await fast_b.commit()

    assert b_version == a_version + 1


async def test_different_users_never_wait_for_each_other():
    async with TestSessionLocal() as session:
        sara = User(email=f"{uuid.uuid4()}@example.com", full_name="S", hashed_password="x")
        omar = User(email=f"{uuid.uuid4()}@example.com", full_name="O", hashed_password="x")
        session.add_all([sara, omar])
        await session.commit()

    async with TestSessionLocal() as first, TestSessionLocal() as second:
        await next_version(first, sara.id)  # Sara's counter locked, not committed
        omar_version = await asyncio.wait_for(next_version(second, omar.id), timeout=1)  # no waiting
        await first.rollback()
        await second.rollback()

    assert omar_version == 1
