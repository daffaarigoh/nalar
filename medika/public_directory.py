"""Private, bounded index of public doctor schedules. No document fields."""
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path


class PublicDirectory:
    lifetime = timedelta(hours=24)

    def __init__(self, root: Path):
        self.path = root / "public-directory.sqlite3"

    @staticmethod
    def key(facility, city):
        return hashlib.sha256(f"{facility}\0{city}".encode()).hexdigest()

    def pages(self, key):
        if not self.path.is_file():
            return []
        now = datetime.now(timezone.utc)
        try:
            with closing(sqlite3.connect(self.path, timeout=0.2)) as db:
                rows = db.execute(
                    "SELECT checked, payload FROM schedules WHERE facility=? AND checked BETWEEN ? AND ? "
                    "ORDER BY checked DESC LIMIT 5",
                    (key, (now - self.lifetime).isoformat(), now.isoformat()),
                )
                return [(checked, json.loads(payload)) for checked, payload in rows]
        except (sqlite3.Error, ValueError):
            return []

    def save(self, key, checked, page):
        payload = json.dumps(page, ensure_ascii=False)
        if len(payload.encode()) > 512_000:
            return
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.path.touch(mode=0o600, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=0.2)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS schedules (facility TEXT, url TEXT, checked TEXT, "
                           "payload TEXT, PRIMARY KEY(facility,url))")
                db.execute("DELETE FROM schedules WHERE checked < ?",
                           ((datetime.now(timezone.utc) - self.lifetime).isoformat(),))
                db.execute("INSERT INTO schedules VALUES (?,?,?,?) ON CONFLICT(facility,url) DO UPDATE SET "
                           "checked=excluded.checked, payload=excluded.payload WHERE excluded.checked >= schedules.checked",
                           (key, page["url"], checked, payload))
                db.execute("DELETE FROM schedules WHERE rowid IN "
                           "(SELECT rowid FROM schedules ORDER BY checked DESC LIMIT -1 OFFSET 500)")
        except (OSError, sqlite3.Error):
            # A busy or unavailable index must not discard live evidence.
            return
