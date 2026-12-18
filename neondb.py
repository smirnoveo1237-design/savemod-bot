"""Neon (Postgres) — постоянное хранилище истории чатов.

Локальный SQLite теряется при перезапуске контейнера (Render), поэтому всё
важное пишем ещё и в Neon: обычную переписку, удалённые и изменённые
сообщения.

DSN берётся из `DATABASE_URL` (или `NEON_DATABASE_URL`). Если переменная не
задана, модуль молча выключен: бот продолжает работать на SQLite.

Все функции синхронные — вызывать их из async-кода через `asyncio.to_thread`
(в savemod_bot для этого есть helper `neon_call`). Ошибки не пробрасываются:
Neon не должен ронять бота.
"""

from __future__ import annotations

import logging
import os

log = logging.getLogger("savemod.neon")

def _dsn() -> str:
    """DSN читаем при вызове: .env загружается уже после импорта модуля."""
    return (os.getenv("DATABASE_URL") or os.getenv("NEON_DATABASE_URL") or "").strip()

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_history (
    id              BIGSERIAL PRIMARY KEY,
    chat_id         BIGINT NOT NULL,
    owner_id        BIGINT,
    sender_id       BIGINT,
    sender_name     TEXT,
    sender_username TEXT,
    text            TEXT,
    message_id      BIGINT,
    deleted         BOOLEAN DEFAULT FALSE,
    created_at      TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_neon_history_chat
    ON chat_history(chat_id, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_neon_history_msg
    ON chat_history(chat_id, message_id) WHERE message_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS deleted_messages (
    id          BIGSERIAL PRIMARY KEY,
    chat_id     BIGINT,
    owner_id    BIGINT,
    user_id     BIGINT,
    user_name   TEXT,
    username    TEXT,
    text        TEXT,
    message_id  BIGINT,
    deleted_at  TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_neon_deleted_chat
    ON deleted_messages(chat_id, id DESC);

CREATE TABLE IF NOT EXISTS edited_messages (
    id          BIGSERIAL PRIMARY KEY,
    chat_id     BIGINT,
    owner_id    BIGINT,
    user_id     BIGINT,
    user_name   TEXT,
    username    TEXT,
    message_id  BIGINT,
    old_text    TEXT,
    new_text    TEXT,
    edited_at   TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_neon_edited_chat
    ON edited_messages(chat_id, id DESC);

CREATE TABLE IF NOT EXISTS mtproto_sessions (
    name           TEXT PRIMARY KEY,
    user_id        BIGINT,
    session_string TEXT NOT NULL,
    updated_at     TIMESTAMPTZ DEFAULT NOW()
);
"""

_pool = None
_schema_ready = False


def enabled() -> bool:
    return bool(_dsn())


def _get_pool():
    global _pool
    if _pool is not None:
        return _pool
    from psycopg_pool import ConnectionPool

    _pool = ConnectionPool(
        _dsn(),
        min_size=1,
        max_size=4,
        timeout=15,
        open=True,
        kwargs={"autocommit": True},
    )
    return _pool


def _rows(sql: str, params: tuple = ()) -> list[dict]:
    if not enabled():
        return []
    try:
        with _get_pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                if cur.description is None:
                    return []
                cols = [d.name for d in cur.description]
                return [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception as e:  # noqa: BLE001
        log.warning("Neon запрос не выполнен: %s", e)
        return []


def init_schema() -> bool:
    """Создаёт таблицы при старте. True — Neon доступен и готов."""
    global _schema_ready
    if not enabled():
        return False
    try:
        with _get_pool().connection() as conn:
            conn.execute(SCHEMA)
        _schema_ready = True
        log.info("Neon: схема готова")
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("Neon недоступен (%s) — работаем на локальном SQLite", e)
        return False


# ============================================================
# WRITE
# ============================================================

def save_history(chat_id: int, owner_id: int | None, sender_id: int | None,
                 sender_name: str, sender_username: str | None, text: str,
                 message_id: int | None) -> None:
    _rows(
        "INSERT INTO chat_history (chat_id, owner_id, sender_id, sender_name, "
        "sender_username, text, message_id) VALUES (%s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (chat_id, message_id) WHERE message_id IS NOT NULL DO NOTHING",
        (chat_id, owner_id, sender_id, (sender_name or "")[:64],
         (sender_username or "")[:64] or None, (text or "")[:1000], message_id),
    )


def mark_deleted(chat_id: int, message_id: int) -> None:
    _rows(
        "UPDATE chat_history SET deleted = TRUE "
        "WHERE chat_id = %s AND message_id = %s",
        (chat_id, message_id),
    )


def update_history_text(chat_id: int, message_id: int, text: str) -> None:
    """Последняя версия текста — так история показывает актуальное сообщение."""
    _rows(
        "UPDATE chat_history SET text = %s "
        "WHERE chat_id = %s AND message_id = %s",
        ((text or "")[:1000], chat_id, message_id),
    )


def save_deleted(chat_id: int, owner_id: int | None, user_id: int | None,
                 user_name: str, username: str | None, text: str,
                 message_id: int | None) -> None:
    _rows(
        "INSERT INTO deleted_messages (chat_id, owner_id, user_id, user_name, "
        "username, text, message_id) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (chat_id, owner_id, user_id, (user_name or "")[:64],
         (username or "")[:64] or None, (text or "")[:4000], message_id),
    )


def save_mtproto_session(name: str, session_string: str,
                         user_id: int | None = None) -> bool:
    """Постоянное хранение строки сессии Pyrogram (переживает перезапуск)."""
    if not enabled() or not name or not session_string:
        return False
    rows = _rows(
        "INSERT INTO mtproto_sessions (name, user_id, session_string, updated_at) "
        "VALUES (%s, %s, %s, NOW()) "
        "ON CONFLICT (name) DO UPDATE SET user_id = EXCLUDED.user_id, "
        "session_string = EXCLUDED.session_string, updated_at = NOW() "
        "RETURNING name",
        (name, user_id, session_string),
    )
    return bool(rows)


def save_edit(chat_id: int, owner_id: int | None, user_id: int | None,
              user_name: str, username: str | None, message_id: int | None,
              old_text: str, new_text: str) -> None:
    _rows(
        "INSERT INTO edited_messages (chat_id, owner_id, user_id, user_name, "
        "username, message_id, old_text, new_text) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (chat_id, owner_id, user_id, (user_name or "")[:64],
         (username or "")[:64] or None, message_id,
         (old_text or "")[:4000], (new_text or "")[:4000]),
    )


# ============================================================
# READ
# ============================================================

def _fmt(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        r = dict(r)
        for key in ("created_at", "deleted_at", "edited_at"):
            if r.get(key) is not None:
                r[key] = r[key].strftime("%Y-%m-%d %H:%M:%S")
        r.setdefault("sender_name", r.get("user_name"))
        r.setdefault("message_id", None)
        r.setdefault("deleted", False)
        out.append(r)
    return out


def get_deleted(chat_id: int | None, limit: int = 20) -> list[dict]:
    if chat_id is None:
        rows = _rows(
            "SELECT chat_id, user_id, user_name, username, text, message_id, "
            "deleted_at FROM deleted_messages ORDER BY id DESC LIMIT %s",
            (limit,),
        )
    else:
        rows = _rows(
            "SELECT chat_id, user_id, user_name, username, text, message_id, "
            "deleted_at FROM deleted_messages WHERE chat_id = %s "
            "ORDER BY id DESC LIMIT %s",
            (chat_id, limit),
        )
    return _fmt(rows)


def get_edited(chat_id: int | None, limit: int = 20) -> list[dict]:
    if chat_id is None:
        rows = _rows(
            "SELECT chat_id, user_id, user_name, username, message_id, old_text, "
            "new_text, edited_at FROM edited_messages ORDER BY id DESC LIMIT %s",
            (limit,),
        )
    else:
        rows = _rows(
            "SELECT chat_id, user_id, user_name, username, message_id, old_text, "
            "new_text, edited_at FROM edited_messages WHERE chat_id = %s "
            "ORDER BY id DESC LIMIT %s",
            (chat_id, limit),
        )
    return _fmt(rows)


def get_history(chat_id: int, limit: int = 500) -> list[dict]:
    rows = _rows(
        "SELECT sender_id, sender_name, sender_username, text, created_at, "
        "message_id, deleted FROM chat_history WHERE chat_id = %s "
        "ORDER BY id DESC LIMIT %s",
        (chat_id, limit),
    )
    return list(reversed(_fmt(rows)))


def get_last_chat(owner_id: int) -> int | None:
    rows = _rows(
        "SELECT chat_id FROM chat_history WHERE owner_id = %s "
        "ORDER BY id DESC LIMIT 1",
        (owner_id,),
    )
    return int(rows[0]["chat_id"]) if rows else None


def get_deleted_ids(chat_id: int) -> set[int]:
    rows = _rows(
        "SELECT message_id FROM chat_history "
        "WHERE chat_id = %s AND deleted = TRUE AND message_id IS NOT NULL",
        (chat_id,),
    )
    return {int(r["message_id"]) for r in rows}


def get_mtproto_sessions() -> list[dict]:
    """Все сохранённые сессии MTProto, свежие первыми."""
    return _rows(
        "SELECT name, user_id, session_string, updated_at "
        "FROM mtproto_sessions ORDER BY updated_at DESC"
    )


def get_history_row(chat_id: int, message_id: int) -> dict | None:
    rows = _rows(
        "SELECT sender_id, sender_name, sender_username, text, created_at "
        "FROM chat_history WHERE chat_id = %s AND message_id = %s "
        "ORDER BY id DESC LIMIT 1",
        (chat_id, message_id),
    )
    return _fmt(rows)[0] if rows else None


def stats() -> dict:
    if not enabled():
        return {}
    row = _rows(
        "SELECT (SELECT COUNT(*) FROM chat_history) AS messages, "
        "(SELECT COUNT(*) FROM deleted_messages) AS deleted, "
        "(SELECT COUNT(*) FROM edited_messages) AS edited"
    )
    return row[0] if row else {}
