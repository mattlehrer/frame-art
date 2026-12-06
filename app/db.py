import sqlite3
import time
from contextlib import contextmanager

from . import artists, config

SCHEMA = """
CREATE TABLE IF NOT EXISTS works (
  id TEXT PRIMARY KEY, source TEXT, title TEXT, artist TEXT, date_text TEXT, year INTEGER,
  type TEXT, medium TEXT, tags TEXT, page_url TEXT, image_url TEXT, thumb_url TEXT,
  width INTEGER, height INTEGER, fit TEXT, can_fill INTEGER, crop_loss REAL,
  boost INTEGER, seen REAL
);
CREATE VIRTUAL TABLE IF NOT EXISTS works_fts USING fts5(
  title, artist, tags, medium, content='works', content_rowid='rowid',
  tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS works_ai AFTER INSERT ON works BEGIN
  INSERT INTO works_fts(rowid, title, artist, tags, medium)
  VALUES (new.rowid, new.title, new.artist, new.tags, new.medium);
END;
CREATE TRIGGER IF NOT EXISTS works_ad AFTER DELETE ON works BEGIN
  INSERT INTO works_fts(works_fts, rowid, title, artist, tags, medium)
  VALUES ('delete', old.rowid, old.title, old.artist, old.tags, old.medium);
END;
CREATE TRIGGER IF NOT EXISTS works_au AFTER UPDATE ON works BEGIN
  INSERT INTO works_fts(works_fts, rowid, title, artist, tags, medium)
  VALUES ('delete', old.rowid, old.title, old.artist, old.tags, old.medium);
  INSERT INTO works_fts(rowid, title, artist, tags, medium)
  VALUES (new.rowid, new.title, new.artist, new.tags, new.medium);
END;
-- Works already examined in slowly crawled sources, including rejected ones.
CREATE TABLE IF NOT EXISTS checked (id TEXT PRIMARY KEY, at REAL);
CREATE TABLE IF NOT EXISTS favorites (work_id TEXT PRIMARY KEY, added REAL);
CREATE TABLE IF NOT EXISTS history (
  id INTEGER PRIMARY KEY, work_id TEXT, layout TEXT, mat TEXT, pos REAL, shown_at REAL
);
-- Images this app put on the TV. Only these may ever be deleted from it.
CREATE TABLE IF NOT EXISTS uploads (
  content_id TEXT PRIMARY KEY, image_date TEXT, render_key TEXT, used_at REAL
);
-- Playlist 1 is Favorites, whose works live in the favorites table. Rules left empty follow the schedule.
CREATE TABLE IF NOT EXISTS playlists (id INTEGER PRIMARY KEY, name TEXT NOT NULL, every REAL, ordering TEXT);
INSERT OR IGNORE INTO playlists (id, name) VALUES (1, 'Favorites');
CREATE TABLE IF NOT EXISTS playlist_items (
  playlist_id INTEGER NOT NULL, work_id TEXT NOT NULL, added REAL NOT NULL, PRIMARY KEY (playlist_id, work_id)
);
-- Works a playlist's rotation skips, without removing them from the playlist.
CREATE TABLE IF NOT EXISTS left_out (playlist_id INTEGER NOT NULL, work_id TEXT NOT NULL, PRIMARY KEY (playlist_id, work_id));
-- Works to show next, in this order, ahead of what the rotation order would pick. Rows go as they are shown.
CREATE TABLE IF NOT EXISTS queue (
  playlist_id INTEGER NOT NULL, work_id TEXT NOT NULL, pos INTEGER NOT NULL, PRIMARY KEY (playlist_id, work_id)
);
-- How rotation shows one work. Empty columns mean the usual choice; excluded works are skipped.
CREATE TABLE IF NOT EXISTS rotation_prefs (
  work_id TEXT PRIMARY KEY, layout TEXT, mat TEXT, pos REAL, hold_hours REAL,
  excluded INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


@contextmanager
def connect():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.DATA_DIR / "frame.db", timeout=30)
    con.row_factory = sqlite3.Row
    con.create_function("artist_key", 1, artists.key, deterministic=True)
    try:
        with con:
            yield con
    finally:
        con.close()


def init():
    with connect() as con:
        con.execute("PRAGMA journal_mode=WAL")
        if "playlist_id" not in [r[1] for r in con.execute("PRAGMA table_info(queue)")] and \
                con.execute("SELECT 1 FROM sqlite_master WHERE name='queue'").fetchone():
            con.execute("DROP TABLE queue")  # from before playlists; it only ever held what was coming next
        con.executescript(SCHEMA)
        # "Left out" used to be one flag per work; now it belongs to a playlist (Favorites, then).
        con.execute("INSERT OR IGNORE INTO left_out SELECT 1, work_id FROM rotation_prefs WHERE excluded=1")
        con.execute("UPDATE rotation_prefs SET excluded=0 WHERE excluded=1")


def get_setting(key, default=None):
    with connect() as con:
        row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    with connect() as con:
        con.execute(
            "INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )


def get_work(work_id):
    with connect() as con:
        row = con.execute("SELECT * FROM works WHERE id=?", (work_id,)).fetchone()
    return dict(row) if row else None


def get_prefs(ids):
    ids = list(ids)
    with connect() as con:
        rows = con.execute("SELECT * FROM rotation_prefs WHERE work_id IN (%s)" % ",".join("?" * len(ids)), ids)
        return {r["work_id"]: dict(r) for r in rows}


COLUMNS = (
    "id source title artist date_text year type medium tags page_url image_url thumb_url "
    "width height fit can_fill crop_loss boost seen"
).split()


def upsert_works(works):
    now = time.time()
    sql = "INSERT INTO works ({}) VALUES ({}) ON CONFLICT(id) DO UPDATE SET {}".format(
        ",".join(COLUMNS),
        ",".join("?" * len(COLUMNS)),
        ",".join(f"{c}=excluded.{c}" for c in COLUMNS[1:]),
    )
    with connect() as con:
        con.executemany(sql, [[{**w, "seen": now}.get(c) for c in COLUMNS] for w in works])
