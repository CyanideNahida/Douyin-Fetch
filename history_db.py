"""Local download ledger. Database operations never modify downloaded files."""
import json
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path


class HistoryDB:
    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._ready = False

    @contextmanager
    def _connection(self):
        with self._lock, closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            if not self._ready:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS downloads (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        aweme_id TEXT NOT NULL, work_stem TEXT NOT NULL,
                        author TEXT NOT NULL, title TEXT NOT NULL, type TEXT NOT NULL,
                        folder TEXT NOT NULL, files_json TEXT NOT NULL,
                        file_count INTEGER NOT NULL, cover_path TEXT,
                        created_at REAL NOT NULL, updated_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS downloads_work
                        ON downloads(aweme_id, updated_at DESC, id DESC);
                    CREATE INDEX IF NOT EXISTS downloads_recent
                        ON downloads(updated_at DESC, id DESC);
                """)
                self._ready = True
            with db:
                yield db

    @staticmethod
    def _summary(row):
        if row is None:
            return None
        item = dict(row)
        item["files"] = json.loads(item.pop("files_json"))
        folder = Path(item["folder"])
        try:
            # A nonempty folder also covers files renamed in place.
            item["exists_on_disk"] = folder.is_dir() and any(folder.iterdir())
        except OSError:
            item["exists_on_disk"] = False
        return item

    def record(self, result):
        folder = Path(result["folder"])
        files = result.get("files") or []
        cover = result.get("cover")
        kind = "cover" if result.get("cover_only") else result["type"]
        with self._connection() as db:
            now = time.time()
            cursor = db.execute("""
                INSERT INTO downloads (aweme_id, work_stem, author, title, type, folder,
                    files_json, file_count, cover_path, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (str(result["aweme_id"]), result.get("work_stem") or folder.name,
                  result.get("author") or "", result.get("title") or "", kind, str(folder),
                  json.dumps(files, ensure_ascii=False), len(files),
                  str(folder / cover) if cover else None, now, now))
            return cursor.lastrowid

    def lookup_aweme_ids(self, aweme_ids):
        if not aweme_ids or not self.path.exists():
            return {}
        with self._connection() as db:
            rows = [db.execute("""
                SELECT * FROM downloads WHERE aweme_id = ?
                ORDER BY updated_at DESC, id DESC LIMIT 1
            """, (aid,)).fetchone() for aid in dict.fromkeys(map(str, aweme_ids))]
        return {row["aweme_id"]: self._summary(row) for row in rows if row}

    def list_recent(self, limit=100, query=""):
        term = query.strip()
        with self._connection() as db:
            rows = db.execute("""
                SELECT * FROM downloads WHERE ? = ''
                    OR instr(lower(author), lower(?)) OR instr(lower(title), lower(?))
                    OR instr(aweme_id, ?) OR instr(lower(work_stem), lower(?))
                ORDER BY updated_at DESC, id DESC LIMIT ?
            """, (term, term, term, term, term, max(0, int(limit)))).fetchall()
        return [self._summary(row) for row in rows]

    def count(self):
        with self._connection() as db:
            return db.execute("SELECT count(*) FROM downloads").fetchone()[0]

    def get(self, record_id):
        with self._connection() as db:
            row = db.execute("SELECT * FROM downloads WHERE id = ?", (record_id,)).fetchone()
        return self._summary(row)

    def delete(self, record_id):
        with self._connection() as db:
            return db.execute("DELETE FROM downloads WHERE id = ?", (record_id,)).rowcount > 0

    def clear(self):
        with self._connection() as db:
            return db.execute("DELETE FROM downloads").rowcount
