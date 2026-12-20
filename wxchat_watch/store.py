"""SQLite 状态库：messages / targets / cursors / sync_runs。增量与全量都写这一份库。"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS targets (
  target_id TEXT PRIMARY KEY,
  kind TEXT,
  wxid TEXT,
  name TEXT,
  filter_wxid TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS messages (
  target_id TEXT NOT NULL,
  msg_key TEXT NOT NULL,
  server_id INTEGER,
  db TEXT,
  local_id INTEGER,
  ts INTEGER,
  time TEXT,
  sort_seq INTEGER,
  sender_id INTEGER,
  sender_wxid TEXT,
  sender TEXT,
  type TEXT,
  local_type INTEGER,
  content TEXT,
  first_seen_at TEXT,
  updated_at TEXT,
  PRIMARY KEY (target_id, msg_key)
);
CREATE INDEX IF NOT EXISTS idx_messages_ts ON messages(target_id, ts);
CREATE INDEX IF NOT EXISTS idx_messages_sender ON messages(target_id, sender_wxid);
CREATE INDEX IF NOT EXISTS idx_messages_server ON messages(target_id, server_id);
CREATE TABLE IF NOT EXISTS cursors (
  target_id TEXT PRIMARY KEY,
  last_ts INTEGER,
  last_time TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS sync_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT,
  finished_at TEXT,
  mode TEXT,
  target_id TEXT,
  window_start_ts INTEGER,
  window_end_ts INTEGER,
  fetched INTEGER,
  inserted INTEGER,
  updated INTEGER,
  unchanged INTEGER,
  wal_json TEXT,
  status TEXT,
  error TEXT
);
"""

MSG_FIELDS = ("msg_key", "server_id", "db", "local_id", "ts", "time", "sort_seq", "sender_id",
              "sender_wxid", "sender", "type", "local_type", "content")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def connect(db_path: str | os.PathLike) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(str(db_path))) or ".", exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def init_db(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)
    con.commit()


def upsert_target(con: sqlite3.Connection, target: dict) -> None:
    con.execute(
        "INSERT INTO targets(target_id, kind, wxid, name, filter_wxid, updated_at) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(target_id) DO UPDATE SET kind=excluded.kind, wxid=excluded.wxid, name=excluded.name, "
        "filter_wxid=excluded.filter_wxid, updated_at=excluded.updated_at",
        (target["target_id"], target.get("kind"), target.get("wxid"), target.get("name"),
         target.get("filter_wxid"), now_iso()),
    )


def upsert_messages(con: sqlite3.Connection, target_id: str, messages: list[dict]) -> tuple[int, int, int]:
    """按 (target_id, msg_key) upsert。返回 (inserted, updated, unchanged)。"""
    ts = now_iso()
    existing = {
        r["msg_key"]: r for r in con.execute(
            "SELECT msg_key, sender, type, sender_wxid, content FROM messages WHERE target_id=?", (target_id,))
    }
    inserted = updated = unchanged = 0
    for m in messages:
        old = existing.get(m["msg_key"])
        if old is None:
            con.execute(
                "INSERT INTO messages(target_id, msg_key, server_id, db, local_id, ts, time, sort_seq, sender_id, "
                "sender_wxid, sender, type, local_type, content, first_seen_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (target_id, m["msg_key"], m["server_id"], m["db"], m["local_id"], m["ts"], m["time"],
                 m["sort_seq"], m["sender_id"], m["sender_wxid"], m["sender"], m["type"], m["local_type"],
                 m["content"], ts, ts),
            )
            inserted += 1
        elif (old["content"] != m["content"] or old["type"] != m["type"] or old["sender"] != m["sender"]
              or old["sender_wxid"] != m["sender_wxid"]):
            con.execute(
                "UPDATE messages SET content=?, type=?, sender=?, sender_wxid=?, ts=?, time=?, sort_seq=?, "
                "updated_at=? WHERE target_id=? AND msg_key=?",
                (m["content"], m["type"], m["sender"], m["sender_wxid"], m["ts"], m["time"], m["sort_seq"],
                 ts, target_id, m["msg_key"]),
            )
            updated += 1
        else:
            unchanged += 1
    con.commit()
    return inserted, updated, unchanged


def get_cursor(con: sqlite3.Connection, target_id: str) -> dict | None:
    r = con.execute("SELECT * FROM cursors WHERE target_id=?", (target_id,)).fetchone()
    return dict(r) if r else None


def set_cursor(con: sqlite3.Connection, target_id: str, last_ts: int, last_time: str) -> None:
    con.execute(
        "INSERT INTO cursors(target_id, last_ts, last_time, updated_at) VALUES(?,?,?,?) "
        "ON CONFLICT(target_id) DO UPDATE SET last_ts=excluded.last_ts, last_time=excluded.last_time, "
        "updated_at=excluded.updated_at",
        (target_id, last_ts, last_time, now_iso()),
    )
    con.commit()


def start_run(con: sqlite3.Connection, mode: str, target_id: str | None,
              window_start_ts: int | None, window_end_ts: int | None) -> int:
    cur = con.execute(
        "INSERT INTO sync_runs(started_at, mode, target_id, window_start_ts, window_end_ts, status) "
        "VALUES(?,?,?,?,?,'running')",
        (now_iso(), mode, target_id, window_start_ts, window_end_ts),
    )
    con.commit()
    return int(cur.lastrowid)


def finish_run(con: sqlite3.Connection, run_id: int, *, fetched: int = 0, inserted: int = 0, updated: int = 0,
               unchanged: int = 0, wal_json: str | None = None, status: str = "ok",
               error: str | None = None) -> None:
    con.execute(
        "UPDATE sync_runs SET finished_at=?, fetched=?, inserted=?, updated=?, unchanged=?, wal_json=?, "
        "status=?, error=? WHERE id=?",
        (now_iso(), fetched, inserted, updated, unchanged, wal_json, status, error, run_id),
    )
    con.commit()


def load_messages(con: sqlite3.Connection, target_id: str) -> list[dict]:
    rows = con.execute(
        "SELECT msg_key, server_id, db, local_id, ts, time, sort_seq, sender_wxid, sender, type, local_type, content "
        "FROM messages WHERE target_id=? ORDER BY ts, sort_seq", (target_id,)
    ).fetchall()
    return [dict(r) for r in rows]


def message_count(con: sqlite3.Connection, target_id: str) -> int:
    return int(con.execute("SELECT count(*) FROM messages WHERE target_id=?", (target_id,)).fetchone()[0])
