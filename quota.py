import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from limits import DAILY_REQUESTS
WARSAW = ZoneInfo("Europe/Warsaw")


def quota(*, reserve=False):
    path = Path(os.environ.get("RAG_DATA_DIR", "data")) / "quota.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS usage (day TEXT PRIMARY KEY, used INTEGER NOT NULL)")
        if reserve:
            db.execute("BEGIN IMMEDIATE")
        day = datetime.now(WARSAW).date().isoformat()
        row = db.execute("SELECT used FROM usage WHERE day = ?", (day,)).fetchone()
        used = row[0] if row else 0
        accepted = not reserve or used < DAILY_REQUESTS
        if reserve and accepted:
            used += 1
            db.execute("""
                INSERT INTO usage(day, used) VALUES (?, ?)
                ON CONFLICT(day) DO UPDATE SET used = excluded.used
            """, (day, used))
    return {"remaining": max(0, DAILY_REQUESTS - used), "limit": DAILY_REQUESTS}, accepted
