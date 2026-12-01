"""
Does the phone hold exactly what the server holds? (Momentum Android 8A)

    python -m scripts.compare_phone                              (the emulator, demo account)
    python -m scripts.compare_phone "SELECT title FROM habits"   (+ queries on the phone's database)

1. Copies the app's Room database off the emulator with `adb exec-out run-as`
   (a debug build allows it). Room uses WAL, so the -wal and -shm files come
   too: without them the newest writes would be missing.
2. Downloads everything from GET /sync/changes as a NEW device would
   (since=0, then bootstrap=true pages), skipping tombstones.
3. Compares: the same rows (by entity + key), the same versions, an empty
   outbox. "CONVERGED" = the phone and the server agree on every row.
"""

import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx

from app.core.config import settings

ADB = str(Path.home() / "Library/Android/sdk/platform-tools/adb")
API = "http://127.0.0.1:8004/api/v1"
PACKAGE = "co.bitfuse.momentum"

# entity -> (Room table, {API key name: column})
TABLES = {
    "HABIT": ("habits", {"id": "id"}),
    "HABIT_ENTRY": ("habit_entries", {"habitId": "habitId", "localDate": "localDate"}),
    "ROUTINE": ("routines", {"id": "id"}),
    "ROUTINE_ITEM": ("routine_items", {"id": "id"}),
    "ROUTINE_CHECK": ("routine_checks", {"itemId": "itemId", "localDate": "localDate"}),
    "GOAL": ("goals", {"id": "id"}),
    "GOAL_PROGRESS": ("goal_progress", {"goalId": "goalId", "periodStart": "periodStart"}),
    "SETTINGS": ("account_settings", {}),
}


def copy_phone_database() -> sqlite3.Connection:
    folder = Path(tempfile.mkdtemp())
    for suffix in ("", "-wal", "-shm"):
        command = [ADB, "exec-out", "run-as", PACKAGE, "cat", f"databases/momentum.db{suffix}"]
        (folder / f"momentum.db{suffix}").write_bytes(subprocess.run(command, capture_output=True).stdout)
    database = sqlite3.connect(folder / "momentum.db")
    database.row_factory = sqlite3.Row
    return database


def server_rows() -> tuple[dict, int]:
    http = httpx.Client(base_url=API, timeout=30)
    login = http.post("/auth/login", data={"username": "demo@momentum.app", "password": settings.demo_user_password})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    rows, since, first = {}, 0, True
    while True:
        params = {"since": since, "limit": 50} | ({} if first else {"bootstrap": "true"})
        page = http.get("/sync/changes", params=params, headers=headers).json()
        first = False
        for change in page["changes"]:
            key = (change["entity"], tuple(sorted(change["key"].items())))
            if change["deleted"]:
                rows.pop(key, None)  # later pages of a first download can carry deletions
            else:
                rows[key] = change["version"]
        since = page["nextSince"]
        if not page["hasMore"]:
            return rows, since


def phone_rows(database: sqlite3.Connection) -> dict:
    rows = {}
    for entity, (table, keys) in TABLES.items():
        for row in database.execute(f"SELECT * FROM {table}"):
            rows[(entity, tuple(sorted((name, row[column]) for name, column in keys.items())))] = row["version"]
    return rows


def main(queries: list[str]) -> None:
    database = copy_phone_database()
    server, counter = server_rows()
    phone = phone_rows(database)
    pending = database.execute("SELECT COUNT(*) FROM pending_mutations").fetchone()[0]
    cursor = database.execute("SELECT since FROM sync_state").fetchone()

    only_server = sorted(set(server) - set(phone))
    only_phone = sorted(set(phone) - set(server))
    other_version = sorted(key for key in set(server) & set(phone) if server[key] != phone[key])
    print(f"server rows {len(server)}, phone rows {len(phone)}, pending on phone {pending}, "
          f"phone cursor {cursor[0] if cursor else None}, server counter {counter}")  # fmt: skip
    print("only on server:", only_server[:5], "| only on phone:", only_phone[:5], "| version differs:", other_version[:5])
    print("CONVERGED" if not (only_server or only_phone or other_version) and pending == 0 else "NOT CONVERGED")
    for query in queries:
        print(query, "->", [tuple(row) for row in database.execute(query)])


if __name__ == "__main__":
    main(sys.argv[1:])
