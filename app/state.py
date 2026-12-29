"""SQLite 状态：源游标、文件去重窗口、重试队列。"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path


class State:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._init()

    def _init(self):
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cursors (
                source TEXT PRIMARY KEY,
                last_msg_id INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS dedupe (
                key TEXT PRIMARY KEY,
                ts INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS retry_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                payload TEXT NOT NULL,
                tries INTEGER NOT NULL DEFAULT 0,
                ts INTEGER NOT NULL
            );
            """
        )
        self.conn.commit()

    # ---------- 游标 ----------
    def get_cursor(self, source) -> int:
        row = self.conn.execute("SELECT last_msg_id FROM cursors WHERE source=?", (str(source),)).fetchone()
        return row[0] if row else 0

    def set_cursor(self, source, msg_id: int):
        self.conn.execute(
            "INSERT INTO cursors(source, last_msg_id) VALUES(?,?) "
            "ON CONFLICT(source) DO UPDATE SET last_msg_id=excluded.last_msg_id",
            (str(source), msg_id),
        )
        self.conn.commit()

    # ---------- 去重 ----------
    def seen(self, key: str) -> bool:
        return self.conn.execute("SELECT 1 FROM dedupe WHERE key=?", (key,)).fetchone() is not None

    def mark(self, key: str, window: int = 500):
        self.conn.execute(
            "INSERT INTO dedupe(key, ts) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET ts=excluded.ts",
            (key, int(time.time())),
        )
        # 只保留最近 window 条
        self.conn.execute(
            "DELETE FROM dedupe WHERE key NOT IN (SELECT key FROM dedupe ORDER BY ts DESC LIMIT ?)",
            (window,),
        )
        self.conn.commit()

    # ---------- 重试队列 ----------
    def push_retry(self, payload: str):
        self.conn.execute("INSERT INTO retry_queue(payload, ts) VALUES(?,?)", (payload, int(time.time())))
        self.conn.commit()

    def pop_retry(self):
        return self.conn.execute("SELECT id, payload, tries FROM retry_queue ORDER BY id LIMIT 1").fetchone()

    def drop_retry(self, row_id: int):
        self.conn.execute("DELETE FROM retry_queue WHERE id=?", (row_id,))
        self.conn.commit()

    def bump_retry(self, row_id: int):
        self.conn.execute("UPDATE retry_queue SET tries=tries+1, ts=? WHERE id=?", (int(time.time()), row_id))
        self.conn.commit()

    def trim_retry(self, limit: int):
        self.conn.execute(
            "DELETE FROM retry_queue WHERE id NOT IN (SELECT id FROM retry_queue ORDER BY id DESC LIMIT ?)",
            (limit,),
        )
        self.conn.commit()

    def close(self):
        self.conn.close()
