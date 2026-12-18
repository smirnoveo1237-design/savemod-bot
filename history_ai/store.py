"""Хранилище кэша анализа, summaries и сохранённых отчётов (SQLite).

Используется та же база, что и у бота (savemod.db). Все методы безопасны:
ошибки БД не роняют анализ (возвращают None / пишут в лог).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
from datetime import datetime

log = logging.getLogger("savemod.history_ai.store")

SCHEMA = """
CREATE TABLE IF NOT EXISTS history_ai_cache (
    cache_key  TEXT PRIMARY KEY,
    chat_id    INTEGER,
    kind       TEXT,
    payload    TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_hai_cache_chat ON history_ai_cache(chat_id, kind);

CREATE TABLE IF NOT EXISTS history_ai_memory (
    chat_id    INTEGER NOT NULL,
    period_key TEXT NOT NULL,
    summary    TEXT NOT NULL,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (chat_id, period_key)
);

CREATE TABLE IF NOT EXISTS history_ai_reports (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER,
    owner_id   INTEGER,
    kind       TEXT,
    text       TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_hai_reports_chat ON history_ai_reports(chat_id, id DESC);
"""


class AnalysisStore:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._ready = False
        try:
            self._ensure()
        except Exception as exc:  # noqa: BLE001
            log.warning("history_ai store init: %s", exc)

    def _conn(self) -> sqlite3.Connection:
        parent = os.path.dirname(os.path.abspath(self.db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        c = sqlite3.connect(self.db_path, timeout=15)
        c.row_factory = sqlite3.Row
        return c

    def _ensure(self):
        with self._lock:
            with self._conn() as c:
                c.executescript(SCHEMA)
            self._ready = True

    @staticmethod
    def make_key(*parts) -> str:
        raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    # --- кэш результатов ИИ -------------------------------------------------
    def get_cache(self, cache_key: str):
        try:
            with self._conn() as c:
                row = c.execute(
                    "SELECT payload FROM history_ai_cache WHERE cache_key = ?",
                    (cache_key,),
                ).fetchone()
            return json.loads(row["payload"]) if row else None
        except Exception as exc:  # noqa: BLE001
            log.debug("cache get: %s", exc)
            return None

    def set_cache(self, cache_key: str, payload, chat_id=None, kind="") -> None:
        try:
            with self._conn() as c:
                c.execute(
                    "INSERT INTO history_ai_cache(cache_key, chat_id, kind, payload, created_at) "
                    "VALUES(?,?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET "
                    "payload=excluded.payload, created_at=excluded.created_at",
                    (cache_key, chat_id, kind, json.dumps(payload, ensure_ascii=False),
                     datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                )
        except Exception as exc:  # noqa: BLE001
            log.debug("cache set: %s", exc)

    def clear_chat_cache(self, chat_id: int) -> int:
        try:
            with self._conn() as c:
                cur = c.execute("DELETE FROM history_ai_cache WHERE chat_id = ?", (chat_id,))
                return cur.rowcount or 0
        except Exception:
            return 0

    # --- контекстная память по периодам ------------------------------------
    def save_summary(self, chat_id: int, period_key: str, summary) -> None:
        try:
            with self._conn() as c:
                c.execute(
                    "INSERT INTO history_ai_memory(chat_id, period_key, summary, updated_at) "
                    "VALUES(?,?,?,?) ON CONFLICT(chat_id, period_key) DO UPDATE SET "
                    "summary=excluded.summary, updated_at=excluded.updated_at",
                    (chat_id, str(period_key), json.dumps(summary, ensure_ascii=False),
                     datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                )
        except Exception as exc:  # noqa: BLE001
            log.debug("save_summary: %s", exc)

    def get_summary(self, chat_id: int, period_key: str):
        try:
            with self._conn() as c:
                row = c.execute(
                    "SELECT summary FROM history_ai_memory WHERE chat_id = ? AND period_key = ?",
                    (chat_id, str(period_key)),
                ).fetchone()
            return json.loads(row["summary"]) if row else None
        except Exception:
            return None

    def list_summaries(self, chat_id: int, limit: int = 20) -> list[dict]:
        try:
            with self._conn() as c:
                rows = c.execute(
                    "SELECT period_key, summary, updated_at FROM history_ai_memory "
                    "WHERE chat_id = ? ORDER BY period_key DESC LIMIT ?",
                    (chat_id, int(limit)),
                ).fetchall()
            out = []
            for r in rows:
                try:
                    s = json.loads(r["summary"])
                except Exception:
                    s = {}
                out.append({"period_key": r["period_key"], "summary": s,
                            "updated_at": r["updated_at"]})
            return list(reversed(out))
        except Exception:
            return []

    # --- последние отчёты (для export) --------------------------------------
    def save_report(self, chat_id: int, owner_id, kind: str, text: str) -> None:
        try:
            with self._conn() as c:
                c.execute(
                    "INSERT INTO history_ai_reports(chat_id, owner_id, kind, text) VALUES(?,?,?,?)",
                    (chat_id, owner_id, kind, text),
                )
                # Держим только последние 20 отчётов на чат
                c.execute(
                    "DELETE FROM history_ai_reports WHERE chat_id = ? AND id NOT IN "
                    "(SELECT id FROM history_ai_reports WHERE chat_id = ? ORDER BY id DESC LIMIT 20)",
                    (chat_id, chat_id),
                )
        except Exception as exc:  # noqa: BLE001
            log.debug("save_report: %s", exc)

    def last_report(self, chat_id: int, kind: str | None = None) -> dict | None:
        try:
            with self._conn() as c:
                if kind:
                    row = c.execute(
                        "SELECT kind, text, created_at FROM history_ai_reports "
                        "WHERE chat_id = ? AND kind = ? ORDER BY id DESC LIMIT 1",
                        (chat_id, kind),
                    ).fetchone()
                else:
                    row = c.execute(
                        "SELECT kind, text, created_at FROM history_ai_reports "
                        "WHERE chat_id = ? ORDER BY id DESC LIMIT 1",
                        (chat_id,),
                    ).fetchone()
            return dict(row) if row else None
        except Exception:
            return None
