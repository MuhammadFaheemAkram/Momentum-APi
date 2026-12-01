"""
SYNC LOAD TEST (Phase 8): many offline-first devices pushing and pulling at once.

    python -m scripts.load_sync                               (30 users x 3 devices, 60 s)
    python -m scripts.load_sync --users 50 --devices 3 --seconds 120 --think 0.1

Against a RUNNING server (Docker Compose, or `fastapi run`). Every device:

    loop until time is up:
        make 1-5 offline edits      check-in / skip / undo / note / rename,
                                    on the SAME 3 habits as its sibling devices
        POST /sync/push             (measured)
        GET  /sync/changes ...      until hasMore is false (each page measured)
        think for 0-`think` s

Then every device syncs one last time, and THE CHECK: each device's copy must
equal a fresh download from 0. The Hypothesis harness (Phase 5) proves this
with two simulated phones, one request at a time, in one process. Here it's
90 devices at once against 2 Uvicorn processes: real concurrency, real
interleavings, the commit-order gap (Phase 4) for real.

A device's local copy is updated ONLY from what the server sends back (the
push answers and the pulls), exactly as the apps will do. So if the change
feed ever skipped a row, the copies would differ at the end.

TOKENS: the accounts are created with POST /auth/register, but the access
tokens are SIGNED HERE with the same JWT_SECRET_KEY (from .env), not obtained
from /auth/login: login is limited to 20 per minute per IP (Evently Phase 7),
and every request from this script comes from one IP. Load tests usually
pre-issue tokens like this; the login path isn't what's being measured.
"""

import argparse
import asyncio
import random
import statistics
import string
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx

from app.core.security import create_access_token

API = "/api/v1"


# ------------------------------------------------------------------ measurements


@dataclass
class Stats:
    push_seconds: list[float] = field(default_factory=list)
    pull_seconds: list[float] = field(default_factory=list)
    http_errors: Counter = field(default_factory=Counter)  # "500", "ConnectError", ...
    results: Counter = field(default_factory=Counter)  # APPLIED, MERGED, CONFLICT:FIELDS, ...
    retries: Counter = field(default_factory=Counter)  # dropped connections, retried once
    mutations: int = 0

    def timed(self, kind: str, seconds: float) -> None:
        (self.push_seconds if kind == "push" else self.pull_seconds).append(seconds)


def percentiles(values: list[float]) -> str:
    if len(values) < 2:
        return "n/a"
    cuts = statistics.quantiles(values, n=100, method="inclusive")
    ms = lambda q: f"{cuts[q - 1] * 1000:.0f}"  # noqa: E731
    return f"p50 {ms(50)} ms, p95 {ms(95)} ms, p99 {ms(99)} ms, max {max(values) * 1000:.0f} ms"


# ------------------------------------------------------------------ a device


def row_key(entity: str, key: dict) -> tuple:
    return entity, tuple(sorted(key.items()))


@dataclass
class Device:
    http: httpx.AsyncClient
    headers: dict
    habits: list[str]
    days: list[str]
    stats: Stats
    rng: random.Random
    store: dict = field(default_factory=dict)  # (entity, key) -> record: LIVE rows only
    since: int = 0
    pending: list = field(default_factory=list)

    async def request(self, kind: str, method: str, url: str, **kwargs) -> dict | None:
        started = time.perf_counter()
        for attempt in (1, 2):
            try:
                response = await self.http.request(method, url, headers=self.headers, **kwargs)
                break
            except httpx.TransportError as error:
                # The connection dropped before an answer (e.g. the server closed an
                # idle keep-alive connection just as we sent on it). Retrying is SAFE
                # for both: a pull is a GET, a push is idempotent by mutationId (Phase 5).
                # The apps will do the same. Counted, retried once.
                self.stats.retries[f"{kind} {type(error).__name__}"] += 1
                if attempt == 2:
                    self.stats.http_errors[f"{kind} {type(error).__name__}"] += 1
                    return None
        self.stats.timed(kind, time.perf_counter() - started)
        if response.status_code != 200:
            self.stats.http_errors[f"{kind} {response.status_code}"] += 1
            return None
        return response.json()

    def apply(self, entity: str, key: dict, deleted: bool, record: dict | None) -> None:
        if deleted:
            self.store.pop(row_key(entity, key), None)
        else:
            self.store[row_key(entity, key)] = record

    async def pull(self) -> bool:
        bootstrap = self.since == 0
        first = True
        while True:
            params = {"since": self.since, "limit": 200}
            if bootstrap and not first:
                params["bootstrap"] = "true"
            page = await self.request("pull", "GET", f"{API}/sync/changes", params=params)
            if page is None:
                return False
            first = False
            for change in page["changes"]:
                self.apply(change["entity"], change["key"], change["deleted"], change["record"])
            self.since = page["nextSince"]
            if not page["hasMore"]:
                return True

    async def push(self) -> bool:
        if not self.pending:
            return True
        answer = await self.request("push", "POST", f"{API}/sync/push", json={"mutations": self.pending})
        if answer is None:
            return False  # keep the queue: the retry is safe (mutationIds)
        for result in answer["results"]:
            label = result["status"] + (f":{result['reason']}" if result.get("reason") else "")
            self.stats.results[label] += 1
            self.apply(result["entity"], result["key"], result["deleted"], result["record"])
        self.stats.mutations += len(self.pending)
        self.pending = []
        return True

    async def sync(self) -> None:
        if await self.push():
            await self.pull()

    # ------------------------------------------------------------ offline edits

    def queue(self, entity: str, key: dict, fields: dict, base: dict | None, op: str = "UPSERT") -> None:
        mutation = {"mutationId": str(uuid.uuid4()), "entity": entity, "op": op, "key": key, "base": base, "fields": fields}
        self.pending.append(mutation)

    def edit_once(self) -> None:
        habit, day = self.rng.choice(self.habits), self.rng.choice(self.days)
        key = {"habitId": habit, "localDate": day}
        entry = self.store.get(row_key("HABIT_ENTRY", key))
        action = self.rng.choice(["done", "done", "skip", "undo", "note", "rename"])

        if action == "rename":
            record = self.store.get(row_key("HABIT", {"id": habit}))
            if record is not None:
                title = "Habit " + "".join(self.rng.choices(string.ascii_lowercase, k=4))
                self.queue("HABIT", {"id": habit}, {"title": title}, {"title": record["title"]})
                self.store[row_key("HABIT", {"id": habit})] = record | {"title": title}
            return

        if action == "undo":
            if entry is not None:
                base = {name: entry[name] for name in ("status", "count", "note")}
                self.queue("HABIT_ENTRY", key, {}, base, op="DELETE")
                self.store.pop(row_key("HABIT_ENTRY", key))
            return

        if action == "done":
            values = {"status": "DONE", "count": self.rng.randint(1, 3)}
        elif action == "skip":
            values = {"status": "SKIPPED", "count": 0}
        else:
            if entry is None:
                return
            values = {"note": self.rng.choice(["", "rain", "late", "gym"])}

        if entry is None:
            fields = {"status": "DONE", "count": 1, "note": ""} | values
            self.queue("HABIT_ENTRY", key, fields, None)  # base null: a new day
            self.store[row_key("HABIT_ENTRY", key)] = key | fields
        else:
            base = {name: entry[name] for name in values}
            if base != values:
                self.queue("HABIT_ENTRY", key, values, base)
                self.store[row_key("HABIT_ENTRY", key)] = entry | values

    async def run(self, deadline: float, think: float) -> None:
        while time.monotonic() < deadline:
            for _ in range(self.rng.randint(1, 5)):
                self.edit_once()
            await self.sync()
            await asyncio.sleep(self.rng.uniform(0, think))


# ------------------------------------------------------------------ setup


async def create_account(http: httpx.AsyncClient, run: str, number: int) -> tuple[dict, list[str], str]:
    email = f"load-{run}-{number}@example.com"
    password = uuid.uuid4().hex
    response = await http.post(f"{API}/auth/register", json={"email": email, "password": password, "fullName": f"Load {number}"})
    response.raise_for_status()
    headers = {"Authorization": f"Bearer {create_access_token(uuid.UUID(response.json()['id']))}"}
    habits = []
    start = (datetime.now(UTC).date() - timedelta(days=30)).isoformat()
    for index in range(3):
        habit_id = str(uuid.uuid4())
        body = {"title": f"Habit {index}", "category": "HEALTH", "schedule": {"kind": "DAILY"}, "startDate": start, "targetPerDay": 3}
        (await http.put(f"{API}/habits/{habit_id}", json=body, headers=headers)).raise_for_status()
        habits.append(habit_id)
    return headers, habits, password


async def main(args: argparse.Namespace) -> int:
    run = uuid.uuid4().hex[:8]
    today = datetime.now(UTC).date()
    days = [(today - timedelta(days=offset)).isoformat() for offset in range(3)]
    stats = Stats()
    limits = httpx.Limits(max_connections=args.users * args.devices, max_keepalive_connections=args.users * args.devices)
    async with httpx.AsyncClient(base_url=args.base_url, timeout=30, limits=limits) as http:
        print(f"Run {run}: creating {args.users} accounts ...")
        accounts = await asyncio.gather(*(create_account(http, run, n) for n in range(args.users)))

        rng = random.Random(args.seed)
        devices = [
            [Device(http, headers, habits, days, stats, random.Random(rng.random())) for _ in range(args.devices)]
            for headers, habits, _ in accounts
        ]
        everyone = [device for group in devices for device in group]
        await asyncio.gather(*(device.pull() for device in everyone))  # first download

        print(f"{len(everyone)} devices syncing for {args.seconds} s (think time 0-{args.think} s) ...")
        started = time.monotonic()
        await asyncio.gather(*(device.run(started + args.seconds, args.think) for device in everyone))
        elapsed = time.monotonic() - started

        for _ in range(2):  # the last round: everything pushed, then everyone pulls what the others pushed
            await asyncio.gather(*(device.sync() for device in everyone))

        diverged = 0
        for group in devices:
            fresh = Device(http, group[0].headers, [], [], Stats(), random.Random())
            await fresh.pull()
            diverged += sum(device.store != fresh.store for device in group)

        if not args.keep:  # the real path: account closed now, the WORKER deletes the data (Phase 7)
            for headers, _, password in accounts:
                await http.post(f"{API}/me/delete-account", json={"password": password}, headers=headers)
            print(f"Deletion requested for the {len(accounts)} load-test accounts (the worker removes them).")

    requests = len(stats.push_seconds) + len(stats.pull_seconds)
    print()
    print(f"Requests:   {requests} in {elapsed:.0f} s = {requests / elapsed:.0f}/s  ({stats.mutations} mutations pushed)")
    print(f"Push:       {len(stats.push_seconds)} requests, {percentiles(stats.push_seconds)}")
    print(f"Pull pages: {len(stats.pull_seconds)} requests, {percentiles(stats.pull_seconds)}")
    print(f"Results:    {dict(stats.results.most_common())}")
    print(f"Retried:    {dict(stats.retries) or 'none'} (dropped connections)")
    print(f"Errors:     {dict(stats.http_errors) or 'none'}")
    print(f"Converged:  {len(everyone) - diverged} of {len(everyone)} devices equal a fresh download")
    return 1 if diverged or stats.http_errors else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://127.0.0.1:8004")
    parser.add_argument("--users", type=int, default=30)
    parser.add_argument("--devices", type=int, default=3, help="devices per user, editing the same habits")
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--think", type=float, default=0.2, help="max pause between a device's syncs")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--keep", action="store_true", help="don't delete the load-test accounts at the end")
    raise SystemExit(asyncio.run(main(parser.parse_args())))
