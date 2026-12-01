"""
Does the iPhone hold exactly what the server holds? (Momentum iOS 8A)

    python -m scripts.compare_ios                                  (the booted simulator, demo account)
    python -m scripts.compare_ios "SELECT ZTITLE FROM ZHABITENTITY" (+ queries on the app's store)

The iOS twin of compare_phone.py (Android):

1. Copies the app's SwiftData store off the simulator. A simulator app's
   files are plain files on this Mac (`xcrun simctl get_app_container`),
   so no adb. SwiftData is Core Data underneath: SQLite in WAL mode, with
   Z-prefixed tables (ZHABITENTITY) and columns (ZVERSION), and UUIDs as
   16-byte BLOBs. The -wal and -shm files come too.
2. Downloads everything from GET /sync/changes as a NEW device would.
3. Compares: the same rows (by entity + key), the same versions, an empty outbox.
"""

import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from scripts.compare_phone import server_rows

BUNDLE_ID = "BitFuse.Momentum"
STORE = "Library/Application Support/Momentum-v2.store"

# entity -> (SwiftData table, {API key name: column})
TABLES = {
    "HABIT": ("ZHABITENTITY", {"id": "ZID"}),
    "HABIT_ENTRY": ("ZHABITENTRYENTITY", {"habitId": "ZHABITID", "localDate": "ZLOCALDATE"}),
    "ROUTINE": ("ZROUTINEENTITY", {"id": "ZID"}),
    "ROUTINE_ITEM": ("ZROUTINEITEMENTITY", {"id": "ZID"}),
    "ROUTINE_CHECK": ("ZROUTINECHECKENTITY", {"itemId": "ZITEMID", "localDate": "ZLOCALDATE"}),
    "GOAL": ("ZGOALENTITY", {"id": "ZID"}),
    "GOAL_PROGRESS": ("ZGOALPROGRESSENTITY", {"goalId": "ZGOALID", "periodStart": "ZPERIODSTART"}),
    "SETTINGS": ("ZACCOUNTSETTINGSENTITY", {}),
}


def copy_store(device: str = "booted") -> sqlite3.Connection:
    command = ["xcrun", "simctl", "get_app_container", device, BUNDLE_ID, "data"]
    container = Path(subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip())
    folder = Path(tempfile.mkdtemp())
    for suffix in ("", "-wal", "-shm"):
        source = container / f"{STORE}{suffix}"
        if source.exists():
            shutil.copy(source, folder / f"store{suffix}")
    database = sqlite3.connect(folder / "store")
    database.row_factory = sqlite3.Row
    return database


def text(value) -> str:
    """A UUID BLOB -> the API's lowercase text; anything else unchanged."""
    return str(uuid.UUID(bytes=value)) if isinstance(value, bytes) and len(value) == 16 else value


def phone_rows(database: sqlite3.Connection) -> dict:
    rows = {}
    for entity, (table, keys) in TABLES.items():
        for row in database.execute(f"SELECT * FROM {table}"):
            key = tuple(sorted((name, text(row[column])) for name, column in keys.items()))
            rows[(entity, key)] = row["ZVERSION"]
    return rows


def main(queries: list[str]) -> None:
    database = copy_store()
    server, counter = server_rows()
    phone = phone_rows(database)
    pending = database.execute("SELECT COUNT(*) FROM ZPENDINGMUTATIONENTITY").fetchone()[0]
    cursor = database.execute("SELECT ZSINCE FROM ZSYNCSTATEENTITY").fetchone()

    only_server = sorted(set(server) - set(phone))
    only_phone = sorted(set(phone) - set(server))
    other_version = sorted(key for key in set(server) & set(phone) if server[key] != phone[key])
    print(f"server rows {len(server)}, phone rows {len(phone)}, pending on phone {pending}, "
          f"phone cursor {cursor[0] if cursor else None}, server counter {counter}")  # fmt: skip
    print("only on server:", only_server[:5], "| only on phone:", only_phone[:5], "| version differs:", other_version[:5])
    print("CONVERGED" if not (only_server or only_phone or other_version) and pending == 0 else "NOT CONVERGED")
    for query in queries:
        print(query, "->", [tuple(text(value) for value in row) for row in database.execute(query)])


if __name__ == "__main__":
    main(sys.argv[1:])
