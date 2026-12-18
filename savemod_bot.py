import asyncio
import ast
import hashlib
import hmac
import html
import json
import logging
import operator
import os
import random
import re
import secrets
import shutil
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from io import BytesIO
from urllib.parse import quote, urlparse

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import ErrorEvent
from aiogram.filters import Command
from aiogram.types import (
    BusinessConnection,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)
from aiogram.types import BusinessMessagesDeleted
from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageEnhance, ImageFont

import neondb
import history_ai

# --- Кодировка вывода: без этого бот падает на Windows (cp1251) ---
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# override=True: ключи из .env должны побеждать системные переменные
# (в окружении может лежать старый/истёкший GROQ_API_KEY)
load_dotenv(override=True)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "savemod.db")
LOG_PATH = os.path.join(BASE_DIR, "savemod.log")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_PATH, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger("savemod")

# ============================================================
# CONFIG
# ============================================================

TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
# Второй ключ — когда у первого кончилась квота
GEMINI_KEYS = [k for k in (GEMINI_API_KEY, os.getenv("GEMINI_API_KEY_2", "").strip()) if k]
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash").strip()

# Список моделей для авто-фоллбэка: если основная недоступна/переполнена,
# бот автоматически переключится на следующую рабочую.
GEMINI_MODELS = [
    m.strip()
    for m in os.getenv("GEMINI_MODELS", f"{GEMINI_MODEL},gemini-3.6-flash,gemini-3.5-flash-lite").split(",")
    if m.strip()
]

if not TOKEN:
    log.error("BOT_TOKEN не задан в .env")
    raise SystemExit(1)

bot = Bot(token=TOKEN)
dp = Dispatcher()

# Кэш сообщений для восстановления удалённых (Telegram не присылает текст удалённых)
message_cache: dict[tuple[int, int], dict] = {}

# Состояние входа в MTProto (.login -> .code) по id владельца
pending_mtproto_login: dict[int, dict] = {}

# Web App вход в MTProto: одноразовые ссылки-токены и открытые сессии входа
MT_LOGIN_TTL = 900
_web_login_tokens: dict[str, tuple[int, float]] = {}
pending_web_login: dict[str, dict] = {}

# ============================================================
# DATABASE
# ============================================================

def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS business_connections (
                user_id       INTEGER PRIMARY KEY,
                connection_id TEXT,
                is_enabled    INTEGER DEFAULT 1,
                created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS afk_users (
                user_id INTEGER PRIMARY KEY,
                message TEXT,
                set_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS stats (
                user_id      INTEGER PRIMARY KEY,
                commands_used INTEGER DEFAULT 0,
                last_active  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS games (
                user_id    INTEGER PRIMARY KEY,
                game_data  TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS notes (
                user_id    INTEGER,
                note_id    INTEGER,
                note_text  TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, note_id)
            );
            CREATE TABLE IF NOT EXISTS reminders (
                user_id       INTEGER,
                reminder_id   INTEGER,
                reminder_text TEXT,
                chat_id       INTEGER,
                remind_at     TEXT,
                created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, reminder_id)
            );
            CREATE TABLE IF NOT EXISTS muted_users (
                user_id  INTEGER,
                chat_id  INTEGER,
                muted_by INTEGER,
                muted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, chat_id)
            );
            CREATE TABLE IF NOT EXISTS chat_settings (
                chat_id  INTEGER PRIMARY KEY,
                antimute INTEGER DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id INTEGER PRIMARY KEY,
                kawaii  INTEGER DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS autoresponder (
                chat_id   INTEGER PRIMARY KEY,
                is_active INTEGER DEFAULT 0,
                response  TEXT DEFAULT '',
                pattern   TEXT DEFAULT '',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS chat_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                owner_id INTEGER,
                sender_id INTEGER,
                sender_name TEXT,
                text TEXT,
                message_id INTEGER,
                deleted INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_history_chat
                ON chat_history(chat_id, id);
            CREATE TABLE IF NOT EXISTS instant_reply (
                user_id INTEGER PRIMARY KEY,
                is_active INTEGER DEFAULT 0,
                response TEXT DEFAULT '',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS deleted_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                owner_id INTEGER,
                user_id INTEGER,
                user_name TEXT,
                username TEXT,
                text TEXT,
                message_id INTEGER,
                deleted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS edited_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                owner_id INTEGER,
                user_id INTEGER,
                user_name TEXT,
                username TEXT,
                message_id INTEGER,
                old_text TEXT,
                new_text TEXT,
                edited_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS fun_stats (
                user_id INTEGER PRIMARY KEY,
                games_won INTEGER DEFAULT 0,
                games_played INTEGER DEFAULT 0,
                jokes_sent INTEGER DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS wordle_state (
                user_id INTEGER PRIMARY KEY,
                word TEXT,
                attempts INTEGER DEFAULT 0,
                history TEXT DEFAULT '[]',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS hangman_state (
                user_id INTEGER PRIMARY KEY,
                word TEXT,
                guessed TEXT DEFAULT '[]',
                wrong INTEGER DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS memory_state (
                user_id INTEGER PRIMARY KEY,
                cards TEXT,
                revealed TEXT DEFAULT '[]',
                matched TEXT DEFAULT '[]',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS battle_state (
                user_id INTEGER PRIMARY KEY,
                hp_player INTEGER DEFAULT 100,
                hp_bot INTEGER DEFAULT 100,
                turn TEXT DEFAULT 'player',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS schedule_items (
                user_id   INTEGER NOT NULL,
                item_id   INTEGER NOT NULL,
                day_of_week INTEGER NOT NULL,
                time      TEXT NOT NULL,
                subject   TEXT NOT NULL,
                note      TEXT DEFAULT '',
                PRIMARY KEY (user_id, item_id)
            );
            CREATE TABLE IF NOT EXISTS schedule_settings (
                user_id        INTEGER PRIMARY KEY,
                chat_id        INTEGER,
                morning_time   TEXT DEFAULT '07:00',
                evening_time   TEXT DEFAULT '20:00',
                enabled        INTEGER DEFAULT 1,
                vacation       INTEGER DEFAULT 0,
                changes        TEXT DEFAULT '',
                changes_date   TEXT DEFAULT '',
                last_morning   TEXT DEFAULT '',
                last_evening   TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS feature_settings (
                user_id    INTEGER NOT NULL,
                feature    TEXT NOT NULL,
                data       TEXT DEFAULT '{}',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, feature)
            );
            CREATE TABLE IF NOT EXISTS ai_chain (
                id         INTEGER PRIMARY KEY,
                chain      TEXT DEFAULT '[]',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        # Миграции старых баз: добавляем колонки, если их ещё нет
        for _table, _col, _decl in (
            ("chat_history", "message_id", "INTEGER"),
            ("chat_history", "deleted", "INTEGER DEFAULT 0"),
            ("chat_history", "sender_username", "TEXT"),
            ("deleted_messages", "message_id", "INTEGER"),
            ("deleted_messages", "username", "TEXT"),
            ("deleted_messages", "owner_id", "INTEGER"),
        ):
            _cols = {r[1] for r in conn.execute(f"PRAGMA table_info({_table})").fetchall()}
            if _col not in _cols:
                conn.execute(f"ALTER TABLE {_table} ADD COLUMN {_col} {_decl}")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_history_msg "
            "ON chat_history(chat_id, message_id)"
        )
    log.info("БД готова: %s", DB_PATH)


init_db()
# Neon (Postgres) — постоянное хранилище истории; без DATABASE_URL выключен
NEON_READY = neondb.init_schema()


async def neon_call(fn, *args, **kwargs):
    """Вызов функции Neon в отдельном потоке. Ошибки только пишем в лог."""
    if not neondb.enabled():
        return None
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except Exception as e:
        log.warning("Neon: %s", e)
        return None


def tg_user_link(user_id: int | None, username: str | None = None,
                 name: str = "") -> str:
    """HTML-ссылка на личный чат с человеком."""
    uname = (username or "").lstrip("@").strip()
    title = (name or (f"@{uname}" if uname else str(user_id or "?"))).strip()
    title = html.escape(title)
    if uname:
        return f'<a href="https://t.me/{uname}">{title}</a>'
    if user_id:
        return f'<a href="tg://user?id={int(user_id)}">{title}</a>'
    return title


def md_user_link(user_id: int | None, username: str | None = None,
                 name: str = "") -> str:
    """Markdown-ссылка на личный чат (для отчётов .deleted / .edits)."""
    uname = (username or "").lstrip("@").strip()
    title = (name or (f"@{uname}" if uname else str(user_id or "?"))).strip()
    if uname:
        return f"[{title}](https://t.me/{uname})"
    if user_id:
        return f"[{title}](tg://user?id={int(user_id)})"
    return title


def tg_chat_link(chat_id: int | None, title: str = "открыть чат") -> str:
    if not chat_id:
        return title
    if chat_id > 0:
        return f'<a href="tg://user?id={int(chat_id)}">{title}</a>'
    return f'<a href="https://t.me/c/{abs(int(chat_id))}">{title}</a>'


def _deleted_entry(m, show_chat: bool = False) -> str:
    """Строка отчёта об удалённом сообщении (имя — со ссылкой на ЛС)."""
    d = dict(m)
    name = d.get("user_name") or "?"
    link = md_user_link(d.get("user_id"), d.get("username"), name)
    when = (d.get("deleted_at") or "?")[:16]
    body = (d.get("text") or "").replace("\n", " ")[:70]
    head = f"👤 {link}"
    if show_chat:
        head = f"💬 chat {d.get('chat_id')} | " + head
    return f"{head}: {body}\n   ⏱ {when}\n\n"


def _edited_entry(m, show_chat: bool = False) -> str:
    """Строка отчёта об изменённом сообщении (было → стало)."""
    d = dict(m)
    name = d.get("user_name") or "?"
    link = md_user_link(d.get("user_id"), d.get("username"), name)
    when = (d.get("edited_at") or "?")[:16]
    before = (d.get("old_text") or "").replace("\n", " ")[:60] or "(не сохранено)"
    after = (d.get("new_text") or "").replace("\n", " ")[:60] or "(пусто)"
    head = f"👤 {link}"
    if show_chat:
        head = f"💬 chat {d.get('chat_id')} | " + head
    return (f"{head}\n   было: {before}\n   стало: {after}\n   ⏱ {when}\n\n")


# --- business_connections ---
def save_connection(user_id: int, conn_id: str):
    with db() as c:
        c.execute(
            "REPLACE INTO business_connections (user_id, connection_id, is_enabled) VALUES (?, ?, 1)",
            (user_id, conn_id),
        )


def remove_connection(user_id: int):
    with db() as c:
        c.execute("UPDATE business_connections SET is_enabled = 0 WHERE user_id = ?", (user_id,))


def get_connection(user_id: int):
    with db() as c:
        row = c.execute(
            "SELECT connection_id FROM business_connections WHERE user_id = ? AND is_enabled = 1",
            (user_id,),
        ).fetchone()
        return row["connection_id"] if row else None


def get_owner_by_connection(conn_id: str):
    """Владелец Business-подключения по его connection_id."""
    if not conn_id:
        return None
    with db() as c:
        row = c.execute(
            "SELECT user_id FROM business_connections WHERE connection_id = ? AND is_enabled = 1",
            (conn_id,),
        ).fetchone()
        return row["user_id"] if row else None


# --- stats ---
def update_stats(user_id: int):
    with db() as c:
        c.execute(
            "INSERT INTO stats (user_id, commands_used, last_active) VALUES (?, 1, CURRENT_TIMESTAMP) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "commands_used = commands_used + 1, last_active = CURRENT_TIMESTAMP",
            (user_id,),
        )


def get_stats(user_id: int):
    with db() as c:
        row = c.execute(
            "SELECT commands_used, last_active FROM stats WHERE user_id = ?", (user_id,)
        ).fetchone()
        return (row["commands_used"], row["last_active"]) if row else (0, None)


# --- afk ---
def set_afk(user_id: int, message: str):
    with db() as c:
        c.execute("REPLACE INTO afk_users (user_id, message) VALUES (?, ?)", (user_id, message))


def remove_afk(user_id: int):
    with db() as c:
        c.execute("DELETE FROM afk_users WHERE user_id = ?", (user_id,))


def get_afk(user_id: int):
    with db() as c:
        row = c.execute("SELECT message, set_at FROM afk_users WHERE user_id = ?", (user_id,)).fetchone()
        return (row["message"], row["set_at"]) if row else None


# --- games ---
def save_game(user_id: int, data: dict):
    with db() as c:
        c.execute(
            "REPLACE INTO games (user_id, game_data, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
            (user_id, json.dumps(data)),
        )


def get_game(user_id: int):
    with db() as c:
        row = c.execute("SELECT game_data FROM games WHERE user_id = ?", (user_id,)).fetchone()
        return json.loads(row["game_data"]) if row else None


def delete_game(user_id: int):
    with db() as c:
        c.execute("DELETE FROM games WHERE user_id = ?", (user_id,))


# --- notes ---
def save_note(user_id: int, text: str) -> int:
    with db() as c:
        row = c.execute("SELECT MAX(note_id) AS m FROM notes WHERE user_id = ?", (user_id,)).fetchone()
        note_id = (row["m"] or 0) + 1
        c.execute(
            "INSERT INTO notes (user_id, note_id, note_text) VALUES (?, ?, ?)", (user_id, note_id, text)
        )
        return note_id


def get_notes(user_id: int):
    with db() as c:
        return c.execute(
            "SELECT note_id, note_text, created_at FROM notes WHERE user_id = ? ORDER BY note_id",
            (user_id,),
        ).fetchall()


def delete_note(user_id: int, note_id: int):
    with db() as c:
        c.execute("DELETE FROM notes WHERE user_id = ? AND note_id = ?", (user_id, note_id))


# --- reminders ---
def save_reminder(user_id: int, chat_id: int, text: str, remind_at: datetime) -> int:
    with db() as c:
        row = c.execute(
            "SELECT MAX(reminder_id) AS m FROM reminders WHERE user_id = ?", (user_id,)
        ).fetchone()
        rid = (row["m"] or 0) + 1
        c.execute(
            "INSERT INTO reminders (user_id, reminder_id, reminder_text, chat_id, remind_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, rid, text, chat_id, remind_at.isoformat()),
        )
        return rid


def get_reminders(user_id: int):
    with db() as c:
        return c.execute(
            "SELECT reminder_id, reminder_text, remind_at FROM reminders WHERE user_id = ? ORDER BY remind_at",
            (user_id,),
        ).fetchall()


def delete_reminder(user_id: int, reminder_id: int):
    with db() as c:
        c.execute("DELETE FROM reminders WHERE user_id = ? AND reminder_id = ?", (user_id, reminder_id))


def get_due_reminders():
    with db() as c:
        return c.execute(
            "SELECT * FROM reminders WHERE remind_at <= ?", (datetime.now().isoformat(),)
        ).fetchall()


# --- schedule ---
DAYS_RU = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
DAY_ALIASES = {
    "пн": 0, "понедельник": 0, "mon": 0, "monday": 0,
    "вт": 1, "вторник": 1, "tue": 1, "tuesday": 1,
    "ср": 2, "среда": 2, "wed": 2, "wednesday": 2,
    "чт": 3, "четверг": 3, "thu": 3, "thursday": 3,
    "пт": 4, "пятница": 4, "fri": 4, "friday": 4,
    "сб": 5, "суббота": 5, "sat": 5, "saturday": 5,
    "вс": 6, "воскресенье": 6, "sun": 6, "sunday": 6,
}


def parse_day(s: str):
    s = s.lower().strip()
    if s in DAY_ALIASES:
        return DAY_ALIASES[s]
    if s.isdigit() and 0 <= int(s) <= 6:
        return int(s)
    if s == "today" or s == "сегодня":
        return datetime.now().weekday()
    if s == "tomorrow" or s == "завтра":
        return (datetime.now() + timedelta(days=1)).weekday()
    return None


def get_schedule_settings(user_id: int):
    with db() as c:
        row = c.execute("SELECT * FROM schedule_settings WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            c.execute("INSERT INTO schedule_settings (user_id) VALUES (?)", (user_id,))
            row = c.execute("SELECT * FROM schedule_settings WHERE user_id = ?", (user_id,)).fetchone()
        return row


def save_schedule_settings(user_id: int, **kw):
    get_schedule_settings(user_id)
    if not kw:
        return
    cols = ", ".join(f"{k} = ?" for k in kw)
    vals = list(kw.values()) + [user_id]
    with db() as c:
        c.execute(f"UPDATE schedule_settings SET {cols} WHERE user_id = ?", vals)


def get_schedule_items(user_id: int, day_of_week=None):
    with db() as c:
        if day_of_week is None:
            return c.execute(
                "SELECT * FROM schedule_items WHERE user_id = ? ORDER BY day_of_week, time",
                (user_id,),
            ).fetchall()
        return c.execute(
            "SELECT * FROM schedule_items WHERE user_id = ? AND day_of_week = ? ORDER BY time",
            (user_id, day_of_week),
        ).fetchall()


def add_schedule_item(user_id: int, day_of_week: int, time: str, subject: str, note: str = "") -> int:
    with db() as c:
        row = c.execute(
            "SELECT MAX(item_id) AS m FROM schedule_items WHERE user_id = ?", (user_id,)
        ).fetchone()
        rid = (row["m"] or 0) + 1
        c.execute(
            "INSERT INTO schedule_items (user_id, item_id, day_of_week, time, subject, note) VALUES (?,?,?,?,?,?)",
            (user_id, rid, day_of_week, time, subject, note),
        )
        return rid


def delete_schedule_item(user_id: int, item_id: int):
    with db() as c:
        c.execute("DELETE FROM schedule_items WHERE user_id = ? AND item_id = ?", (user_id, item_id))
def delete_schedule_day(user_id: int, day_of_week: int):
    with db() as c:
        c.execute("DELETE FROM schedule_items WHERE user_id = ? AND day_of_week = ?", (user_id, day_of_week))

def copy_schedule_day(user_id: int, src: int, dst: int):
    with db() as c:
        rows = c.execute("SELECT time, subject, note FROM schedule_items WHERE user_id = ? AND day_of_week = ?", (user_id, src)).fetchall()
        for r in rows:
            add_schedule_item(user_id, dst, r["time"], r["subject"], r["note"])





def format_schedule_for_day(user_id: int, day_of_week: int, title: str = "") -> str:
    items = get_schedule_items(user_id, day_of_week)
    day_name = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"][day_of_week]
    if title:
        head = title
    else:
        head = f"📅 {day_name}"
    lines = [head, ""]
    if not items:
        lines.append("— нет уроков —")
    else:
        for r in items:
            line = f"• {r['time']} — {r['subject']}"
            if r['note']:
                line += f" ({r['note']})"
            lines.append(line)
    return "\n".join(lines)


def get_all_schedule_users():
    with db() as c:
        return c.execute("SELECT * FROM schedule_settings WHERE enabled = 1").fetchall()


# --- mute ---
def add_muted(user_id: int, chat_id: int, muted_by: int):
    with db() as c:
        c.execute(
            "REPLACE INTO muted_users (user_id, chat_id, muted_by) VALUES (?, ?, ?)",
            (user_id, chat_id, muted_by),
        )


def remove_muted(user_id: int, chat_id: int):
    with db() as c:
        c.execute("DELETE FROM muted_users WHERE user_id = ? AND chat_id = ?", (user_id, chat_id))


def is_muted(user_id: int, chat_id: int) -> bool:
    with db() as c:
        return (
            c.execute(
                "SELECT 1 FROM muted_users WHERE user_id = ? AND chat_id = ?", (user_id, chat_id)
            ).fetchone()
            is not None
        )


# --- settings ---
def get_user_settings(user_id: int) -> dict:
    with db() as c:
        row = c.execute("SELECT kawaii FROM user_settings WHERE user_id = ?", (user_id,)).fetchone()
        return {"kawaii": bool(row["kawaii"]) if row else False}


def set_kawaii(user_id: int, value: bool):
    with db() as c:
        c.execute(
            "REPLACE INTO user_settings (user_id, kawaii, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
            (user_id, int(value)),
        )


def get_feature_settings(user_id: int, feature: str, defaults: dict | None = None) -> dict:
    """Настройки отдельной фичи (trol / holiday / fullai / fullai_profile)."""
    data = dict(defaults or {})
    with db() as c:
        row = c.execute(
            "SELECT data FROM feature_settings WHERE user_id = ? AND feature = ?",
            (user_id, feature),
        ).fetchone()
    if row and row["data"]:
        try:
            saved = json.loads(row["data"])
            if isinstance(saved, dict):
                data.update(saved)
        except Exception:
            pass
    return data


def save_feature_settings(user_id: int, feature: str, defaults: dict | None = None,
                          **kw) -> dict:
    data = get_feature_settings(user_id, feature, defaults)
    data.update(kw)
    with db() as c:
        c.execute(
            "REPLACE INTO feature_settings (user_id, feature, data, updated_at) "
            "VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
            (user_id, feature, json.dumps(data, ensure_ascii=False)),
        )
    return data


def get_antimute(chat_id: int) -> bool:
    with db() as c:
        row = c.execute("SELECT antimute FROM chat_settings WHERE chat_id = ?", (chat_id,)).fetchone()
        return bool(row["antimute"]) if row else False


def set_antimute(chat_id: int, value: bool):
    with db() as c:
        c.execute(
            "REPLACE INTO chat_settings (chat_id, antimute, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
            (chat_id, int(value)),
        )


# --- autoresponder ---
def get_autoresponder(chat_id: int):
    with db() as c:
        row = c.execute(
            "SELECT is_active, response, pattern FROM autoresponder WHERE chat_id = ?", (chat_id,)
        ).fetchone()
        return row if row else None


def set_autoresponder(chat_id: int, is_active: bool, response: str = None, pattern: str = None):
    with db() as c:
        existing = get_autoresponder(chat_id)
        cur_active = existing["is_active"] if existing else 0
        cur_resp = existing["response"] if existing else ""
        cur_pat = existing["pattern"] if existing else ""
        c.execute(
            "REPLACE INTO autoresponder (chat_id, is_active, response, pattern, updated_at) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)",
            (chat_id, int(is_active), response if response is not None else cur_resp, pattern if pattern is not None else cur_pat),
        )


# --- chat history ---
_HISTORY_MAX_ROWS = 30000  # сколько сообщений храним на чат
# Служебные сообщения самого бота не должны попадать в статистику переписки
_HISTORY_SKIP_PREFIXES = (
    "📊 История чата", "📋 Источник:", "⏳ Анализирую", "⏳ Загружаю",
    "🚩 Флаги", "📭 История", "🧠 Анализ ИИ", "🧠 Анализирую",
)
_history_inserts = 0


def save_history_message(chat_id: int, owner_id: int | None, sender_id: int,
                         sender_name: str, text: str, message_id: int | None = None,
                         sender_username: str | None = None):
    """Накапливаем переписку бизнес-чатов для команды .history."""
    global _history_inserts
    text = (text or "").strip()
    if not text or text.startswith(_HISTORY_SKIP_PREFIXES):
        return
    with db() as c:
        if message_id is not None:
            dup = c.execute(
                "SELECT id FROM chat_history WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            ).fetchone()
            if dup:
                return
        c.execute(
            "INSERT INTO chat_history (chat_id, owner_id, sender_id, sender_name, "
            "sender_username, text, message_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (chat_id, owner_id, sender_id, (sender_name or str(sender_id))[:64],
             (sender_username or "")[:64] or None,
             text[:1000], message_id,
             datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        _history_inserts += 1
        # Периодическая чистка: держим последние N строк на чат
        if _history_inserts % 100 == 0:
            c.execute(
                "DELETE FROM chat_history WHERE chat_id = ? AND id NOT IN "
                "(SELECT id FROM chat_history WHERE chat_id = ? ORDER BY id DESC LIMIT ?)",
                (chat_id, chat_id, _HISTORY_MAX_ROWS),
            )


def get_history_messages(chat_id: int, limit: int = 500) -> list[dict]:
    """Последние N сообщений чата по возрастанию времени."""
    with db() as c:
        rows = c.execute(
            "SELECT sender_id, sender_name, text, created_at, message_id, deleted "
            "FROM chat_history WHERE chat_id = ? ORDER BY id DESC LIMIT ?",
            (chat_id, limit),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]


def get_history_row(chat_id: int, message_id: int) -> dict | None:
    """Одно сообщение истории по telegram message_id (для удалённых/изменённых)."""
    with db() as c:
        row = c.execute(
            "SELECT sender_id, sender_name, sender_username, text, created_at "
            "FROM chat_history WHERE chat_id = ? AND message_id = ? "
            "ORDER BY id DESC LIMIT 1",
            (chat_id, message_id),
        ).fetchone()
        return dict(row) if row else None


def update_history_text(chat_id: int, message_id: int, text: str):
    """Новая версия текста — чтобы .history показывал актуальное сообщение."""
    with db() as c:
        c.execute(
            "UPDATE chat_history SET text = ? WHERE chat_id = ? AND message_id = ?",
            ((text or "")[:1000], chat_id, message_id),
        )


def save_edited_message(chat_id: int, user_id: int, user_name: str, old_text: str,
                        new_text: str, message_id: int | None = None,
                        username: str | None = None,
                        owner_id: int | None = None):
    """Изменённое сообщение: старая и новая версия."""
    with db() as c:
        c.execute(
            "INSERT INTO edited_messages (chat_id, owner_id, user_id, user_name, "
            "username, message_id, old_text, new_text) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (chat_id, owner_id, user_id, (user_name or "")[:64],
             (username or "")[:64] or None, message_id,
             (old_text or "")[:4000], (new_text or "")[:4000]),
        )


def get_edited_messages(chat_id: int | None, limit: int = 20):
    with db() as c:
        if chat_id is None:
            return c.execute(
                "SELECT chat_id, user_id, user_name, username, message_id, old_text, "
                "new_text, edited_at FROM edited_messages ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return c.execute(
            "SELECT chat_id, user_id, user_name, username, message_id, old_text, "
            "new_text, edited_at FROM edited_messages WHERE chat_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (chat_id, limit),
        ).fetchall()


def get_deleted_ids(chat_id: int) -> set[int]:
    """ID сообщений, которые бот видел удалёнными в этом чате."""
    with db() as c:
        rows = c.execute(
            "SELECT message_id FROM chat_history "
            "WHERE chat_id = ? AND deleted = 1 AND message_id IS NOT NULL",
            (chat_id,),
        ).fetchall()
        return {int(r["message_id"]) for r in rows}


def mark_history_deleted(chat_id: int, message_id: int):
    with db() as c:
        c.execute(
            "UPDATE chat_history SET deleted = 1 WHERE chat_id = ? AND message_id = ?",
            (chat_id, message_id),
        )


def get_last_chat(owner_id: int) -> int | None:
    """Последний активный бизнес-чат владельца (для .history в личке)."""
    with db() as c:
        row = c.execute(
            "SELECT chat_id FROM chat_history WHERE owner_id = ? ORDER BY id DESC LIMIT 1",
            (owner_id,),
        ).fetchone()
        return row["chat_id"] if row else None


# --- instant reply: автоответ на КАЖДОЕ входящее в ЛС ---
def get_instant_reply(user_id: int):
    with db() as c:
        return c.execute(
            "SELECT is_active, response FROM instant_reply WHERE user_id = ?", (user_id,)
        ).fetchone()


def set_instant_reply(user_id: int, is_active: bool, response: str | None = None):
    with db() as c:
        existing = get_instant_reply(user_id)
        cur_resp = existing["response"] if existing and existing["response"] else DEFAULT_INSTANT_REPLY
        c.execute(
            "REPLACE INTO instant_reply (user_id, is_active, response, updated_at) "
            "VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
            (user_id, int(is_active), response if response is not None else cur_resp),
        )


# --- deleted messages ---
def save_deleted_message(chat_id: int, user_id: int, user_name: str, text: str,
                         message_id: int | None = None,
                         username: str | None = None,
                         owner_id: int | None = None):
    with db() as c:
        if message_id is not None:
            dup = c.execute(
                "SELECT id FROM deleted_messages WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            ).fetchone()
            if dup:
                return
        c.execute(
            "INSERT INTO deleted_messages (chat_id, owner_id, user_id, user_name, "
            "username, text, message_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (chat_id, owner_id, user_id, (user_name or "")[:64],
             (username or "")[:64] or None, (text or "")[:4000], message_id),
        )


def get_deleted_messages(chat_id: int, limit: int = 20):
    with db() as c:
        return c.execute(
            "SELECT user_id, user_name, text, deleted_at, message_id FROM deleted_messages "
            "WHERE chat_id = ? ORDER BY deleted_at DESC LIMIT ?",
            (chat_id, limit),
        ).fetchall()


def get_deleted_messages_all(limit: int = 20):
    with db() as c:
        return c.execute(
            "SELECT chat_id, user_id, user_name, text, deleted_at, message_id FROM deleted_messages "
            "ORDER BY deleted_at DESC LIMIT ?",
            (limit,),
        ).fetchall()



def clear_deleted_messages(chat_id: int):
    with db() as c:
        c.execute("DELETE FROM deleted_messages WHERE chat_id = ?", (chat_id,))
    with db() as c:
        c.execute("DELETE FROM deleted_messages WHERE chat_id = ?", (chat_id,))


# --- fun stats ---
def update_fun_stats(user_id: int, field: str):
    with db() as c:
        c.execute(
            f"INSERT INTO fun_stats (user_id, {field}) VALUES (?, 1) "
            f"ON CONFLICT(user_id) DO UPDATE SET {field} = {field} + 1, updated_at = CURRENT_TIMESTAMP",
            (user_id,),
        )


def get_fun_stats(user_id: int):
    with db() as c:
        row = c.execute(
            "SELECT games_won, games_played, jokes_sent FROM fun_stats WHERE user_id = ?", (user_id,)
        ).fetchone()
        return dict(row) if row else {"games_won": 0, "games_played": 0, "jokes_sent": 0}


# --- wordle ---
def set_wordle(user_id: int, word: str):
    with db() as c:
        c.execute(
            "REPLACE INTO wordle_state (user_id, word, attempts, history, updated_at) VALUES (?, ?, 0, '[]', CURRENT_TIMESTAMP)",
            (user_id, word),
        )


def get_wordle(user_id: int):
    with db() as c:
        row = c.execute("SELECT word, attempts, history FROM wordle_state WHERE user_id = ?", (user_id,)).fetchone()
        return row if row else None


def update_wordle(user_id: int, attempts: int, history: list):
    with db() as c:
        c.execute(
            "UPDATE wordle_state SET attempts = ?, history = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (attempts, json.dumps(history), user_id),
        )


def delete_wordle(user_id: int):
    with db() as c:
        c.execute("DELETE FROM wordle_state WHERE user_id = ?", (user_id,))


# --- hangman ---
def set_hangman(user_id: int, word: str):
    with db() as c:
        c.execute(
            "REPLACE INTO hangman_state (user_id, word, guessed, wrong, updated_at) VALUES (?, ?, '[]', 0, CURRENT_TIMESTAMP)",
            (user_id, word),
        )


def get_hangman(user_id: int):
    with db() as c:
        row = c.execute("SELECT word, guessed, wrong FROM hangman_state WHERE user_id = ?", (user_id,)).fetchone()
        return row if row else None


def update_hangman(user_id: int, guessed: list, wrong: int):
    with db() as c:
        c.execute(
            "UPDATE hangman_state SET guessed = ?, wrong = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (json.dumps(guessed), wrong, user_id),
        )


def delete_hangman(user_id: int):
    with db() as c:
        c.execute("DELETE FROM hangman_state WHERE user_id = ?", (user_id,))


# --- memory ---
def set_memory(user_id: int, cards: list):
    with db() as c:
        c.execute(
            "REPLACE INTO memory_state (user_id, cards, revealed, matched, updated_at) VALUES (?, ?, '[]', '[]', CURRENT_TIMESTAMP)",
            (user_id, json.dumps(cards)),
        )


def get_memory(user_id: int):
    with db() as c:
        row = c.execute("SELECT cards, revealed, matched FROM memory_state WHERE user_id = ?", (user_id,)).fetchone()
        return row if row else None


def update_memory(user_id: int, revealed: list, matched: list):
    with db() as c:
        c.execute(
            "UPDATE memory_state SET revealed = ?, matched = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (json.dumps(revealed), json.dumps(matched), user_id),
        )


def delete_memory(user_id: int):
    with db() as c:
        c.execute("DELETE FROM memory_state WHERE user_id = ?", (user_id,))


# --- battle ---
def set_battle(user_id: int, hp_player: int = 100, hp_bot: int = 100, turn: str = "player"):
    with db() as c:
        c.execute(
            "REPLACE INTO battle_state (user_id, hp_player, hp_bot, turn, updated_at) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)",
            (user_id, hp_player, hp_bot, turn),
        )


def get_battle(user_id: int):
    with db() as c:
        row = c.execute("SELECT hp_player, hp_bot, turn FROM battle_state WHERE user_id = ?", (user_id,)).fetchone()
        return row if row else None


def delete_battle(user_id: int):
    with db() as c:
        c.execute("DELETE FROM battle_state WHERE user_id = ?", (user_id,))


# ============================================================
# SENDER — единый слой отправки для обоих режимов
# ============================================================

class Sender:
    """Отправляет сообщения от имени бота (личный чат) или от имени
    подключённого Business-аккаунта (business_connection_id)."""

    def __init__(self, chat_id: int, conn_id: str | None = None):
        self.chat_id = chat_id
        self.conn_id = conn_id

    def _bc(self, kwargs: dict) -> dict:
        if self.conn_id:
            kwargs["business_connection_id"] = self.conn_id
        return kwargs

    async def send(self, text: str, **kw):
        kw.setdefault("parse_mode", "Markdown")
        try:
            return await bot.send_message(self.chat_id, text, **self._bc(kw))
        except TelegramBadRequest as e:
            # Частая причина — невалидная разметка Markdown в пользовательском тексте.
            # Не роняем бота: отправляем без разметки.
            if "parse entities" in str(e).lower() or "can't parse" in str(e).lower():
                kw.pop("parse_mode", None)
                return await bot.send_message(self.chat_id, text, **self._bc(kw))
            raise

    async def edit(self, message_id: int, text: str, **kw):
        kw.setdefault("parse_mode", "Markdown")
        try:
            return await bot.edit_message_text(
                text, chat_id=self.chat_id, message_id=message_id, **self._bc(kw)
            )
        except TelegramBadRequest as e:
            if "parse entities" in str(e).lower() or "can't parse" in str(e).lower():
                kw.pop("parse_mode", None)
                return await bot.edit_message_text(
                    text, chat_id=self.chat_id, message_id=message_id, **self._bc(kw)
                )
            if "message is not modified" in str(e).lower():
                return None
            raise

    async def dice(self, emoji: str | None = None):
        return await bot.send_dice(self.chat_id, emoji=emoji, **self._bc({}))

    async def animation(self, url: str, caption: str | None = None):
        return await bot.send_animation(self.chat_id, url, caption=caption, **self._bc({}))

    async def photo(self, photo, caption: str | None = None):
        return await bot.send_photo(self.chat_id, photo=photo, caption=caption, **self._bc({}))

    async def document(self, data: bytes, filename: str, caption: str | None = None):
        from aiogram.types import BufferedInputFile
        file = BufferedInputFile(data, filename=filename)
        kw = {}
        if caption:
            kw["caption"] = caption
        return await bot.send_document(self.chat_id, file, **self._bc(kw))

    async def delete(self, message_id: int):
        try:
            if self.conn_id:
                # deleteMessage() в Bot API не принимает business_connection_id —
                # для бизнес-сообщений есть отдельный метод deleteBusinessMessages
                from aiogram.methods import DeleteBusinessMessages
                return await bot(
                    DeleteBusinessMessages(
                        business_connection_id=self.conn_id,
                        message_ids=[message_id],
                    )
                )
            return await bot.delete_message(self.chat_id, message_id)
        except TelegramAPIError:
            return None


# ============================================================
# HELPERS
# ============================================================

def time_status() -> str:
    h = datetime.now().hour
    if 5 <= h < 12:
        return "Доброе утро"
    if 12 <= h < 17:
        return "Добрый день"
    if 17 <= h < 21:
        return "Добрый вечер"
    return "Доброй ночи"


def header(title: str, emoji: str = "*") -> str:
    return f"{emoji} *{title}*\n" + "-" * 28 + "\n"


def footer() -> str:
    return "\n" + "-" * 28 + "\nSaveModBot"


def safe_eval(expr: str):
    """Калькулятор без eval: только арифметика."""
    ops = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod,
        ast.Pow: operator.pow,
        ast.USub: operator.neg,
        ast.UAdd: operator.pos,
    }

    def _eval(node):
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            return ops[type(node.op)](_eval(node.left), _eval(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in ops:
            return ops[type(node.op)](_eval(node.operand))
        raise ValueError("Недопустимое выражение")

    return _eval(ast.parse(expr, mode="eval"))


# --- история чата (.history) и мгновенный автоответ (.instant) ---
DEFAULT_INSTANT_REPLY = "✅ Принял! Отвечу тебе чуть позже."
HISTORY_SESSION_GAP = 1800  # пауза в секундах, после которой начинается новая диалоговая сессия

HISTORY_STOPWORDS = {
    "это", "эта", "этот", "эти", "это", "вот", "так", "такой", "такая", "также",
    "только", "чтобы", "потому", "поэтому", "когда", "где", "почему", "можно",
    "нужно", "надо", "будет", "быть", "был", "была", "были", "есть", "нет",
    "еще", "ещё", "уже", "вот", "как", "чем", "бы", "же", "бы", "для", "при",
    "его", "её", "ее", "их", "мой", "моя", "моё", "мое", "твой", "твоя",
    "себя", "себе", "сам", "сама", "все", "всё", "всех", "всем", "мне", "тебе",
    "ему", "ей", "нам", "вам", "им", "этим", "мне", "меня", "тебя", "его",
    "the", "and", "for", "you", "that", "with", "this", "have", "from", "are",
    "was", "were", "what", "when", "how", "why", "who", "not", "but", "can",
    "will", "just", "they", "them", "then", "than", "here", "there", "out",
    "и", "в", "на", "я", "ты", "он", "она", "мы", "вы", "они", "что", "как",
    "по", "у", "к", "о", "от", "до", "за", "из", "со", "же", "бы", "а", "или",
}

EMOJI_RE = re.compile(
    "[\U0001F1E6-\U0001F1FF\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u2764\u2705\u274C]+"
)

LEET_MAP = {"a": "4", "e": "3", "i": "1", "o": "0", "s": "5", "t": "7", "b": "8", "g": "9"}
MIRROR_MAP = {
    "a": "ɒ", "b": "d", "c": "ɔ", "d": "b", "e": "ɘ", "f": "ʇ", "g": "ɓ", "h": "ɥ",
    "j": "ɾ", "k": "ʞ", "l": "l", "m": "ɯ", "n": "u", "p": "d", "q": "b", "r": "ɹ",
    "t": "ʇ", "u": "n", "v": "ʌ", "w": "ʍ", "x": "x", "y": "ʎ", "z": "z",
}
ZALGO_CHARS = list(
    "̖̗̘̙̜̝̞̟̠̤̥̦̩̪̫̬̭̮̯̰̱̲̳̹̺̻̼̽̾̿̀́̈́͂̓ͅ"
)

RU_EN = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e",
    "ю": "yu", "я": "ya",
}


# Кавайные словарные замены (русский + латиница)
KAWAII_WORDS = {
    "привет": "пpиветик", "пока": "пока-пока", "пока-пока": "пока-пока-пока",
    "да": "да-да", "нет": "нет-нет", "хорошо": "хорошо-о", "хорошая": "хорошенькая",
    "хороший": "хорошенький", "спасибо": "пасибки", "спасибо!": "пасибки!",
    "я": "я~", "ты": "ты~", "ты?": "ты~?", "мне": "мне~",
    "очень": "очень-очень", "сильно": "сильно-сильно", "уже": "уже-уже",
    "сейчас": "щас", "прям": "прям-прям", "давай": "давай-давай",
    "люблю": "люблю-ю", "скучаю": "скучаю-ю", "ку": "ку-ку",
    "мама": "мамочка", "папа": "папочка", "брат": "братик", "сестра": "сестрёнка",
    "друг": "дружок", "подруга": "подружка", "кот": "котик", "собака": "собачка",
    "мир": "мир-мир", "все": "всё-всё", "всё": "всё-всё",
    "понял": "понял-я", "поняла": "поняла-а", "работа": "работка",
    "еда": "едка", "вкусно": "вкуснотище", "класс": "классик",
    "супер": "супер-дупер", "круто": "крутотень", "вау": "вааау",
    "ого": "ого-ого", "увы": "увы-увы", "ой": "ой-ой", "эй": "эй-эй",
}

# Слова, к которым НЕЛЬЗЯ приклеивать -ик (исключения)
KAWAII_NO_SUFFIX = {
    "человек", "люди", "мир", "день", "год", "час", "раз", "конец", "след",
    "как", "для", "это", "или", "при", "над", "под", "без", "про", "все",
    "его", "её", "их", "мой", "твой", "свой", "чей", "был", "быть", "мочь",
    "идти", "сказать", "сделать", "знать", "видеть", "хотеть", "думать",
    "очень", "сейчас", "сегодня", "вчера", "завтра", "всегда", "никогда",
    "тоже", "также", "опять", "снова", "почти", "совсем", "немного",
}

KAWAII_KAOMOJI = [
    ">w<", "(◕ᴗ◕✿)", "(◕‿◕)", "≧◡≦", "˘ᵕ˘", "✧ω✧", "(｡♥‿♥｡)",
    "ʕ•ᴥ•ʔ", "(づ｡◕‿‿◕｡)づ", "ヾ(•ω•`)o", "^~^", "(´,,•ω•,,)♡",
]

KAWAII_KAO_START = ["🌸", "✨", "💕", "🎀", "🌷", "🫧"]

RU_CONSONANTS = "бвгджзклмнпрстфхцчшщ"


def kawaii_transform(text: str) -> str:
    """Делает текст по-кавайному: работает и для русского, и для латиницы."""
    # 1) Словарные замены (по словам, сохраняем регистр)
    out_words = []
    for w in text.split(" "):
        # выделяем пунктуацию в конце
        core = w.rstrip(".,!?:;")
        punct = w[len(core):]
        key = core.lower()
        if key in KAWAII_WORDS:
            repl = KAWAII_WORDS[key]
            if core[:1].isupper():
                repl = repl[:1].upper() + repl[1:]
            out_words.append(repl + punct)
            continue
        # 2) Суффикс -ик к подходящим существительным
        if (
            3 <= len(core) <= 7
            and key not in KAWAII_NO_SUFFIX
            and core[-1:].lower() in RU_CONSONANTS
            and not any(ch in key for ch in "ъь")
            and punct in ("", ".", ",", "!", "?")
        ):
            add = "ек" if key[-1] in "гкх" else "ик"
            new = core + add
            if core[:1].isupper():
                new = new[:1].upper() + new[1:]
            out_words.append(new + punct)
            continue
        out_words.append(w)
    result = " ".join(out_words)

    # 3) Латинский uwu: r→w, l→w, th→d (URL/почту не трогаем)
    parts = re.split(r"(https?://\S+|www\.\S+|\b[\w.+-]+@[\w-]+\.[\w.]+\b)", result)

    def _uwu_char(ch: str) -> str:
        if ch in "rR":
            return "w" if ch == "r" else "W"
        if ch in "lL":
            return "w" if ch == "l" else "W"
        return ch

    for i in range(0, len(parts), 2):
        chunk = parts[i]
        chunk = "".join(_uwu_char(c) for c in chunk)
        parts[i] = chunk.replace("th", "d").replace("TH", "D")
    result = "".join(parts)

    # 4) Пунктуация: кавайные хвостики (точки не трогаем — там числа и ссылки)
    result = result.replace("!", " 💕!").replace("?", " >_<?")

    # 5) Kaomoji + эмодзи-обвес
    start = random.choice(KAWAII_KAO_START)
    kao = random.choice(KAWAII_KAOMOJI)
    return f"{start} {result.strip()} {kao}~"


def format_text(text: str, mode: str) -> str:
    if mode == "bold":
        return f"*{text}*"
    if mode == "italic":
        return f"_{text}_"
    if mode == "monospace":
        return f"`{text}`"
    if mode == "underline":
        return f"__{text}__"
    if mode == "leet":
        return "".join(LEET_MAP.get(c.lower(), c) for c in text)
    if mode == "mirror":
        return "".join(MIRROR_MAP.get(c.lower(), c) for c in text[::-1])
    if mode == "zalgo":
        out = ""
        for ch in text:
            out += ch
            if random.random() > 0.5:
                out += random.choice(ZALGO_CHARS)
            if random.random() > 0.7:
                out += random.choice(ZALGO_CHARS)
        return out
    if mode == "slutter":
        out = []
        for i, ch in enumerate(text):
            out.append(ch)
            if random.random() > 0.6 and i < len(text) - 1:
                out.append(ch)
        return "".join(out)
    if mode == "kawaii":
        return kawaii_transform(text)
    return text


def get_reply_text(message: Message) -> str | None:
    if message.reply_to_message:
        return message.reply_to_message.text or message.reply_to_message.caption
    return None


def get_target(message: Message):
    """Автор ответа, иначе в ЛС — собеседник (чат), иначе — отправитель."""
    if message.reply_to_message and message.reply_to_message.from_user:
        return message.reply_to_message.from_user
    chat = getattr(message, "chat", None)
    sender = getattr(message, "from_user", None)
    if chat is not None and getattr(chat, "type", None) == "private":
        if sender is None or chat.id != sender.id:
            return chat
    return sender


# ============================================================
# OSINT / .dox — только открытые данные (без баз утечек)
# ============================================================

_DOX_PHONE_RE = re.compile(r"^\+?[\d\s\-()]{10,18}$")
_DOX_UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "ru,en;q=0.8",
}
# name, url, negative markers (страница-заглушка)
_DOX_SITES = (
    ("GitHub", "https://github.com/{u}", ("page not found", "not found · github")),
    ("GitLab", "https://gitlab.com/{u}", ("page not found",)),
    ("Reddit", "https://www.reddit.com/user/{u}/", ("nobody on reddit goes by that name",)),
    ("Instagram", "https://www.instagram.com/{u}/", ("sorry, this page isn",)),
    ("TikTok", "https://www.tiktok.com/@{u}", ("couldn't find this account",)),
    ("X (Twitter)", "https://x.com/{u}", ("this account doesn", "account doesn’t exist")),
    ("YouTube", "https://www.youtube.com/@{u}", ("this page isn't available",)),
    ("Twitch", "https://www.twitch.tv/{u}", ("404",)),
    ("Steam", "https://steamcommunity.com/id/{u}", ("specified profile could not be found",)),
    ("VK", "https://vk.com/{u}", ("page not found", "страница не найдена")),
    ("Pinterest", "https://www.pinterest.com/{u}/", ("page not found",)),
    ("Spotify", "https://open.spotify.com/user/{u}", ("page not found",)),
    ("SoundCloud", "https://soundcloud.com/{u}", ("we can't find that user",)),
    ("Behance", "https://www.behance.net/{u}", ("page not found",)),
    ("Dribbble", "https://dribbble.com/{u}", ("page not found",)),
    ("Medium", "https://medium.com/@{u}", ("page not found",)),
    ("DeviantArt", "https://www.deviantart.com/{u}", ("page not found",)),
    ("Flickr", "https://www.flickr.com/people/{u}/", ("page not found",)),
    ("Keybase", "https://keybase.io/{u}", ("page not found",)),
    ("HackerNews", "https://news.ycombinator.com/user?id={u}", ("no such user",)),
    ("LeetCode", "https://leetcode.com/{u}/", ("page not found",)),
    ("Codeforces", "https://codeforces.com/profile/{u}", ("not found",)),
    ("PyPI", "https://pypi.org/user/{u}/", ("page not found",)),
    ("npm", "https://www.npmjs.com/~{u}", ("page not found",)),
    ("Docker Hub", "https://hub.docker.com/u/{u}", ("not found",)),
    ("About.me", "https://about.me/{u}", ("page not found",)),
    ("Linktree", "https://linktr.ee/{u}", ("page you’re looking for", "page you're looking for")),
)

_DOX_CROSS = (
    "t.me/{h}", "telegram.me/{h}", "github.com/{h}", "gitlab.com/{h}",
    "instagram.com/{h}", "x.com/{h}", "twitter.com/{h}", "vk.com/{h}",
    "reddit.com/user/{h}", "twitch.tv/{h}", "tiktok.com/@{h}",
    "youtube.com/@{h}", "soundcloud.com/{h}", "pinterest.com/{h}",
    "behance.net/{h}", "dribbble.com/{h}", "keybase.io/{h}",
)


def _dox_names(*parts) -> list[str]:
    out: list[str] = []
    for p in parts:
        p = (p or "").strip().lower()
        if not p:
            continue
        full = " ".join(p.split())
        if full and not full.isdigit() and len(full) >= 3:
            out.append(full)
        for w in re.split(r"[^\w]+", p):
            if len(w) >= 3 and not w.isdigit() and w not in ("the", "and", "бот"):
                out.append(w)
    seen, res = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            res.append(x)
    return res


def _dox_extract_links(html_text: str) -> set[str]:
    raw = re.findall(r'href=["\']([^"\']+)["\']', html_text, re.IGNORECASE)
    links = set()
    for l in raw:
        l = l.strip().lower()
        if l.startswith("//"):
            l = "https:" + l
        if l.startswith("http"):
            links.add(l)
    return links


def _dox_verify(html_text: str, url: str, names: list[str],
                handles: set[str]) -> tuple[bool, list[str]]:
    """100%-подтверждение: совпадение имени + перекрёстная ссылка
    на другой известный аккаунт (или минимум 2 разные ссылки)."""
    host = urlparse(url).netloc.lower().replace("www.", "")
    slug = urlparse(url).path.strip("/").split("/")[-1].lstrip("@").lower()
    low = (html_text or "").lower()
    hits = sorted({n for n in names if len(n) >= 3 and n in low})
    links = _dox_extract_links(low)
    cross: set[str] = set()
    for h in handles:
        h = h.lower().lstrip("@")
        if len(h) < 3:
            continue
        for pat in _DOX_CROSS:
            needle = pat.format(h=h)
            if not any(needle in l for l in links):
                continue
            dom = needle.split("/")[0]
            if dom in host and h == slug:
                continue
            cross.add(needle)
    proofs = []
    if hits:
        proofs.append("имя: " + ", ".join(hits[:3]))
    if cross:
        proofs.append("ссылки: " + ", ".join(sorted(cross)[:4]))
    confirmed = bool(hits and cross) or len(cross) >= 2
    return confirmed, proofs


def _dox_phone_report(raw: str) -> list[str]:
    digits = re.sub(r"\D", "", raw or "")
    if not 10 <= len(digits) <= 15:
        return ["⚠️ Не похоже на номер телефона."]
    lines = [f"📱 Номер: {raw.strip()}"]
    try:
        import phonenumbers
        from phonenumbers import carrier, geocoder, timezone

        num = phonenumbers.parse(raw, "RU")
        if phonenumbers.is_valid_number(num):
            fmt = phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.INTERNATIONAL)
            region = geocoder.description_for_number(num, "ru") or \
                phonenumbers.region_code_for_number(num) or "—"
            oper = carrier.name_for_number(num, "ru") or "—"
            tz = ", ".join(timezone.time_zones_for_number(num)) or "—"
            lines += [
                f"├ Формат: {fmt}",
                f"├ Регион: {region}",
                f"├ Оператор: {oper}",
                f"└ Часовой пояс: {tz}",
            ]
        else:
            lines.append("└ Номер невалиден по справочнику libphonenumber")
    except Exception:
        lines.append("└ Только формат (phonenumbers недоступен)")
    lines.append("🔒 По базам утечек и «номерным базам» не ищу: это персональные данные.")
    return lines


async def _dox_fetch(url: str, timeout: float = 7, limit: int = 400_000) -> tuple[int, str]:
    try:
        async with aiohttp.ClientSession(headers=_DOX_UA) as sess:
            async with sess.get(
                url, timeout=aiohttp.ClientTimeout(total=timeout),
                allow_redirects=True,
            ) as r:
                body = await r.content.read(limit)
                return r.status, body.decode("utf-8", "replace")
    except Exception:
        return 0, ""


async def _dox_tg_names(username: str) -> list[str]:
    status, body = await _dox_fetch(f"https://t.me/{username}", timeout=6)
    if status != 200:
        return []
    m = re.search(r'og:title"\s+content="([^"]+)"', body)
    return _dox_names(html.unescape(m.group(1))) if m else []


async def _dox_cli_candidates(username: str) -> tuple[list[tuple[str, str]], str]:
    """Опционально Sherlock/Maigret: только как источник кандидатов."""
    found: dict[str, str] = {}
    used = []
    for name, args in (
        ("maigret", ["maigret", username, "--json", "simple", "--no-color",
                     "--no-progressbar", "--timeout", "10"]),
        ("sherlock", ["sherlock", username, "--print-found", "--no-color",
                      "--timeout", "10"]),
    ):
        exe = shutil.which(args[0])
        if not exe:
            continue
        used.append(name)
        try:
            proc = await asyncio.create_subprocess_exec(
                exe, *args[1:],
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=75)
            text = (out or b"").decode("utf-8", "replace")
        except Exception:
            continue
        urls = []
        try:
            data = json.loads(text)
            if isinstance(data, dict) and isinstance(data.get("results"), dict):
                for site, info in data["results"].items():
                    if not isinstance(info, dict):
                        continue
                    st = info.get("status")
                    if isinstance(st, dict):
                        st = st.get("status")
                    if str(st).lower() not in ("claimed", "found", "200", "true"):
                        continue
                    u = info.get("url_user") or info.get("url_main")
                    if u:
                        urls.append((site, u))
        except Exception:
            for line in text.splitlines():
                u = ""
                if line.strip().startswith("http"):
                    u = line.strip().split()[0]
                elif "http" in line and "]" in line:
                    m = re.search(r"https?://\S+", line)
                    u = m.group(0) if m else ""
                if u:
                    urls.append((urlparse(u).netloc.replace("www.", ""), u))
        for site, u in urls:
            found.setdefault(u.rstrip("/"), site)
    note = ("🛠 Sherlock/Maigret: " + (", ".join(used) if used else "не установлены (использую встроенный список сайтов)"))
    return [(s, u) for u, s in found.items()], note


async def _dox_collect(username: str, names: list[str], handles: set[str]
                       ) -> tuple[list[tuple[str, str, list[str]]], int, int, str]:
    """Возвращает (подтверждённые, проверено сайтов, кандидатов, заметка CLI)."""
    candidates: list[tuple[str, str]] = []
    cli_found, cli_note = await _dox_cli_candidates(username)
    seen_urls: set[str] = set()
    for site, url in cli_found:
        if url not in seen_urls:
            seen_urls.add(url)
            candidates.append((site, url))

    sem = asyncio.Semaphore(6)

    async def _check_site(site: str, url: str):
        async with sem:
            status, body = await _dox_fetch(url)
        if status != 200 or len(body) < 400:
            return None
        low = body.lower()
        for neg in _DOX_NEG.get(site, ()):
            if neg in low:
                return None
        return (site, url, body)

    async def _check_any(site: str, url: str):
        async with sem:
            status, body = await _dox_fetch(url)
        if status != 200 or len(body) < 400:
            return None
        return (site, url, body)

    jobs = [_check_site(s, u.format(u=username)) for s, u, _ in _DOX_SITES]
    checked = sum(1 for _ in _DOX_SITES)
    for s, u in candidates:
        jobs.append(_check_any(s, u))
        checked += 1
    pages = await asyncio.gather(*jobs)
    pages = [p for p in pages if p]

    confirmed: list[tuple[str, str, list[str]]] = []
    seen_confirmed = set()
    for site, url, body in pages:
        ok, proofs = _dox_verify(body, url, names, handles)
        if ok and url not in seen_confirmed:
            seen_confirmed.add(url)
            confirmed.append((site, url, proofs))
    confirmed.sort(key=lambda t: t[0].lower())
    return confirmed, checked, len(pages), cli_note


_DOX_NEG = {name: neg for name, _url, neg in _DOX_SITES}


# ============================================================
# WEATHER (wttr.in -> met.no -> open-meteo)
# ============================================================

WMO_CODES_RU = {
    0: "Ясно", 1: "Преимущественно ясно", 2: "Переменная облачность", 3: "Пасмурно",
    45: "Туман", 48: "Изморозь",
    51: "Слабая морось", 53: "Морось", 55: "Сильная морось",
    56: "Ледяная морось", 57: "Сильная ледяная морось",
    61: "Небольшой дождь", 63: "Дождь", 65: "Сильный дождь",
    66: "Ледяной дождь", 67: "Сильный ледяной дождь",
    71: "Небольшой снег", 73: "Снег", 75: "Сильный снег", 77: "Снежные зёрна",
    80: "Ливень", 81: "Сильный ливень", 82: "Очень сильный ливень",
    85: "Снегопад", 86: "Сильный снегопад",
    95: "Гроза", 96: "Гроза с градом", 99: "Сильная гроза с градом",
}

METNO_SYMBOLS_RU = {
    "clearsky": "Ясно", "fair": "Малооблачно", "partlycloudy": "Переменная облачность",
    "cloudy": "Облачно", "fog": "Туман",
    "lightrain": "Небольшой дождь", "rain": "Дождь", "heavyrain": "Сильный дождь",
    "lightrainshowers": "Небольшой ливень", "rainshowers": "Ливень",
    "heavyrainshowers": "Сильный ливень",
    "lightsleet": "Небольшой мокрый снег", "sleet": "Мокрый снег",
    "lightsnow": "Небольшой снег", "snow": "Снег", "heavysnow": "Сильный снег",
    "lightsnowshowers": "Небольшой снегопад", "snowshowers": "Снегопад",
    "rainandthunder": "Дождь с грозой", "thunderstorm": "Гроза",
    "sleetandthunder": "Мокрый снег с грозой", "snowandthunder": "Снег с грозой",
}

_UA = {"User-Agent": "SaveModBot/1.0 (https://t.me/SavemodKopiy_bot)"}


async def geocode_city(city: str) -> tuple[float, float] | None:
    """Координаты города: open-meteo geocoding, затем Nominatim (OSM)."""
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": city, "count": 1, "language": "ru", "format": "json"},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                geo = await resp.json()
            results = geo.get("results") or []
            if results:
                return float(results[0]["latitude"]), float(results[0]["longitude"])
    except Exception:
        pass
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": city, "format": "json", "limit": 1},
                headers=_UA,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                data = await resp.json()
            if data:
                return float(data[0]["lat"]), float(data[0]["lon"])
    except Exception:
        pass
    return None


async def fetch_weather(city: str) -> dict | None:
    """Погода по городу: wttr.in -> met.no -> open-meteo.

    Возвращает {"temp", "feels", "desc", "wind", "humidity", "source"} или None.
    """
    # 1) wttr.in — умеет город сам
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"https://wttr.in/{city}?format=j1&lang=ru",
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status == 200:
                    payload = json.loads(await resp.text())
                    cur = payload["current_condition"][0]
                    desc = cur["weatherDesc"][0]["value"]
                    ru = cur.get("lang_ru")
                    if ru:
                        desc = ru[0]["value"]
                    return {
                        "temp": cur["temp_C"], "feels": cur["FeelsLikeC"],
                        "desc": desc, "wind": cur["windspeedKmph"],
                        "humidity": cur["humidity"], "source": "wttr.in",
                    }
    except Exception:
        pass

    coords = None
    for source_num in (2, 3):
        if source_num == 2:
            # 2) met.no (нужны координаты)
            if coords is None:
                coords = await geocode_city(city)
            if not coords:
                continue
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        "https://api.met.no/weatherapi/locationforecast/2.0/compact",
                        params={"lat": coords[0], "lon": coords[1]},
                        headers=_UA,
                        timeout=aiohttp.ClientTimeout(total=10),
                    ) as resp:
                        if resp.status != 200:
                            continue
                        data = await resp.json()
                ts = (data.get("properties") or {}).get("timeseries") or []
                if not ts:
                    continue
                now = ts[0]["data"]
                inst = now["instant"]["details"]
                temp = inst.get("air_temperature")
                if temp is None:
                    continue
                desc = "—"
                for key in ("next_1_hours", "next_6_hours"):
                    summary = (now.get(key) or {}).get("summary") or {}
                    code = summary.get("symbol_code")
                    if code:
                        desc = METNO_SYMBOLS_RU.get(code.split("_")[0], code)
                        break
                return {
                    "temp": round(temp), "feels": round(temp), "desc": desc,
                    "wind": round((inst.get("wind_speed") or 0) * 3.6),
                    "humidity": round(inst.get("relative_humidity") or 0),
                    "source": "met.no",
                }
            except Exception:
                continue
        else:
            # 3) open-meteo
            if coords is None:
                coords = await geocode_city(city)
            if not coords:
                continue
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        "https://api.open-meteo.com/v1/forecast",
                        params={
                            "latitude": coords[0], "longitude": coords[1],
                            "current": "temperature_2m,relative_humidity_2m,"
                                       "apparent_temperature,weather_code,wind_speed_10m",
                            "timezone": "auto",
                        },
                        timeout=aiohttp.ClientTimeout(total=10),
                    ) as resp:
                        data = await resp.json()
                cur = data.get("current") or {}
                if "temperature_2m" not in cur:
                    continue
                return {
                    "temp": round(cur.get("temperature_2m", 0)),
                    "feels": round(cur.get("apparent_temperature", 0)),
                    "desc": WMO_CODES_RU.get(cur.get("weather_code", 0), "—"),
                    "wind": round(cur.get("wind_speed_10m", 0)),
                    "humidity": cur.get("relative_humidity_2m", "—"),
                    "source": "open-meteo",
                }
            except Exception:
                continue
    return None


# ============================================================
# HISTORY STATS (.history)
# ============================================================

def _parse_ts(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def _fmt_dur(secs: float) -> str:
    secs = int(secs)
    if secs < 60:
        return f"{secs} сек"
    if secs < 3600:
        return f"{secs // 60} мин"
    return f"{secs // 3600} ч {(secs % 3600) // 60} мин"


def _median(vals: list[float]) -> float:
    if not vals:
        return 0.0
    v = sorted(vals)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


_EMOJI_SINGLE_RE = re.compile(
    "[\U0001F1E6-\U0001F1FF]{2}|[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2764\u2705\u274C]"
)


_GREEN_RE = re.compile(
    r"\b(?:любл\w*|скуча\w*|обним\w*|целу\w*|нежн\w*|спасиб\w*|молод\w*|"
    r"умниц\w*|умничк\w*|красив\w*|солнышк\w*|зайк\w*|котик\w*|родн\w*|"
    r"горжусь|береги\w*|отдохн\w*|поешь|поел\w*|дорог\w*|прекрасн\w*|"
    r"восхит\w*|супер|круто|класс\w*|вау|ого|приятн\w*|лучш(?:ая|ий|ее|ие)|"
    r"радост\w*|мил(?:ая|ый|ое|ые|о)|как\s+ты|ты\s+как|как\s+дела|"
    r"как\s+прош\w*|доброе\s+утро|спокойной\s+ночи|хорошего\s+дня)\b",
    re.IGNORECASE,
)
_RED_RE = re.compile(
    r"\b(?:отстань|заткнись|надоел\w*|бесишь|достал\w*|не\s+пиши|не\s+сейчас|"
    r"не\s+до\s+тебя|мне\s+некогда|уйди|пофиг|всё\s+равно|все\s+равно|"
    r"тупая|тупой|дурак\w*|дура\b|идиот\w*|хватит|не\s+хочу\s+общаться)\b",
    re.IGNORECASE,
)
_WARM_EMOJI = set("❤️💕💖💗💓💞💘💝💟🥰😍😘🤗😊☺😚😙😻💋🌹💐🎁😌")
_COLD_EMOJI = set("😒🙄😑😐😕🙁☹🥶💩🤡👎")
_DRY_WORDS = {"ок", "окей", "ok", "okay", "ага", "угу", "ясно", "понятно",
              "норм", "ладно", "мда", "ну", "да", "нет", "хз"}


def _green_score(text: str) -> int:
    if not text:
        return 0
    score = sum(1 for _ in _GREEN_RE.finditer(text))
    score += sum(1 for e in _EMOJI_SINGLE_RE.findall(text) if e in _WARM_EMOJI)
    return score


def _red_score(text: str) -> int:
    if not text:
        return 0
    score = sum(1 for _ in _RED_RE.finditer(text))
    score += sum(1 for e in _EMOJI_SINGLE_RE.findall(text) if e in _COLD_EMOJI)
    return score


def _is_dry(text: str) -> bool:
    t = re.sub(r"[^\w\s]", "", (text or "").lower()).strip()
    return t in _DRY_WORDS


def _quote(text: str, n: int = 60, frag: str | None = None) -> str:
    """Цитата с окном вокруг найденного фрагмента (а не обрезка с начала)."""
    t = " ".join((text or "").split())
    if len(t) <= n:
        return t
    if frag:
        i = t.lower().find(frag.lower())
        if i >= 0:
            start = max(0, i - n // 3)
            end = min(len(t), start + n)
            start = max(0, end - n)
            pre = "…" if start > 0 else ""
            post = "…" if end < len(t) else ""
            return pre + t[start:end].strip() + post
    return t[:n - 1] + "…"


def history_flags_report(messages: list[dict], owner_id: int | None = None) -> str:
    """Локальный поиск green/red flags (без ИИ). Возвращает готовый блок или ''."""
    if not messages:
        return ""
    seq: list[tuple[datetime | None, int, str]] = []
    people: dict[int, str] = {}
    name_counts: dict[str, int] = {}

    for m in messages:
        try:
            uid = int(m.get("sender_id") or 0)
        except (TypeError, ValueError):
            uid = 0
        name = str(m.get("sender_name") or "").strip()
        if not name or name.isdigit():
            name = "Аноним" if uid == 0 else name
        if uid not in people or (name and people[uid].isdigit()):
            people[uid] = name
        seq.append((_parse_ts(m.get("created_at")), uid, m.get("text") or ""))

    for nm in people.values():
        name_counts[nm] = name_counts.get(nm, 0) + 1

    def _label(uid: int) -> str:
        if owner_id and uid == owner_id:
            return "Ты"
        nm = people.get(uid) or "Аноним"
        if name_counts.get(nm, 0) > 1 and uid:
            nm = f"{nm} (…{str(uid)[-3:]})"
        return nm

    seq.sort(key=lambda x: x[0] or datetime.min)

    green_moments, red_moments = [], []
    p_ts, p_uid, p_text, p_green, p_frag = None, None, "", 0, None
    for ts, uid, text in seq:
        g = _green_score(text)
        r = _red_score(text)
        dry = _is_dry(text)
        frag = None
        gm = _GREEN_RE.search(text) if g else None
        if gm:
            frag = gm.group(0)
        rm = _RED_RE.search(text) if r else None
        if rm:
            frag = rm.group(0)
        gap = (ts - p_ts).total_seconds() if (ts and p_ts) else None
        if r or dry:
            if (p_uid is not None and p_uid != uid and gap is not None
                    and gap <= HISTORY_SESSION_GAP
                    and (p_green or len(p_text) >= 80)):
                red_moments.append({
                    "score": r + 1, "uid": uid, "text": text, "ts": ts,
                    "prev": p_text, "frag": frag, "pfrag": p_frag,
                })
            elif r:
                red_moments.append({
                    "score": r, "uid": uid, "text": text, "ts": ts,
                    "prev": None, "frag": frag, "pfrag": None,
                })
        if g:
            green_moments.append({
                "score": g, "uid": uid, "text": text, "ts": ts,
                "prev": None, "frag": frag, "pfrag": None,
            })
        p_ts, p_uid, p_text, p_green, p_frag = ts, uid, text, g, frag

    def _pick(moments: list, per_person: int = 2, total_cap: int = 3) -> list:
        out, cnt = [], {}
        for m in sorted(
            moments,
            key=lambda x: (-x["score"], -(x["ts"].timestamp() if x["ts"] else 0)),
        ):
            uid = m["uid"]
            if cnt.get(uid, 0) >= per_person:
                continue
            out.append(m)
            cnt[uid] = cnt.get(uid, 0) + 1
            if len(out) >= total_cap:
                break
        return sorted(out, key=lambda x: x["ts"] or datetime.min)

    green_top = _pick(green_moments)
    red_top = _pick(red_moments)
    lines = []
    if green_top or red_top:
        lines.append("🚩 Флаги в переписке:")
        if green_top:
            lines.append("🟢 Тёплые моменты:")
            for m in green_top:
                when = f" · {m['ts']:%d.%m %H:%M}" if m["ts"] else ""
                lines.append(
                    f"  {_label(m['uid'])}: «{_quote(m['text'], 60, m['frag'])}»{when}"
                )
        if red_top:
            lines.append("🔴 Холодные моменты:")
            for m in red_top:
                when = f" · {m['ts']:%d.%m %H:%M}" if m["ts"] else ""
                if m["prev"]:
                    lines.append(
                        f"  {_label(m['uid'])}: «{_quote(m['text'], 30, m['frag'])}» "
                        f"в ответ на «{_quote(m['prev'], 60, m['pfrag'])}»{when}"
                    )
                else:
                    lines.append(
                        f"  {_label(m['uid'])}: «{_quote(m['text'], 60, m['frag'])}»{when}"
                    )
        if not green_top:
            lines.append("🟢 Тёплых моментов не нашлось.")
        if not red_top:
            lines.append("🔴 Холодных моментов не нашлось.")
    else:
        lines.append("🚩 Флагов не найдено — общение ровное.")
    return "\n".join(lines)


def _bar(v: int, vmax: int, width: int = 10) -> str:
    if vmax <= 0:
        return "░" * width
    filled = max(0, min(width, round(width * v / vmax)))
    return "█" * filled + "░" * (width - filled)


_HEAT = "·░▒▓█"


def _heat_cell(v: int, vmax: int) -> str:
    if v <= 0 or vmax <= 0:
        return "·"
    lvl = 1 + min(3, int(4 * v / vmax))
    return _HEAT[lvl]


async def _send_report(sender, text: str, parse_mode: str | None = "HTML",
                       limit: int = 3500):
    """Шлёт отчёт по границам абзацев, чтобы не рвать <pre>-блоки."""
    buf = ""
    for block in text.split("\n\n"):
        while len(block) > limit:
            head, block = block[:limit], block[limit:]
            if buf:
                await sender.send(buf, parse_mode=parse_mode)
                buf = ""
                await asyncio.sleep(0.15)
            await sender.send(head, parse_mode=parse_mode)
            await asyncio.sleep(0.15)
        cand = (buf + "\n\n" + block) if buf else block
        if len(cand) > limit and buf:
            await sender.send(buf, parse_mode=parse_mode)
            await asyncio.sleep(0.15)
            buf = block
        else:
            buf = cand
    if buf:
        await sender.send(buf, parse_mode=parse_mode)


def build_history_stats(messages: list[dict], owner_id: int | None = None,
                        source: str = "db", meta: dict | None = None,
                        include_flags: bool = True) -> str:
    """Подробная статистика переписки по фактической выборке (без ИИ).

    Возвращает HTML-текст: обычные строки + <pre>-графики (моноширинно).
    Доли считаются от фактического числа сообщений — без экстраполяций.
    """
    if not messages:
        return (
            "📭 История пока пуста.\n\n"
            "Бот начал собирать переписку с момента подключения — "
            "напиши `.history` позже, чтобы увидеть статистику."
        )

    total = len(messages)
    people: dict[int, dict] = {}
    seq: list[tuple[datetime | None, int, str]] = []
    words: dict[str, int] = {}
    emojis: dict[str, int] = {}
    hours: dict[int, int] = {}
    day_counts: dict = {}
    weekday_counts = [0] * 7
    heat = [[0] * 6 for _ in range(7)]
    del_total = 0
    short_n = 0
    long_n = 0
    longest = None

    def _person(uid: int, name: str) -> dict:
        if uid not in people:
            people[uid] = {
                "name": name or "Аноним", "count": 0, "chars": 0,
                "init": 0, "resp": [], "questions": 0,
                "deleted": 0, "dbl": 0,
            }
        elif name and (people[uid]["name"].isdigit() or people[uid]["name"] == "Аноним"):
            people[uid]["name"] = name
        return people[uid]

    for m in messages:
        try:
            uid = int(m.get("sender_id") or 0)
        except (TypeError, ValueError):
            uid = 0
        name = str(m.get("sender_name") or "").strip()
        if not name or name.isdigit():
            name = "Аноним" if uid == 0 else name
        text = m.get("text") or ""
        ts = _parse_ts(m.get("created_at"))
        p = _person(uid, name)
        p["count"] += 1
        p["chars"] += len(text)
        if "?" in text:
            p["questions"] += 1
        try:
            is_deleted = int(m.get("deleted") or 0)
        except (TypeError, ValueError):
            is_deleted = 0
        if is_deleted:
            p["deleted"] += 1
            del_total += 1
        if len(text) < 15:
            short_n += 1
        if len(text) >= 80:
            long_n += 1
        if longest is None or len(text) > longest["len"]:
            longest = {"len": len(text), "uid": uid, "text": text}
        if ts is not None:
            hours[ts.hour] = hours.get(ts.hour, 0) + 1
            day_counts[ts.date()] = day_counts.get(ts.date(), 0) + 1
            weekday_counts[ts.weekday()] += 1
            heat[ts.weekday()][min(5, ts.hour // 4)] += 1
        for w in re.findall(r"[а-яёa-z0-9']+", text.lower()):
            if len(w) >= 3 and w not in HISTORY_STOPWORDS and not w.isdigit():
                words[w] = words.get(w, 0) + 1
        for em in _EMOJI_SINGLE_RE.findall(text):
            emojis[em] = emojis.get(em, 0) + 1
        seq.append((ts, uid, text))

    seq.sort(key=lambda x: x[0] or datetime.min)

    # Диалоги (сессии), ответы и «двойные» сообщения
    total_init = 0
    prev_ts, prev_uid = None, None
    sess_lens: list[int] = []
    cur_len = 0
    for ts, uid, _text in seq:
        gap = (ts - prev_ts).total_seconds() if (ts and prev_ts) else None
        if prev_uid is None or (gap is not None and gap > HISTORY_SESSION_GAP):
            if cur_len:
                sess_lens.append(cur_len)
            cur_len = 1
            people[uid]["init"] += 1
            total_init += 1
        else:
            cur_len += 1
            if prev_uid == uid:
                people[uid]["dbl"] += 1
            elif gap is not None and gap <= HISTORY_SESSION_GAP:
                people[uid]["resp"].append(gap)
        prev_ts, prev_uid = ts, uid
    if cur_len:
        sess_lens.append(cur_len)

    ranked = sorted(people.items(), key=lambda kv: -kv[1]["count"])

    def _share(v: int, whole: int) -> int:
        return round(100 * v / whole) if whole else 0

    name_counts: dict[str, int] = {}
    for p in people.values():
        name_counts[p["name"]] = name_counts.get(p["name"], 0) + 1

    def _label(uid: int, p: dict) -> str:
        if owner_id and uid == owner_id:
            return "Ты"
        nm = p["name"]
        if name_counts.get(nm, 0) > 1 and uid:
            nm = f"{nm} (…{str(uid)[-3:]})"
        return html.escape(nm)

    ts_list = [t for t, _, _ in seq if t]
    lines = [f"📊 История чата — {total} {_plural(total, 'сообщение', 'сообщения', 'сообщений')}"]
    if ts_list:
        first_ts, last_ts = ts_list[0], ts_list[-1]
        days = max(1, (last_ts.date() - first_ts.date()).days + 1)
        per_day_txt = f"{total / days:.1f}".rstrip("0").rstrip(".")
        if first_ts.year == last_ts.year:
            period = f"{first_ts:%d.%m %H:%M} → {last_ts:%d.%m %H:%M}"
        else:
            period = f"{first_ts:%d.%m.%Y %H:%M} → {last_ts:%d.%m.%Y %H:%M}"
        lines.append(f"📅 {period} · {days} дн. · ~{per_day_txt} сообщ./день")

    if source == "mtproto":
        sess = (meta or {}).get("session")
        src = "📋 Источник: MTProto — реальная история чата"
        if sess:
            src += f" (сессия {html.escape(str(sess))})"
        lines.append(src)
        req = (meta or {}).get("requested")
        if req and total >= req:
            lines.append(f"   Показаны последние {total}; больше: `.history 5000`")
    else:
        lines.append(
            "📋 Источник: сообщения, собранные ботом после подключения "
            "(MTProto не подключён — это НЕ вся переписка)."
        )
        lines.append(
            "   Вся история: `.mtproto <api_id> <api_hash>` + `python mtproto_login.py`"
        )

    lines.append("\n👥 Активность:")
    for uid, p in ranked[:6]:
        avg = p["chars"] // p["count"]
        lines.append(
            f"  {_label(uid, p)}: {p['count']} ({_share(p['count'], total)}%) · ср. {avg} симв."
        )
    if len(ranked) > 6:
        rest = len(ranked) - 6
        lines.append(f"  … и ещё {rest} {_plural(rest, 'участник', 'участника', 'участников')}")

    if include_flags:
        flags_text = history_flags_report(messages, owner_id)
        if flags_text:
            lines.append("\n" + html.escape(flags_text))

    lines.append("\n💘 Кто заинтересован больше:")
    scores = []
    for uid, p in ranked[:6]:
        med = _median(p["resp"]) if p["resp"] else None
        speed = HISTORY_SESSION_GAP / (HISTORY_SESSION_GAP + med) if med is not None else 0.0
        score = (0.40 * (p["count"] / total)
                 + 0.35 * (p["init"] / total_init if total_init else 0)
                 + 0.25 * speed)
        scores.append((uid, p, score))
    scores.sort(key=lambda t: -t[2])
    for uid, p, score in scores:
        pct = round(score * 100)
        filled = max(1, min(10, round(score * 10)))
        bar = "█" * filled + "░" * (10 - filled)
        arrow = " ← больше вовлечён" if (uid, p, score) == scores[0] and len(scores) > 1 else ""
        lines.append(f"  {_label(uid, p)}: {bar} {pct}%{arrow}")
    lines.append("   формула: сообщения 40% · инициатива 35% · скорость 25%")

    if len(ranked) > 1:
        inits = sorted(ranked, key=lambda kv: -kv[1]["init"])
        top = inits[0]
        lines.append(
            f"\n🎯 Кто пишет первым: {_label(*top)} — "
            f"{top[1]['init']} из {total_init} "
            f"{_plural(total_init, 'диалога', 'диалогов', 'диалогов')}"
        )
        others = " · ".join(f"{_label(uid, p)} — {p['init']}" for uid, p in inits[1:4])
        if others:
            lines.append(f"  Остальные: {others}")

        lines.append("\n⏱ Скорость ответа (медиана):")
        for uid, p in ranked[:6]:
            if p["resp"]:
                lines.append(
                    f"  {_label(uid, p)}: ~{_fmt_dur(_median(p['resp']))} "
                    f"({len(p['resp'])} отв.)"
                )
            else:
                lines.append(f"  {_label(uid, p)}: —")

    if hours:
        windows: dict[int, int] = {}
        for h, n in hours.items():
            w = (h // 4) * 4
            windows[w] = windows.get(w, 0) + n
        w_start, w_n = max(windows.items(), key=lambda kv: kv[1])
        night = sum(n for h, n in hours.items() if 0 <= h < 6)
        lines.append(
            f"\n🕐 Пик активности: {w_start:02d}:00–{w_start + 4:02d}:00 ({w_n} сообщ.) · "
            f"ночью (0–6) {_share(night, total)}%"
        )

        def _pre(rows: list[str]) -> str:
            return "<pre>" + "\n".join(rows) + "</pre>"

        lines.append("\n📊 Графики:")
        w4 = [sum(hours.get(h, 0) for h in range(w, w + 4)) for w in range(0, 24, 4)]
        wm = max(w4) or 1
        lines.append("🕓 По времени суток (4-часовые окна):")
        lines.append(_pre([
            f"{w:02d}–{w + 4:02d} {_bar(n, wm)} {n:>4}"
            for w, n in zip(range(0, 24, 4), w4)
        ]))

        wd = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
        wm = max(weekday_counts) or 1
        lines.append("📅 По дням недели:")
        lines.append(_pre([
            f"{wd[i]} {_bar(v, wm)} {v:>4}" for i, v in enumerate(weekday_counts)
        ]))

        hm = max(max(row) for row in heat) or 1
        head = "   " + "".join(f"{h:>4}" for h in range(0, 24, 4))
        heat_rows = [head]
        for i in range(7):
            heat_rows.append(
                f"{wd[i]} " + "".join(f"  {_heat_cell(heat[i][j], hm)} " for j in range(6))
            )
        lines.append("🔥 Тепловая карта (день × время):")
        lines.append(_pre(heat_rows))

        if day_counts:
            days_last = sorted(day_counts.items())[-7:]
            dm = max(n for _, n in days_last) or 1
            lines.append("📈 По дням (последние 7 с сообщениями):")
            lines.append(_pre([
                f"{d:%d.%m} {_bar(n, dm)} {n:>4}" for d, n in days_last
            ]))

    q_total = sum(1 for _, _, t in seq if "?" in t)
    avg_len = sum(len(t) for _, _, t in seq) // total
    q_by = ""
    if len(ranked) > 1:
        q_by = " · " + " · ".join(
            f"{_label(uid, p)} {p['questions']}" for uid, p in ranked[:4]
        )
    lines.append(f"❓ Вопросов: {_share(q_total, total)}% ({q_total} из {total}){q_by}")
    lines.append(f"📏 Средняя длина: {avg_len} симв. · диалогов (сессий): {total_init}")
    if longest:
        lines.append(
            f"✍️ Коротких (<15): {_share(short_n, total)}% · "
            f"длинных (80+): {_share(long_n, total)}% · "
            f"максимум {longest['len']} симв. — "
            f"{_label(longest['uid'], people[longest['uid']])}"
        )
    if len(ranked) > 1:
        lines.append("🔁 Пишут подряд: " + " · ".join(
            f"{_label(uid, p)} {_share(p['dbl'], p['count'])}%" for uid, p in ranked[:4]
        ))
    if sess_lens and len(sess_lens) > 1:
        lines.append(f"🧵 Самый длинный диалог: {max(sess_lens)} сообщ.")
    if day_counts:
        bd, bn = max(day_counts.items(), key=lambda kv: kv[1])
        lines.append(f"🏆 Рекорд дня: {bd:%d.%m} — {bn} сообщ.")
    if del_total:
        del_by = " · ".join(
            f"{_label(uid, p)} {p['deleted']}" for uid, p in ranked[:4] if p["deleted"]
        )
        lines.append(
            f"🗑 Удалено: {del_total} ({_share(del_total, total)}%)"
            + (f" · {del_by}" if del_by else "")
        )
    if words:
        top_w = sorted(words.items(), key=lambda kv: -kv[1])[:5]
        lines.append("🔥 Слова: " + ", ".join(
            f"{html.escape(w)} ({n})" for w, n in top_w
        ))
    if emojis:
        top_e = sorted(emojis.items(), key=lambda kv: -kv[1])[:5]
        lines.append("😊 Эмодзи: " + " ".join(f"{html.escape(e)} ({n})" for e, n in top_e))
    if total < 30:
        lines.append(
            f"\n⚠️ Мало данных ({total} сообщ.) — проценты и вовлечённость ориентировочны."
        )

    return "\n".join(lines)


def _prepare_ai_transcript(messages: list[dict], owner_id: int | None,
                           cap: int = 600) -> list[str]:
    """Компактная выборка переписки для ИИ: сигнальные + равномерные по времени."""
    def _sig(m: dict) -> int:
        t = m.get("text") or ""
        return _green_score(t) + _red_score(t) + (1 if len(t) >= 150 else 0)

    chosen = list(messages)
    if len(messages) > cap:
        step = max(1, len(messages) // cap)
        chosen = messages[::step][:cap]
        taken = {id(m) for m in chosen}
        for m in sorted(messages, key=lambda x: -_sig(x)):
            if len(chosen) >= cap:
                break
            if id(m) not in taken and _sig(m) > 0:
                chosen.append(m)
                taken.add(id(m))
        chosen.sort(key=lambda m: m.get("created_at") or "")

    lines = []
    for m in chosen:
        ts = (m.get("created_at") or "").strip()
        when = f"{ts[8:10]}.{ts[5:7]} {ts[11:16]}" if len(ts) >= 16 else "—"
        try:
            uid = int(m.get("sender_id") or 0)
        except (TypeError, ValueError):
            uid = 0
        nm = (m.get("sender_name") or "").strip()
        if owner_id and uid == owner_id:
            name = "Ты"
        elif not nm or nm.isdigit():
            name = "Собеседник"
        else:
            name = nm
        text = " ".join((m.get("text") or "").split())[:90]
        try:
            is_del = int(m.get("deleted") or 0)
        except (TypeError, ValueError):
            is_del = 0
        lines.append(f"[{when}] {name}: {text}" + (" (удалено)" if is_del else ""))
    return lines


async def _history_ai(sender, messages: list[dict], owner_id: int | None,
                      source: str, limit: int = 0):
    """Разбор переписки нейросетью (строго по-русски): флаги + итог + совет."""
    transcript = _prepare_ai_transcript(messages, owner_id)
    authors: dict[str, int] = {}
    for m in messages:
        try:
            uid = int(m.get("sender_id") or 0)
        except (TypeError, ValueError):
            uid = 0
        nm = "Ты" if owner_id and uid == owner_id else (m.get("sender_name") or "")
        nm = (nm or "").strip()
        if not nm or nm.isdigit():
            nm = "Собеседник"
        authors[nm] = authors.get(nm, 0) + 1
    top = sorted(authors.items(), key=lambda kv: -kv[1])[:4]
    authors_line = ", ".join(f"{n} — {c}" for n, c in top)
    deleted_n = 0
    for m in messages:
        try:
            deleted_n += 1 if int(m.get("deleted") or 0) else 0
        except (TypeError, ValueError):
            pass

    prompt = (
        "Ты — внимательный русскоязычный аналитик переписки. "
        "ОТВЕЧАЙ ТОЛЬКО НА РУССКОМ ЯЗЫКЕ (английский запрещён, кроме имён и цитат).\n"
        f"Ниже реальные сообщения из чата в формате [дата время] Автор: текст. "
        f"Всего в выборке {len(transcript)} сообщений. Участники: {authors_line}.\n\n"
        "Сделай разбор по плану:\n"
        "1) 🟢 Зелёные флаги — до 6 тёплых, заботливых, поддерживающих моментов.\n"
        "2) 🔴 Красные флаги — до 6 холодных, безразличных, резких или токсичных.\n"
        "3) 💡 Итог — 1–2 предложения о том, как выглядит общение.\n"
        "4) 🧭 Совет — 1 предложение, что можно улучшить.\n\n"
        "Правила:\n"
        "• Оценивай ОБОИХ участников; не ограничивайся одним автором.\n"
        "• Цитируй дословно только текст из списка, в «кавычках».\n"
        "• У каждой цитаты — [дата/время] и автор как в списке.\n"
        "• Объяснение — до 12 слов.\n"
        "• Сообщения с пометкой (удалено) позже были удалены — учитывай осторожно.\n"
        "• Если моментов меньше — напиши сколько нашёл; ничего не выдумывай.\n\n"
        "Формат:\n"
        "🟢 Зелёные флаги:\n• [дата] Автор: «цитата» — объяснение\n"
        "🔴 Красные флаги:\n• [дата] Автор: «цитата» — объяснение\n"
        "💡 Итог: …\n🧭 Совет: …\n\n"
        "Переписка:\n" + "\n".join(transcript)
    )

    status = await sender.send("🧠 ИИ ищет флаги и готовит разбор…")
    answer, error = await ai_ask_ru(prompt, prefer_quality=True)
    if not answer:
        local = history_flags_report(messages, owner_id)
        if error and "не по-русски" in error:
            note = "⚠️ ИИ ответил не по-русски — показываю локальный анализ флагов:"
        else:
            note = "⚠️ ИИ недоступен — локальный анализ флагов:"
        text = (note + "\n\n" + local) if local else f"❌ ИИ недоступен.\n{error}"
        await sender.edit(status.message_id, text, parse_mode=None)
        return

    src = "MTProto" if source == "mtproto" else "собрано ботом"
    head = (f"🚩 Флаги и разбор (ИИ) · {len(transcript)} из {len(messages)} сообщ. · {src}\n"
            f"👥 {authors_line}")
    if deleted_n:
        head += f"\n🗑 Удалённых в выборке: {deleted_n}"
    tail = ("\n\n⚠️ Сгенерировано нейросетью — может ошибаться. "
            "Текст переписки отправлен AI-провайдеру.")
    full = head + "\n\n" + answer + tail
    first = True
    for i in range(0, len(full), 3900):
        chunk = full[i:i + 3900]
        if first:
            try:
                await sender.edit(status.message_id, chunk, parse_mode=None)
            except Exception:
                await sender.send(chunk, parse_mode=None)
            first = False
        else:
            await sender.send(chunk, parse_mode=None)
            await asyncio.sleep(0.2)


# Компенсация рассинхрона системных часов для MTProto:
# если локальное время спешит, сервер отвечает BadMsgNotification[17],
# и pyrogram возвращает "мусор" вместо ответа RPC.
_mt_time_offset = 0.0   # локальное − серверное, сек
_mt_time_synced_at = 0.0


def apply_mt_time_offset(offset: float):
    """Патчит время в MsgId pyrogram: msg_id считаются из (время − offset)."""
    global _mt_time_offset, _mt_time_synced_at
    _mt_time_offset = float(offset)
    _mt_time_synced_at = time.time()
    try:
        import pyrogram.session.internals.msg_id as _mid

        class _TimeShim:
            @staticmethod
            def time():
                return time.time() - _mt_time_offset

        _mid.time = _TimeShim()
    except Exception as e:
        log.info("MT time patch failed: %s", str(e)[:100])


async def sync_mtproto_time(force: bool = False, timeout: float = 8) -> bool:
    """Сверяет время с сервером (HTTP Date) и патчит MsgId pyrogram.

    Повторно — не чаще раза в 5 минут (force — всегда).
    Источники перебираются по очереди, пока один не ответит.
    """
    global _mt_time_synced_at
    if not force and _mt_time_synced_at and time.time() - _mt_time_synced_at < 300:
        return True
    try:
        import aiohttp
        from email.utils import parsedate_to_datetime
    except Exception as e:
        log.info("MTProto time sync unavailable: %s", str(e)[:100])
        return False

    urls = (
        "https://www.cloudflare.com/",
        "https://www.google.com/",
        "https://api.telegram.org/",
    )
    for url in urls:
        try:
            async with aiohttp.ClientSession() as sess:
                async with sess.head(
                    url,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                    allow_redirects=True,
                ) as r:
                    date_hdr = r.headers.get("Date")
            if not date_hdr:
                continue
            server_ts = parsedate_to_datetime(date_hdr).timestamp()
            offset = time.time() - server_ts
            if abs(offset) > 86400:
                log.info("MTProto time sync (%s): suspicious offset %.0fs, skip", url, offset)
                continue
            apply_mt_time_offset(offset)
            log.info("MTProto time sync ok (%s): offset %.1fs", url, offset)
            return True
        except Exception as e:
            log.info("MTProto time sync (%s) failed: %s", url, str(e)[:100])
    log.info("MTProto time sync: all sources failed")
    return False


async def _store_mtproto_session(name: str, session_string: str,
                                 user_id: int | None = None) -> None:
    """Сохраняет строку сессии MTProto в SQLite и Neon (чтобы не терялась)."""
    if not session_string:
        return
    if user_id:
        try:
            ac_path = os.path.join(BASE_DIR, "autosender.db")
            with sqlite3.connect(ac_path, timeout=10) as ac:
                ac.execute(
                    "CREATE TABLE IF NOT EXISTS user_sessions "
                    "(user_id INTEGER PRIMARY KEY, session_string TEXT)"
                )
                ac.execute(
                    "REPLACE INTO user_sessions (user_id, session_string) VALUES (?, ?)",
                    (user_id, session_string),
                )
        except Exception as e:
            log.info("MTProto session local save fail: %s", str(e)[:120])
    if neondb.enabled():
        ok = await neon_call(neondb.save_mtproto_session, name, session_string, user_id)
        log.info("MTProto session %s -> Neon: %s", name, "ok" if ok else "fail")


def webapp_base_url() -> str:
    """Публичный адрес веб-сервера бота для Web App."""
    url = (os.getenv("WEBAPP_URL") or os.getenv("PUBLIC_URL") or "").strip().rstrip("/")
    if url:
        return url if url.startswith("http") else "https://" + url
    dom = (os.getenv("RAILWAY_PUBLIC_DOMAIN") or os.getenv("RAILWAY_STATIC_URL")
           or os.getenv("RENDER_EXTERNAL_HOSTNAME") or "").strip()
    if not dom:
        return ""
    dom = dom.replace("https://", "").replace("http://", "").strip("/")
    return "https://" + dom


def _webapp_login_url(user_id: int) -> str | None:
    """Одноразовая ссылка на Web App, привязанная к пользователю Telegram."""
    base = webapp_base_url()
    if not base:
        return None
    now = time.time()
    for k, (_, ts) in list(_web_login_tokens.items()):
        if now - ts > MT_LOGIN_TTL:
            _web_login_tokens.pop(k, None)
    tok = secrets.token_urlsafe(18)
    _web_login_tokens[tok] = (int(user_id), now)
    return f"{base}/mtproto?t={tok}"


def _webapp_login_markup(user_id: int) -> InlineKeyboardMarkup | None:
    url = _webapp_login_url(user_id)
    if not url:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🌐 Войти в Telegram", web_app=WebAppInfo(url=url))]]
    )


def _validate_telegram_initdata(init_data: str) -> int | None:
    """Проверяет подпись Telegram Web App initData и возвращает id пользователя."""
    if not init_data or not TOKEN:
        return None
    try:
        from urllib.parse import parse_qsl
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = pairs.pop("hash", "")
        if not received_hash:
            return None
        check_string = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
        secret_key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, received_hash):
            return None
        auth_date = int(pairs.get("auth_date") or 0)
        if auth_date and time.time() - auth_date > 86400:
            return None
        user = json.loads(pairs.get("user") or "{}")
        uid = int(user.get("id") or 0)
        return uid or None
    except Exception:
        return None


def _web_auth_user_id(data: dict) -> int | None:
    uid = _validate_telegram_initdata(str(data.get("init_data") or ""))
    if uid:
        return uid
    tok = str(data.get("token") or "").strip()
    if tok:
        rec = _web_login_tokens.get(tok)
        if rec and time.time() - rec[1] <= MT_LOGIN_TTL:
            return rec[0]
    return None


async def _mt_web_cleanup() -> None:
    now = time.time()
    for sid, p in list(pending_web_login.items()):
        if now - p["ts"] > MT_LOGIN_TTL:
            pending_web_login.pop(sid, None)
            try:
                await p["app"].disconnect()
            except Exception:
                pass


async def _mt_web_finalize(pend: dict) -> bool:
    """Экспортирует строку сессии после входа и сохраняет её в БД."""
    app = pend.get("app")
    sess_str = None
    try:
        sess_str = await app.export_session_string()
    except Exception as e:
        log.info("WebApp MTProto export fail: %s", str(e)[:150])
    try:
        await app.disconnect()
    except Exception:
        pass
    if not sess_str:
        return False
    await _store_mtproto_session(f"acc_{pend['user_id']}", sess_str, pend["user_id"])
    return True


async def _load_mtproto_session_string(user_id: int) -> tuple[str | None, str | None]:
    """Ищет сессию пользователя в SQLite, затем в Neon. (строка, имя)."""
    try:
        ac_path = os.path.join(BASE_DIR, "autosender.db")
        if os.path.exists(ac_path):
            with sqlite3.connect(ac_path, timeout=10) as ac:
                row = ac.execute(
                    "SELECT session_string FROM user_sessions WHERE user_id = ?", (user_id,)
                ).fetchone()
                if row and row[0]:
                    return row[0], f"acc_{user_id}"
    except Exception:
        pass
    if neondb.enabled():
        try:
            rows = await neon_call(neondb.get_mtproto_sessions) or []
        except Exception:
            rows = []
        for r in rows:
            if r.get("user_id") == user_id and r.get("session_string"):
                return r["session_string"], (r.get("name") or f"acc_{user_id}")
    return None, None


async def fetch_history_pyrogram(chat_id: int, limit: int,
                                 user_id: int | None = None,
                                 info: dict | None = None) -> list[dict] | None:
    """Реальная история чата через MTProto (Pyrogram).

    Нужны TG_API_ID/TG_API_HASH и авторизованная сессия (sessions/*.session
    или строка в autosender.db). Возвращает None, если MTProto недоступен.
    info (необязательно) заполняется сведениями об источнике.
    """
    api_id = (os.getenv("TG_API_ID") or os.getenv("TELEGRAM_API_ID") or "").strip()
    api_hash = (os.getenv("TG_API_HASH") or os.getenv("TELEGRAM_API_HASH") or "").strip()
    if not api_id or not api_hash:
        return None
    await sync_mtproto_time()

    candidates = []
    seen_sessions: set[str] = set()

    def _add_string(ss: str, name: str, uid: int | None = None):
        if not ss or ss in seen_sessions:
            return
        seen_sessions.add(ss)
        candidates.append(("string", ss, name, uid))

    if user_id:
        try:
            with sqlite3.connect(os.path.join(BASE_DIR, "autosender.db"), timeout=10) as ac:
                row = ac.execute(
                    "SELECT session_string FROM user_sessions WHERE user_id = ?", (user_id,)
                ).fetchone()
                if row and row[0]:
                    _add_string(row[0], f"acc_{user_id}", user_id)
        except Exception:
            pass
    # Сессии из Neon: постоянное хранилище, переживает перезапуск контейнера
    if neondb.enabled():
        try:
            neon_rows = await neon_call(neondb.get_mtproto_sessions) or []
        except Exception:
            neon_rows = []
        # сначала сессии этого пользователя
        neon_rows.sort(key=lambda r: 0 if (user_id and r.get("user_id") == user_id) else 1)
        for r in neon_rows:
            _add_string(r.get("session_string") or "", r.get("name") or "neon",
                        r.get("user_id"))
    sessions_dir = os.path.join(BASE_DIR, "sessions")
    if os.path.isdir(sessions_dir):
        files = []
        for fn in os.listdir(sessions_dir):
            if fn.endswith(".session"):
                fp = os.path.join(sessions_dir, fn)
                try:
                    files.append((os.path.getmtime(fp), fp, fn))
                except OSError:
                    files.append((0, fp, fn))
        for _, fp, fn in sorted(files, key=lambda t: -t[0]):
            candidates.append(("file", fp[:-8], fn, None))
    if not candidates:
        return None

    try:
        from pyrogram import Client
    except ImportError:
        return None

    for kind, value, name, cand_uid in candidates:
        app = None
        try:
            if kind == "string":
                app = Client(name, api_id=int(api_id), api_hash=api_hash,
                             session_string=value, in_memory=True)
            else:
                app = Client(value, api_id=int(api_id), api_hash=api_hash)
            await asyncio.wait_for(app.connect(), timeout=20)
            try:
                stored_uid = await app.storage.user_id()
            except Exception:
                stored_uid = None
            if not stored_uid:
                log.info("Pyrogram сессия %s не авторизована — нужен mtproto_login.py", name)
                try:
                    await app.disconnect()
                except Exception:
                    pass
                continue
            # Бэкап рабочей сессии в Neon (например, файл sessions/*.session)
            if (kind == "file" or (kind == "string" and not (user_id and cand_uid == user_id))):
                try:
                    ss_bak = await app.export_session_string()
                    await _store_mtproto_session(name, ss_bak, cand_uid)
                except Exception as e:
                    log.info("MTProto session backup (%s) fail: %s", name, str(e)[:120])
            out: list[dict] = []
            try:
                async for m in app.get_chat_history(chat_id=chat_id, limit=limit):
                    text = m.text or m.caption
                    if not text:
                        continue
                    if text.strip().startswith(_HISTORY_SKIP_PREFIXES):
                        continue
                    sender = m.from_user
                    # Сообщения ботов (в т.ч. самого бота через Business) — не участники
                    if sender is None or getattr(sender, "is_bot", False):
                        continue
                    if getattr(m, "via_bot", None) is not None:
                        continue
                    uid = sender.id
                    name_s = sender.first_name or sender.username or str(uid)
                    try:
                        ts = m.date.astimezone().strftime("%Y-%m-%d %H:%M:%S")
                    except Exception:
                        ts = m.date.strftime("%Y-%m-%d %H:%M:%S")
                    out.append({
                        "sender_id": uid, "sender_name": name_s,
                        "text": text[:1000], "created_at": ts,
                        "message_id": m.id,
                    })
            finally:
                try:
                    await app.disconnect()
                except Exception:
                    pass
            out.reverse()
            out.sort(key=lambda d: d["created_at"])
            if info is not None:
                info.update({"session": name, "requested": limit,
                             "received": len(out)})
            return out
        except Exception as e:
            log.info("Pyrogram история (сессия %s) недоступна: %s", name, str(e)[:120])
            if app is not None:
                try:
                    await app.disconnect()
                except Exception:
                    pass
            continue
    return None


MEMES = [
    "https://media.giphy.com/media/3o7aTskHEUdgCQAXde/giphy.gif",
    "https://media.giphy.com/media/3o6Zt481isNVuQI1l6/giphy.gif",
    "https://media.giphy.com/media/3o6ZsV7QfQr3Z1cH8Y/giphy.gif",
    "https://media.giphy.com/media/3o6MbjYBP8WlFfqVl6/giphy.gif",
    "https://media.giphy.com/media/3o7TKMt1VVNkHV2PaE/giphy.gif",
]

TROLLS = [
    "Ахах, ну ты даёшь 😂",
    "Ого, как интересно...",
    "Хмм, спорно 😅",
    "Не каждый поймёт 😎",
    "Ты старался, это важно! 🏆",
    "Бу! Испугался? 😄",
    "Я тут главный 😎",
    "Ну да, что-то в этом есть 🤔",
]

COMPLIMENTS = [
    "Ты просто космос! 💫", "Ты лучший! 🌟", "Ты бриллиант! 💎",
    "Ты горишь! 🔥", "Ты радуга! 🌈", "Ты уникален! 🦄",
    "Ты летишь к успеху! 🚀", "Ты король! 👑", "Ты сильный! 💪", "Ты гений! 🧠",
]

FORTUNES = [
    "Тебя ждёт успех! 🔮", "Будет день — будет пища! 🔮", "Любовь уже рядом! 🔮",
    "Деньги придут неожиданно! 🔮", "Будь осторожен сегодня! 🔮", "Тебя ждёт сюрприз! 🔮",
    "Всё будет хорошо! 🔮", "Ты скоро встретишь важного человека! 🔮",
]

NEKOS = ["😺", "🐱", "😸", "😹", "😻", "🙀", "😽", "🐈", "🐈‍⬛", "🐾", "🎀", "🌸", "💕", "✨"]

HELP_TEXT = """🌟 *SAVEMOD BOT* 🌟

👑 *Основные*
`.help` — список команд
`.menu` — меню
`.ping` — задержка
`.time` — текущее время
`.id` — ID пользователя
`.profile` — профиль
`.info` — краткая инфо
`.stats` — статистика
`.funstats` — игровая статистика
`.check` — инфо о файле (ответ на файл)
`.sw` — сменить раскладку (ответ на сообщение)

🧠 *AI*
`.gpt <вопрос>` — спросить ИИ
`.ai` — живые проверки AI-провайдеров (кто сейчас отвечает)
`.aimodels` — порядок моделей для всех AI-задач (`.aimodels set …`)
`.trol ai <текст>` — ИИ-троллинг в ответ (ответом или текстом; `.trol` — настройки)
`.holiday <праздник>` — поздравление (`.holiday | кому`, `.holiday` — настройки)
`.fullai` — ИИ копирует твой стиль, отвечает и пишет первым (`.fullai` — настройки)
`.презентация <тема>` — презентация от ИИ (`.презентация настройка` — слайды, картинки, формат)

🎨 *Форматирование* (ответ на сообщение)
`.bold` `.italic` `.monospace` `.underline` `.leet`
`.upper` `.lower` `.reverse` `.mirror` `.slutter` `.zalgo`
`.uwu` — текст в стиле кавай
`.len` — длина текста

🌸 *Кавай-режим*
`.kawaii` — вкл/выкл: твои сообщения автоматически переписываются в милый стиль
`.kawaii on` `.kawaii off`
`.kawaii` (ответ на сообщение) — переписать это сообщение прямо сейчас
`.kawaii <текст>` — переписать свой текст

🎮 *Игры*
`.flip` `.dice` `.ttt` `.guess` `.rps` `.roulette` `.slot`
`.dart` `.basket` `.football` `.bowling` `.fortune` `.love`
`.math` — быстрый счёт (5 вопросов)
`.wordle` — игра в слова (5 букв)
`.hangman` — виселица
`.memory` — найди пары (память)
`.battle` — битва с ботом
`.random <от> <до>` — случайное число
`.roll <кол-во>` — бросить кости

🎭 *Развлечения*
`.choose` `.spam` `.typing` `.trol` `.compliment` `.nk`
`.gifts` `.short` `.reply` `.meme`
`.joke` — шутка
`.quote` — цитата
`.8ball <вопрос>` — магический шар
`.rate <текст>` — оценка 0-10
`.ship <имя1> <имя2>` — совместимость
`.horoscope <знак>` — гороскоп
`.hug` `.slap` `.pat` `.wink` `.dance` `.cry` `.kiss` `.smile` `.laugh` `.facepalm` `.clap` `.poke`

⚡ *Утилиты*
`.calc` — калькулятор
`.note` — заметки
`.remind` — напоминания
`.weather <город>` — погода
`.translate` (ответ на сообщение) — перевод
`.wiki <запрос>` — Википедия
`.ip <IP>` — инфо по IP
`.urban <слово>` — город сленга
`.currency <сумма> <валюта>` — курс валют
`.qr <текст>` — QR-код
`.timer <секунды>` — таймер
`.afk [текст]` — автоответ
`.antimute` — антимут в этом чате

🤖 *Автоответчик*
`.auto` — настройки автоответчика
`.auto on [текст]` `.auto off`
`.auto set <текст>` — задать ответ
`.auto keyword <слово>` — отвечать только на слово

⚡ *Мгновенный автоответ в ЛС*
`.instant on [текст]` — отвечать сразу на каждое входящее
`.instant set <текст>` — свой текст (`{name}` — имя собеседника)
`.instant off` — выключить

📊 *История чата*
`.history [50-30000]` — подробная статистика: активность, скорость,
  вовлечённость, графики по часам/дням/неделе, слова, эмодзи,
  удалённые сообщения + 🚩 локальные green/red flags
`.history ai …` — то же + глубокий AI-анализ (эмоции, динамика,
  конфликты, профили, AI Verdict и др.; только на русском)
`.history help` — все режимы: verdict, psycho, love, dynamics,
  patterns, pauses, warm, cold, conflicts, events, topics, words,
  compare, day/week/month, ask <вопрос>, context <id>, export, stop
`.mtproto <api_id> <api_hash>` — ключи с my.telegram.org,
  чтобы читать СТАРУЮ переписку (до 5000 сообщений)
`.login <номер>` → `.code <код>` — вход в аккаунт MTProto
  (код придёт в Telegram)

🗑 *Удалённые сообщения*
`.deleted` — последние удалённые сообщения (со ссылкой на автора)
`.edits` — последние изменённые сообщения (было → стало)
`.deleted clear` — очистить

🛡 *Защита*
`.mute` `.unmute` — мут/размут (ответом; в ЛС — без ответа)

📸 *Медиа* (ответ на медиа)
`.lq` — шакалить фото
`.ench` — улучшить фото

💡 Команды работают и в личке с ботом, и в любом чате через Telegram Business."""

INSTRUCTION_TEXT = """📖 *Инструкция*

*Как подключить (Telegram Business):*
1. Открой Настройки → Telegram Business → Чат-боты
2. Добавь бота и включи права
3. Включи "Отвечать в личных чатах" (и "Читать все сообщения" для групп)
4. Готово — пиши `.help` в любом чате

*Как пользоваться в личке с ботом:*
Просто напиши `.help` или `/help` — команды работают и там.
🗑 *Удалённые:* `.deleted` — сохранённые удалённые сообщения (`.deleted all`, `.deleted clear`)
✏️ *Изменённые:* `.edits` — история правок (`.edits all`)
🕵️ *OSINT:* `.dox` — поиск по открытым источникам (username, email, телефон, TG)

*Основные команды:*
`.help` — список
`.menu` — кнопочное меню
`.gpt <вопрос>` — AI-ассистент"""

FUNCTIONS_TEXT = """🧰 *Функционал*

👤 *Профиль:* `.profile` `.info` `.id` `.stats` `.funstats` `.time`
🛡 *Защита:* `.mute` `.unmute` `.afk` `.antimute`
⚡ *Утилиты:* `.ping` `.calc` `.note` `.remind` `.weather` `.translate` `.wiki` `.ip` `.urban` `.currency` `.qr` `.timer`
📅 *Расписание:* `.schedule` — своё расписание, утренняя/вечерняя рассылка, каникулы, изменения
🎨 *Форматирование:* `.bold` `.italic` `.monospace` `.underline` `.leet` `.upper` `.lower` `.reverse` `.mirror` `.slutter` `.zalgo` `.kawaii` `.uwu` `.len`
🎮 *Игры:* `.flip` `.dice` `.ttt` `.guess` `.rps` `.roulette` `.slot` `.dart` `.basket` `.football` `.bowling` `.fortune` `.love` `.math` `.wordle` `.hangman` `.memory` `.battle` `.random` `.roll`
🎭 *Развлечения:* `.choose` `.spam` `.typing` `.trol` `.compliment` `.nk` `.gifts` `.short` `.reply` `.meme` `.joke` `.quote` `.8ball` `.rate` `.ship` `.horoscope` `.hug` `.slap` `.pat` `.wink` `.dance` `.cry` `.kiss` `.smile` `.laugh` `.facepalm` `.clap` `.poke`
📸 *Медиа:* `.lq` `.ench`
🤖 *Автоответчик:* `.auto` `.instant`
📊 *История:* `.history`
🗑 *Удалённые:* `.deleted`
✏️ *Изменённые:* `.edits`
🧠 *AI:* `.gpt` `.ai` `.aimodels` `.trol ai` `.holiday` `.fullai` `.презентация`
🕵️ *OSINT:* `.dox [@ник] [+номер]` — открытые профили с подтверждением,
   только по открытым данным, без баз утечек/номерных баз

Всего команд: 90+"""


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📖 Инструкция", callback_data="menu_instruction"),
                InlineKeyboardButton(text="🧰 Функционал", callback_data="menu_functions"),
            ],
            [
                InlineKeyboardButton(text="⚙️ Настройки", callback_data="menu_settings"),
                InlineKeyboardButton(text="🆘 Поддержка", callback_data="menu_support"),
            ],
        ]
    )


def settings_keyboard(kawaii: bool, antimute: bool) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🌸 Кавай: {'вкл' if kawaii else 'выкл'}",
                    callback_data="set_kawaii",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"🛡 Антимут: {'вкл' if antimute else 'выкл'}",
                    callback_data="set_antimute",
                )
            ],
            [InlineKeyboardButton(text="🔄 Обновить", callback_data="menu_settings")],
        ]
    )


# ============================================================
# BUSINESS CONNECTION
# ============================================================

async def sync_business_connections():
    """Валидирует сохранённые подключения через getBusinessConnection.
    Метода getMyConnections в Bot API нет, поэтому проверяем каждое
    сохранённое connection_id и убираем отключённые."""
    with db() as c:
        rows = c.execute(
            "SELECT user_id, connection_id FROM business_connections WHERE is_enabled = 1"
        ).fetchall()
    if not rows:
        log.info("Синхронизация: сохранённых подключений нет")
        return 0

    alive = 0
    for row in rows:
        conn_id = row["connection_id"]
        try:
            from aiogram.methods import GetBusinessConnection
            res = await bot(GetBusinessConnection(business_connection_id=conn_id))
            if res and getattr(res, "is_enabled", True):
                alive += 1
            else:
                remove_connection(row["user_id"])
                log.info("Sync: подключение отключено user=%s", row["user_id"])
        except Exception as e:
            # Подключение удалено или недоступно — помечаем отключённым
            desc = str(e)
            if "connection is deactivated" in desc.lower() or "not found" in desc.lower():
                remove_connection(row["user_id"])
                log.info("Sync: подключение снято user=%s (%s)", row["user_id"], desc[:80])
            else:
                alive += 1
                log.warning("Sync: не удалось проверить conn=%s: %s", conn_id, desc[:80])
        await asyncio.sleep(0.3)

    log.info("Синхронизация: активных подключений %d из %d", alive, len(rows))
    return alive


async def resolve_owner(conn_id: str) -> int | None:
    """Владелец подключения. Если connection_id неизвестен — запрашиваем
    getBusinessConnection и регистрируем владельца (подключение могло
    произойти, пока бот был выключен)."""
    if not conn_id:
        return None
    owner = get_owner_by_connection(conn_id)
    if owner:
        return owner
    try:
        from aiogram.methods import GetBusinessConnection
        res = await bot(GetBusinessConnection(business_connection_id=conn_id))
        if res and getattr(res, "user", None) and getattr(res, "is_enabled", True):
            save_connection(res.user.id, conn_id)
            log.info("Auto-registered business owner user=%s conn=%s", res.user.id, conn_id)
            return res.user.id
    except Exception as e:
        log.warning("getBusinessConnection(%s): %s", conn_id, e)
    return None


@dp.business_connection()
async def on_business_connection(connection: BusinessConnection):
    if connection.is_enabled:
        save_connection(connection.user.id, connection.id)
        log.info("Business подключён: user=%s conn=%s", connection.user.id, connection.id)
        try:
            await bot.send_message(
                connection.user.id,
                (
                    "🔥 *SaveModBot подключён!*\n\n"
                    "🚀 Команды работают в любом чате\n"
                    "👑 Отвечаю от твоего имени\n"
                    "✨ Напиши `.help` для списка команд\n\n"
                    f"{time_status()}, {connection.user.first_name}!"
                ),
                business_connection_id=connection.id,
                parse_mode="Markdown",
            )
        except TelegramAPIError as e:
            log.warning("Не удалось отправить приветствие: %s", e)
    else:
        remove_connection(connection.user.id)
        log.info("Business отключён: user=%s", connection.user.id)


# ============================================================
# BUSINESS MESSAGES
# ============================================================

@dp.business_message()
async def on_business_message(message: Message):
    from_user = message.from_user
    if not from_user or from_user.is_bot:
        return

    conn_id = getattr(message, "business_connection_id", None)
    owner_id = await resolve_owner(conn_id)
    chat_id = message.chat.id
    text = message.text or ""
    sender = Sender(chat_id, conn_id)

    is_owner = owner_id is not None and from_user.id == owner_id

    # Избранное владельца (переписка с самим собой) — пропускаем.
    # ВАЖНО: проверяем ТОЛЬКО для владельца: в ЛС chat.id всегда равен
    # id собеседника, и без is_owner сюда же попадали ВСЕ входящие
    # сообщения собеседника — из-за чего .auto/.instant/.history
    # не работали в личных чатах.
    if is_owner and from_user.id == chat_id:
        return

    # --- Команды обрабатываем ТОЛЬКО от владельца Business-аккаунта ---
    if is_owner and text.startswith("."):
        update_stats(owner_id)
        await process_command(message, owner_id, sender)
        return

    # --- История чата: пишем ДО всех return-веток (мут, кавай, AFK),
    # чтобы любое сообщение попадало в .history ---
    if text and not text.startswith("."):
        save_history_message(
            chat_id, owner_id, from_user.id,
            from_user.first_name or from_user.username or str(from_user.id),
            text, message.message_id, sender_username=from_user.username,
        )
        await neon_call(
            neondb.save_history, chat_id, owner_id, from_user.id,
            from_user.first_name or from_user.username or str(from_user.id),
            from_user.username, text, message.message_id,
        )

    # --- Сообщения от других людей (режим "читать все сообщения") ---

    # Мут: удаляем сообщения замученных
    if is_muted(from_user.id, chat_id):
        await sender.delete(message.message_id)
        return

    if not text or text.startswith("."):
        return

    # Кавай-режим владельца: переписываем его сообщения
    if is_owner and get_user_settings(owner_id)["kawaii"]:
        uwu = format_text(text, "kawaii")
        deleted = False
        try:
            deleted = bool(await sender.delete(message.message_id))
        except TelegramAPIError:
            deleted = False
        try:
            if deleted:
                # Удалили оригинал — отправляем кавай-версию от имени
                # аккаунта, как будто так и было написано
                await sender.send(uwu, parse_mode=None)
            else:
                # Нет прав на удаление — отправляем исправленную версию
                # ответом, чтобы оригинал остался, а правка была видна
                await sender.send(
                    uwu, parse_mode=None, reply_to_message_id=message.message_id
                )
            return
        except TelegramAPIError as e:
            log.warning("kawaii rewrite failed: %s", e)

    # AFK владельца: сообщаем собеседнику
    afk_data = get_afk(owner_id) if owner_id else None
    if afk_data:
        afk_msg, set_at = afk_data
        mins = 0
        try:
            mins = int((datetime.now() - datetime.fromisoformat(set_at)).total_seconds() // 60)
        except Exception:
            pass
        await sender.send(f"🔇 *В AFK* ({mins} мин назад)\n📝 {afk_msg}")
        return

    # Антимут: дублируем сообщение
    if get_antimute(chat_id):
        await sender.send(text, parse_mode=None)
        await asyncio.sleep(0.15)
        await sender.send(text, parse_mode=None)

    # Кэш сообщений для восстановления удалённых + история чата
    if text:
        message_cache[(chat_id, message.message_id)] = {
            "chat_id": chat_id,
            "user_id": from_user.id,
            "user_name": from_user.first_name or from_user.username or str(from_user.id),
            "username": from_user.username or "",
            "text": text,
        }
        # Ограничиваем размер кэша
        if len(message_cache) > 5000:
            for k in list(message_cache.keys())[:2000]:
                message_cache.pop(k, None)

    # Автоответчик: отвечаем на сообщения других людей
    if not is_owner and text and not text.startswith("."):
        replied = False
        auto = get_autoresponder(chat_id)
        if auto and auto["is_active"]:
            pattern = (auto["pattern"] or "").lower()
            if not pattern or pattern in text.lower():
                # Пустой текст = дефолтный ответ (.auto on без текста не молчит)
                resp = auto["response"] or DEFAULT_INSTANT_REPLY
                resp = resp.replace("{name}", from_user.first_name or "")
                await sender.send(resp, parse_mode=None)
                replied = True
        # Мгновенный автоответ (.instant): глобальный режим владельца для ЛС —
        # отвечаем сразу на каждое входящее, даже если владелец молчит
        if not replied and owner_id and message.chat.type == "private":
            inst = get_instant_reply(owner_id)
            if inst and inst["is_active"]:
                resp = inst["response"] or DEFAULT_INSTANT_REPLY
                resp = resp.replace("{name}", from_user.first_name or "")
                await sender.send(resp, parse_mode=None)
                replied = True
        # fullai / troll-диалог: ИИ отвечает в стиле владельца или сам троллит
        if not replied and owner_id and message.chat.type == "private":
            tcfg = get_feature_settings(owner_id, "trol", TROL_DEFAULTS)
            fcfg = get_feature_settings(owner_id, "fullai", FULLAI_DEFAULTS)
            tchance = max(0, min(100, int(tcfg.get("chance", 100))))
            trol_hit = bool(tcfg.get("enabled")) and random.randint(1, 100) <= tchance
            if trol_hit:
                try:
                    answer, _err = await ai_trol_dialog(
                        owner_id, chat_id, int(tcfg.get("harshness", 4)),
                        bool(tcfg.get("mat", True)),
                        target_name=from_user.first_name or from_user.username or str(from_user.id),
                    )
                    if answer:
                        await sender.send(answer, parse_mode=None)
                except Exception as e:
                    log.warning("trol dialog reply failed: %s", e)
            elif fcfg.get("enabled"):
                try:
                    answer, _err = await fullai_generate(owner_id, chat_id, mode="reply")
                    if answer:
                        await sender.send(answer, parse_mode=None)
                except Exception as e:
                    log.warning("fullai reply failed: %s", e)


# ============================================================
# DELETED MESSAGES — сохраняем удалённые сообщения в бизнес-чатах
# ============================================================

@dp.deleted_business_messages()
async def on_deleted_business_messages(deleted: BusinessMessagesDeleted):
    """Сохраняем удалённые сообщения: текст берём из истории (переживает
    перезапуски), кэш — запасной вариант. Строку в истории помечаем deleted=1,
    копию пишем в Neon. Владельцу в ЛС уходит уведомление со ссылкой на
    личный чат автора сообщения."""
    chat_id = deleted.chat.id if deleted.chat else None
    ids = list(deleted.message_ids or [])
    log.info("deleted_business_messages: chat=%s ids=%s", chat_id, ids[:10])
    if chat_id is None:
        return
    try:
        conn = await bot.get_business_connection(deleted.business_connection_id)
        owner_id = conn.user.id
    except Exception:
        owner_id = None
    for msg_id in ids:
        cached = message_cache.pop((chat_id, msg_id), None) or {}
        row = get_history_row(chat_id, msg_id) or {}
        if not row and neondb.enabled():
            row = (await neon_call(neondb.get_history_row, chat_id, msg_id)) or {}
        text = row.get("text") or cached.get("text") or ""
        if not text:
            continue
        uid = int(row.get("sender_id") or cached.get("user_id") or 0)
        name = (row.get("sender_name") or cached.get("user_name") or str(uid))
        uname = (row.get("sender_username") or cached.get("username") or "").lstrip("@")
        save_deleted_message(chat_id, uid, name, text, msg_id,
                             username=uname, owner_id=owner_id)
        mark_history_deleted(chat_id, msg_id)
        await neon_call(neondb.save_deleted, chat_id, owner_id, uid, name, uname,
                        text, msg_id)
        await neon_call(neondb.mark_deleted, chat_id, msg_id)
        # Уведомление владельцу в ЛС при удалении в личном чате
        if owner_id and chat_id > 0:
            try:
                await bot.send_message(
                    owner_id,
                    f"🗑 <b>Удалено сообщение</b>\n"
                    f"👤 От: {tg_user_link(uid, uname, name)}\n"
                    f"💬 Чат: {tg_chat_link(chat_id)} · <code>{chat_id}</code>\n"
                    f"⏱ {datetime.now().strftime('%d.%m %H:%M')}\n\n"
                    f"<blockquote>{html.escape(text[:1000])}</blockquote>",
                    parse_mode="HTML",
                )
            except Exception as e:
                log.warning("notify owner failed: %s", e)


@dp.edited_business_message()
async def on_edited_business_message(message: Message):
    """Изменённые сообщения: храним старую и новую версию (SQLite + Neon),
    владельцу в ЛС приходит уведомление со ссылкой на автора."""
    from_user = message.from_user
    if not from_user or from_user.is_bot:
        return
    conn_id = getattr(message, "business_connection_id", None)
    chat_id = message.chat.id
    msg_id = message.message_id
    new_text = message.text or ""
    cached = message_cache.get((chat_id, msg_id)) or {}
    row = get_history_row(chat_id, msg_id) or {}
    if not row and neondb.enabled():
        row = (await neon_call(neondb.get_history_row, chat_id, msg_id)) or {}
    old_text = row.get("text") or cached.get("text") or ""
    if not new_text and not old_text:
        return
    if old_text and old_text == new_text:
        return

    uid = from_user.id
    name = from_user.first_name or from_user.username or str(uid)
    uname = (from_user.username or "").lstrip("@")
    owner_id = await resolve_owner(conn_id)

    save_edited_message(chat_id, uid, name, old_text, new_text, msg_id,
                        username=uname, owner_id=owner_id)
    update_history_text(chat_id, msg_id, new_text)
    message_cache[(chat_id, msg_id)] = {
        "chat_id": chat_id,
        "user_id": uid,
        "user_name": name,
        "username": uname,
        "text": new_text,
    }
    await neon_call(neondb.save_edit, chat_id, owner_id, uid, name, uname,
                    msg_id, old_text, new_text)
    await neon_call(neondb.update_history_text, chat_id, msg_id, new_text)

    if not owner_id or chat_id <= 0:
        return
    before = html.escape(old_text[:1000]) if old_text else "<i>(старый текст не сохранён)</i>"
    after = html.escape(new_text[:1000]) if new_text else "<i>(сообщение стало пустым)</i>"
    try:
        await bot.send_message(
            owner_id,
            f"✏️ <b>Изменено сообщение</b>\n"
            f"👤 От: {tg_user_link(uid, uname, name)}\n"
            f"💬 Чат: {tg_chat_link(chat_id)} · <code>{chat_id}</code>\n"
            f"⏱ {datetime.now().strftime('%d.%m %H:%M')}\n\n"
            f"<b>Было:</b>\n<blockquote>{before}</blockquote>\n"
            f"<b>Стало:</b>\n<blockquote>{after}</blockquote>",
            parse_mode="HTML",
        )
    except Exception as e:
        log.warning("notify owner (edit) failed: %s", e)


# ============================================================
# PRIVATE CHAT (обычный чат с ботом)
# ============================================================

@dp.message(Command("start"))
async def cmd_start(message: Message):
    user = message.from_user
    conn = get_connection(user.id)
    status = "✅ подключён" if conn else "❌ не подключён"
    hint = (
        "💡 Бот подхватит подключение автоматически при первом сообщении "
        "в бизнес-чате — просто напиши `.help` там."
        if not conn
        else "🚀 Команды работают в любом чате."
    )
    text = (
        "🏠 *Главное меню*\n\n"
        f"Привет, {user.first_name}!\n"
        f"Статус Business-бота: {status}\n\n"
        "SaveModBot — командный помощник для Telegram.\n"
        "Команды работают и здесь, и в любом чате через Telegram Business.\n\n"
        f"{hint}\n\n"
        "✨ Напиши `.help` для списка команд"
    )
    await message.answer(text, parse_mode="Markdown", reply_markup=main_menu_keyboard())


@dp.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(HELP_TEXT, parse_mode="Markdown")


@dp.message(F.text.startswith("."))
async def private_dot_command(message: Message):
    """Точечные команды в личке с ботом."""
    if message.chat.type != "private":
        return
    update_stats(message.from_user.id)
    # Кэш для восстановления удалённых
    if message.text:
        message_cache[message.message_id] = {
            "chat_id": message.chat.id,
            "user_id": message.from_user.id,
            "user_name": message.from_user.first_name or message.from_user.username or str(message.from_user.id),
            "text": message.text,
        }
    await process_command(message, message.from_user.id, Sender(message.chat.id))


@dp.message(F.text)
async def private_kawaii_rewrite(message: Message):
    """Личка с ботом: если включён режим кавай — переписываем обычные
    сообщения пользователя в милый стиль (как будто пишет вирт-персона).
    Команды сюда не попадают — их обрабатывает private_dot_command выше."""
    if message.chat.type != "private":
        return
    if not message.text or message.text.startswith("."):
        return
    from_user = message.from_user
    if not from_user or from_user.is_bot:
        return
    if not get_user_settings(from_user.id)["kawaii"]:
        return
    uwu = format_text(message.text, "kawaii")
    # В личке бот не может удалить сообщение пользователя —
    # отправляем исправленную версию как ответ
    try:
        await Sender(message.chat.id).send(uwu, parse_mode=None)
    except TelegramAPIError as e:
        log.warning("kawaii DM rewrite failed: %s", e)


# ============================================================
# COMMAND PROCESSOR
# ============================================================

async def process_command(message: Message, user_id: int, sender: Sender):
    raw = message.text or ""
    if not raw.startswith("."):
        return
    parts = raw[1:].split()
    if not parts:
        return
    cmd = parts[0].lower()
    args = parts[1:]

    async def need_reply_text() -> str | None:
        t = get_reply_text(message)
        if not t:
            await sender.send("❌ Ответь на сообщение с текстом")
            return None
        return t

    # ---------- HELP / MENU ----------
    if cmd in ("help", "h"):
        await sender.send(HELP_TEXT)
        return

    if cmd == "menu":
        await sender.send("🏠 *Главное меню*", reply_markup=main_menu_keyboard())
        return

    if cmd in ("instruction", "help_instruction"):
        await sender.send(INSTRUCTION_TEXT)
        return

    if cmd == "functions":
        await sender.send(FUNCTIONS_TEXT)
        return

    # ---------- PING ----------
    if cmd == "ping":
        start = datetime.now()
        msg = await sender.send("🏓 Понг!")
        delay = (datetime.now() - start).total_seconds() * 1000
        try:
            await sender.edit(msg.message_id, f"⏱ Задержка: *{delay:.0f} мс*")
        except TelegramAPIError:
            pass
        return

    # ---------- TIME ----------
    if cmd == "time":
        await sender.send(f"🕐 {datetime.now().strftime('%H:%M:%S')}")
        return

    # ---------- ID ----------
    if cmd == "id":
        target = get_target(message)
        await sender.send(f"🆔 ID: `{target.id}`")
        return

    # ---------- PROFILE / INFO ----------
    if cmd in ("profile", "info"):
        target = get_target(message)
        cmds, last = get_stats(target.id)
        await sender.send(
            header("👤 ПРОФИЛЬ", "👤")
            + f"🆔 ID: `{target.id}`\n"
            + f"👤 Имя: {target.first_name}\n"
            + f"🔹 Фамилия: {target.last_name or '—'}\n"
            + f"🌐 Username: @{target.username or '—'}\n"
            + f"📊 Команд: *{cmds}*\n"
            + f"📅 Активность: *{last[:16] if last else 'никогда'}*"
            + footer()
        )
        return

    # ---------- STATS ----------
    if cmd == "stats":
        cmds, last = get_stats(user_id)
        level = min(cmds // 10 + 1, 50)
        await sender.send(
            header("📊 МОЯ СТАТИСТИКА", "📊")
            + f"🚀 Команд: *{cmds}*\n"
            + f"📊 Уровень: *{level}*\n"
            + f"📅 Активность: *{last[:16] if last else 'никогда'}*"
            + footer()
        )
        return

    # ---------- GPT ----------
    if cmd in ("gpt", "ai", "ask"):
        # .ai без аргументов — статус AI-провайдеров
        if cmd == "ai" and not args:
            # Живая проверка: показывает, кто реально отвечает, а не кто есть в .env
            status_msg = await sender.send("🧠 *Проверяю AI-провайдеров…*")
            try:
                checked, unused = await asyncio.wait_for(ai_health(), timeout=90)
            except asyncio.TimeoutError:
                checked, unused = [], []
            lines = ["🧠 *AI-ПРОВАЙДЕРЫ*", "-" * 28]
            if checked:
                for pname, ok, detail in checked:
                    lines.append(f"{'✅' if ok else '❌'} {pname} — {detail}")
            else:
                lines.append("⏱ Проверка не уложилась во время, попробуй ещё раз")
            if unused:
                lines += ["", "⚪ Без ключа: " + ", ".join(unused)]
            lines += [
                "",
                "⚙️ Ключи и адреса API — в `.env` (список в `.env.example`)",
                "💡 `.gpt <вопрос>` — спросить ИИ",
                "🗄 Neon: " + ("✅ подключён" if NEON_READY else "⚪ нет DATABASE_URL"),
            ]
            text = "\n".join(lines)
            try:
                await sender.edit(status_msg.message_id, text)
            except TelegramAPIError:
                await sender.send(text)
            return
        if not args:
            await sender.send("⚠️ `.gpt <вопрос>`\n💡 `.ai` — статус AI-провайдеров")
            return
        query = " ".join(args)
        status_msg = await sender.send("🧠 *Думаю...*")
        answer, error = await ai_ask(query)
        if answer:
            await sender.edit(status_msg.message_id, f"🧠 *Ответ:*\n\n{answer}")
        else:
            try:
                await sender.edit(status_msg.message_id, f"❌ ИИ недоступен.\n_{error}_")
            except TelegramAPIError:
                await sender.send(f"❌ ИИ недоступен.\n_{error}_")
        return

    # ---------- AI MODEL ORDER (.aimodels) ----------
    if cmd in ("aimodels", "models", "aiorder", "модели"):
        sub = args[0].lower() if args else ""
        if not args:
            await sender.send(ai_chain_report())
            return
        known = {x["key"] for x in _ai_provider_all()}
        if sub in ("best", "default", "reset", "сброс", "лучший"):
            reset_ai_chain()
            await sender.send("⭐ Порядок сброшен на лучший по умолчанию.\n\n" + ai_chain_report())
            return
        if sub in ("set", "задать"):
            chain, err = parse_ai_chain(" ".join(args[1:]))
            if not chain:
                await sender.send(
                    f"❌ {err}\n⚠️ Пример: `.aimodels set gemini:gemini-3.5-flash, groq, pollinations`"
                )
                return
            save_ai_chain(chain)
            await sender.send("✅ Порядок сохранён.\n\n" + ai_chain_report())
            return
        if sub in ("add", "добавить") and len(args) >= 2:
            key, _, model = args[1].partition(":")
            key = key.strip().lower()
            if key not in known:
                await sender.send(f"❌ Неизвестный провайдер. Доступно: {', '.join(sorted(known))}")
                return
            chain = get_ai_chain()
            pos = len(chain)
            if len(args) >= 3 and args[2].isdigit():
                pos = max(0, min(len(chain), int(args[2]) - 1))
            chain.insert(pos, {"provider": key, "model": model.strip()})
            save_ai_chain(chain)
            await sender.send("✅ Добавлено.\n\n" + ai_chain_report())
            return
        if sub in ("del", "delete", "rm", "удалить") and len(args) >= 2 and args[1].isdigit():
            chain = get_ai_chain()
            idx = int(args[1]) - 1
            if idx < 0 or idx >= len(chain):
                await sender.send("⚠️ Нет такой позиции в списке")
                return
            if len(chain) <= 1:
                await sender.send("⚠️ Нельзя удалить последнюю модель")
                return
            chain.pop(idx)
            save_ai_chain(chain)
            await sender.send("✅ Удалено.\n\n" + ai_chain_report())
            return
        if sub in ("up", "down", "вверх", "вниз") and len(args) >= 2 and args[1].isdigit():
            chain = get_ai_chain()
            idx = int(args[1]) - 1
            j = idx - 1 if sub in ("up", "вверх") else idx + 1
            if idx < 0 or idx >= len(chain) or j < 0 or j >= len(chain):
                await sender.send("⚠️ Нельзя сдвинуть")
                return
            chain[idx], chain[j] = chain[j], chain[idx]
            save_ai_chain(chain)
            await sender.send("✅ Сдвинуто.\n\n" + ai_chain_report())
            return
        await sender.send(
            "⚠️ Используй `.aimodels` — посмотреть порядок, `.aimodels best` — сбросить, "
            "`.aimodels set …` — задать свой."
        )
        return

    # ---------- FULLAI (.fullai) ----------
    if cmd in ("fullai", "фулл", "фуллай"):
        cfg = get_feature_settings(user_id, "fullai", FULLAI_DEFAULTS)
        sub = args[0].lower() if args else ""

        def fullai_panel() -> str:
            c2 = get_feature_settings(user_id, "fullai", FULLAI_DEFAULTS)
            p2 = get_fullai_profile(user_id)
            prof = (
                f"есть (моих сообщений: {p2.get('count', 0)}, обновлён: {p2.get('at', '?')})"
                if p2.get("text") else "нет — сделай `.fullai learn`"
            )
            chat_line = str(c2["chat_id"]) if int(c2.get("chat_id") or 0) else "последний активный ЛС"
            return (
                "🧬 *FULLAI — ИИ пишет как ты*\n"
                + "-" * 28 + "\n"
                f"Режим: {'включён ✅' if c2.get('enabled') else 'выключен ❌'}\n"
                f"Копировать стиль: {'да' if c2.get('style') else 'нет'}\n"
                f"Задавать вопросы о собеседнике: {'да' if c2.get('ask') else 'нет'} (в {c2.get('ask_chance', 40)}% ответов)\n"
                f"Замены/запреты слов: {len(c2.get('replacements') or [])} правил\n"
                f"Свои варианты вопросов: {len(c2.get('questions') or [])}\n"
                f"Эмодзи: {'да' if c2.get('emoji') else 'нет'}\n"
                f"Шанс написать первым: {c2.get('chance', 0)}% раз в {c2.get('interval', 90)} мин\n"
                f"Чат для «написать первым»: {chat_line}\n"
                f"Профиль стиля: {prof}\n\n"
                "⚙️ *Настройки:*\n"
                "`.fullai on` / `.fullai off` — авто-ответы в твоём стиле в ЛС\n"
                "`.fullai style on|off` — копировать твой стиль\n"
                "`.fullai ask on|off` — можно спрашивать про собеседника\n"
                "`.fullai askchance 40` — как часто задавать вопросы (% ответов)\n"
                "`.fullai replace add чё=чо` — замены и запрещённые слова (`replace` — список)\n"
                "`.fullai question add <вопрос>` — варианты вопросов (`question` — список)\n"
                "`.fullai emoji on|off` — эмодзи\n"
                "`.fullai chance 30` — шанс написать первым (%)\n"
                "`.fullai interval 90` — как часто можно писать первым (мин)\n"
                "`.fullai chat <id|сброс>` — в какой чат писать первым\n"
                "`.fullai learn` — заново изучить твои сообщения\n"
                "`.fullai say [подсказка]` — написать первым прямо сейчас\n"
                "`.fullai reply [подсказка]` — ответить в стиле (в бизнес-чате — на последнее сообщение)"
            )

        if not args:
            await sender.send(fullai_panel())
            return
        bval = _bool_arg(sub)
        if bval is not None:
            save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, enabled=bval)
            await sender.send(
                ("✅ FullAI включён. Отвечаю собеседникам в твоём стиле и могу писать первым."
                 if bval else "❌ FullAI выключен.")
                + "\n\n" + fullai_panel()
            )
            return
        if sub in ("style", "стиль", "copy") and len(args) >= 2:
            v = _bool_arg(args[1])
            if v is None:
                await sender.send("⚠️ `.fullai style on|off`")
                return
            save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, style=v)
            await sender.send(("✅" if v else "❌") + f" Копировать стиль: {'да' if v else 'нет'}\n\n" + fullai_panel())
            return
        if sub in ("ask", "вопросы", "спрашивать") and len(args) >= 2:
            v = _bool_arg(args[1])
            if v is None:
                await sender.send("⚠️ `.fullai ask on|off`")
                return
            save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, ask=v)
            await sender.send(("✅" if v else "❌") + f" Вопросы о собеседнике: {'да' if v else 'нет'}\n\n" + fullai_panel())
            return
        if sub in ("askchance", "askfreq", "частотавопросов", "вопросычастота") and len(args) >= 2 and args[1].isdigit():
            v = max(0, min(100, int(args[1])))
            save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, ask_chance=v)
            await sender.send(f"✅ Как часто задавать вопросы: {v}% ответов\n\n" + fullai_panel())
            return
        if sub in ("replace", "repl", "replacements", "replacement", "замена", "замены", "запрет"):
            rest = args[1:]
            act = rest[0].lower() if rest else ""
            rules = [list(x) for x in (cfg.get("replacements") or []) if isinstance(x, (list, tuple)) and x]
            if not act or act in ("list", "список", "показать", "show"):
                lines = ["🔁 *Запрещённые слова и замены:*"]
                if rules:
                    for i, r in enumerate(rules, 1):
                        src_r = r[0]
                        dst_r = str(r[1]) if len(r) > 1 else ""
                        if dst_r.lower() in ("", "-", "удалить", "del", "delete", "нет"):
                            lines.append(f"{i}. `{src_r}` → 🚫 удалять")
                        else:
                            lines.append(f"{i}. `{src_r}` → `{dst_r}`")
                else:
                    lines.append("(пусто)")
                lines += [
                    "",
                    "`.fullai replace add чё=чо` — заменить слово (или `.fullai replace add чё` — запретить и удалять)",
                    "`.fullai replace del чё` — убрать правило",
                    "`.fullai replace clear` — очистить все правила",
                ]
                await sender.send("\n".join(lines))
                return
            if act in ("add", "добавить", "доб"):
                raw_rule = " ".join(rest[1:]).strip()
                if not raw_rule:
                    await sender.send("⚠️ `.fullai replace add чё=чо` (или `.fullai replace add слово` — удалять)")
                    return
                if "=" in raw_rule:
                    src_r, dst_r = raw_rule.split("=", 1)
                elif "->" in raw_rule:
                    src_r, dst_r = raw_rule.split("->", 1)
                else:
                    src_r, dst_r = raw_rule, ""
                src_r, dst_r = src_r.strip(), dst_r.strip()
                if not src_r:
                    await sender.send("⚠️ Не понял слово для замены")
                    return
                rules = [r for r in rules if str(r[0]).lower() != src_r.lower()]
                rules.append([src_r, dst_r])
                save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, replacements=rules)
                shown = "🚫 удалять" if dst_r.lower() in ("", "-", "удалить", "del", "delete", "нет") else f"«{dst_r}»"
                await sender.send(f"✅ Правило: «{src_r}» → {shown}")
                return
            if act in ("del", "remove", "удалить", "уд"):
                src_r = " ".join(rest[1:]).strip().lower()
                if not src_r:
                    await sender.send("⚠️ `.fullai replace del чё`")
                    return
                rules = [r for r in rules if str(r[0]).lower() != src_r]
                save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, replacements=rules)
                await sender.send(f"✅ Правило для «{src_r}» убрано")
                return
            if act in ("clear", "reset", "очистить", "сброс"):
                save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, replacements=[])
                await sender.send("✅ Все замены и запреты очищены")
                return
            await sender.send("⚠️ `.fullai replace add чё=чо` | `.fullai replace del чё` | `.fullai replace clear`")
            return
        if sub in ("question", "questions", "вопрос", "вопросы", "q"):
            rest = args[1:]
            act = rest[0].lower() if rest else ""
            qpool = list(cfg.get("questions") or [])
            if act in ("add", "добавить", "доб"):
                qtext = " ".join(rest[1:]).strip()
                if not qtext:
                    await sender.send("⚠️ `.fullai question add Как дела?`")
                    return
                qpool = qpool + [qtext[:200]]
                save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, questions=qpool[-50:])
                await sender.send(f"✅ Вопрос добавлен: «{qtext}»")
                return
            if act in ("del", "remove", "удалить", "уд") and len(rest) >= 2 and rest[1].isdigit():
                idx = int(rest[1]) - 1
                if 0 <= idx < len(qpool):
                    removed = qpool.pop(idx)
                    save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, questions=qpool)
                    await sender.send(f"✅ Убран вопрос: «{removed}»")
                else:
                    await sender.send("⚠️ Нет вопроса с таким номером")
                return
            if act in ("clear", "reset", "очистить", "сброс"):
                save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, questions=[])
                await sender.send("✅ Свои вопросы очищены")
                return
            lines = ["❓ *Варианты вопросов FULLAI*", "-" * 28, "Твои вопросы:"]
            if qpool:
                lines += [f"{i}. {q}" for i, q in enumerate(qpool, 1)]
            else:
                lines.append("(своих нет — ИИ придумывает по теме разговора)")
            lines += ["", "Запасные варианты (подсказки для ИИ):"]
            lines += [f"• {q}" for q in FULLAI_QUESTION_POOL]
            recent = cfg.get("recent_questions") or []
            if recent:
                lines += ["", "Недавно уже спрашивал (не повторяет):"]
                lines += [f"• {q}" for q in recent[-10:]]
            lines += [
                "",
                "`.fullai question add <вопрос>` — добавить свой вариант",
                "`.fullai question del <номер>` — убрать свой",
                "`.fullai question clear` — очистить свои",
                "`.fullai askchance 40` — как часто задавать вопросы (% ответов)",
            ]
            await sender.send("\n".join(lines), parse_mode=None)
            return
        if sub in ("emoji", "эмодзи") and len(args) >= 2:
            v = _bool_arg(args[1])
            if v is None:
                await sender.send("⚠️ `.fullai emoji on|off`")
                return
            save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, emoji=v)
            await sender.send(("✅" if v else "❌") + f" Эмодзи: {'да' if v else 'нет'}\n\n" + fullai_panel())
            return
        if sub in ("chance", "шанс") and len(args) >= 2 and args[1].isdigit():
            v = max(0, min(100, int(args[1])))
            save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, chance=v)
            await sender.send(f"✅ Шанс написать первым: {v}%\n\n" + fullai_panel())
            return
        if sub in ("interval", "частота") and len(args) >= 2 and args[1].isdigit():
            v = max(5, min(1440, int(args[1])))
            save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, interval=v)
            await sender.send(f"✅ Интервал: раз в {v} мин\n\n" + fullai_panel())
            return
        if sub in ("chat", "чат") and len(args) >= 2:
            v = args[1].lstrip("-")
            if args[1].lower() in ("сброс", "reset", "off", "авто"):
                save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, chat_id=0)
                await sender.send("✅ Чат сброшен на последний активный ЛС\n\n" + fullai_panel())
                return
            if not v.isdigit():
                await sender.send("⚠️ `.fullai chat <id|сброс>`")
                return
            save_feature_settings(user_id, "fullai", FULLAI_DEFAULTS, chat_id=int(args[1]))
            await sender.send(f"✅ Чат для «написать первым»: {args[1]}\n\n" + fullai_panel())
            return
        if sub in ("learn", "profile", "анализ", "изучить"):
            st = await sender.send("🧬 *Изучаю твои сообщения…*")
            prof, err = await build_fullai_profile(user_id, int(cfg.get("history") or 300))
            if prof:
                await sender.edit(st.message_id,
                                   "✅ Профиль стиля обновлён.\n\n" + prof[:2500])
            else:
                await sender.edit(st.message_id, f"❌ Не получилось: {err}")
            return
        if sub in ("say", "first", "напиши") or sub in ("reply", "ответить", "ответ"):
            mode = "first" if sub in ("say", "first", "напиши") else "reply"
            hint = " ".join(args[1:]).strip()
            conn_id = getattr(message, "business_connection_id", None)
            if conn_id:
                target_chat, target_conn = message.chat.id, conn_id
            else:
                target_chat = int(cfg.get("chat_id") or 0) or get_last_owner_chat(user_id)
                target_conn = get_connection(user_id)
            if not target_chat:
                await sender.send("⚠️ Нет чата. Ответь в бизнес-чате или задай `.fullai chat <id>`")
                return
            st = await sender.send("🧬 *Пишу в твоём стиле…*")
            answer, err = await fullai_generate(user_id, target_chat, mode=mode, hint=hint)
            if not answer:
                await sender.edit(st.message_id, f"❌ ИИ не ответил: {err}")
                return
            target_sender = sender if (conn_id and target_chat == message.chat.id) else Sender(target_chat, target_conn)
            try:
                await target_sender.send(answer, parse_mode=None)
            except Exception as e:
                await sender.edit(st.message_id, f"❌ Не удалось отправить: {str(e)[:150]}")
                return
            if conn_id and target_chat == message.chat.id:
                # В бизнес-чате сообщение уже ушло; служебное сообщение убираем
                try:
                    await sender.delete(st.message_id)
                except Exception:
                    pass
            else:
                try:
                    await sender.edit(st.message_id, f"✅ Отправлено в чат {target_chat}")
                except Exception:
                    pass
            return
        await sender.send("⚠️ Неизвестная подкоманда. Напиши `.fullai` — покажу настройки.")
        return

    # ---------- ПРЕЗЕНТАЦИИ (.презентация) ----------
    if cmd in ("презентация", "presentation", "през", "slides"):
        cfg = get_feature_settings(user_id, "presentation", PRES_DEFAULTS)
        sub = args[0].lower() if args else ""

        def pres_panel() -> str:
            c2 = get_feature_settings(user_id, "presentation", PRES_DEFAULTS)
            return (
                "📊 *PRESENTATION — презентации от ИИ*\n" + "-" * 28 + "\n"
                f"Слайдов: {c2.get('slides', 8)} (включая титульный)\n"
                f"С картинками: {'да 🖼' if c2.get('images') else 'нет'}\n"
                f"Формат файла: {c2.get('format', 'pptx')}\n"
                f"Стиль: {c2.get('style', 'деловой')}\n"
                f"Тема оформления: {'тёмная' if c2.get('theme') == 'dark' else 'светлая'}\n"
                f"Тезисов на слайд: {c2.get('bullets', 6)} (минимум 6, длинные)\n"
                f"Заметки докладчика: {'да' if c2.get('notes') else 'нет'}\n\n"
                "🚀 `.презентация <тема>` — сделать презентацию\n"
                "⚙️ *Настройка:* `.презентация настройка ...`\n"
                "`.презентация настройка slides 10` — число слайдов (3–30)\n"
                "`.презентация настройка images on|off` — с картинками или без\n"
                "`.презентация настройка format pptx|pdf|txt` — каким файлом отправлять\n"
                "`.презентация настройка style деловой|креативный|минимализм|яркий|научный|продающий`\n"
                "`.презентация настройка theme light|dark` — светлая или тёмная\n"
                "`.презентация настройка bullets 6` — тезисов на слайд (6–8)\n"
                "`.презентация настройка notes on|off` — заметки докладчика (в pptx/txt)"
            )

        if sub in ("настройка", "настройки", "settings", "setting", "config"):
            key = args[1].lower() if len(args) >= 2 else ""
            val = args[2].strip() if len(args) >= 3 else ""
            if not key:
                await sender.send(pres_panel())
                return
            if key in ("slides", "слайды", "слайдов", "count") and val.isdigit():
                v = max(3, min(30, int(val)))
                save_feature_settings(user_id, "presentation", PRES_DEFAULTS, slides=v)
                await sender.send(f"✅ Слайдов: {v}\n\n" + pres_panel())
                return
            if key in ("images", "картинки", "img"):
                v = _bool_arg(val)
                if v is None:
                    await sender.send("⚠️ `.презентация настройка images on|off`")
                    return
                save_feature_settings(user_id, "presentation", PRES_DEFAULTS, images=v)
                await sender.send(f"✅ Картинки: {'да' if v else 'нет'}\n\n" + pres_panel())
                return
            if key in ("format", "формат", "file", "файл"):
                f = val.lower().lstrip(".")
                if f == "powerpoint":
                    f = "pptx"
                if f not in PRES_FORMATS:
                    await sender.send("⚠️ Формат: pptx, pdf или txt")
                    return
                save_feature_settings(user_id, "presentation", PRES_DEFAULTS, format=f)
                await sender.send(f"✅ Формат: {f}\n\n" + pres_panel())
                return
            if key in ("style", "стиль"):
                if val.lower() not in PRES_STYLES:
                    await sender.send("⚠️ Стили: " + ", ".join(PRES_STYLES))
                    return
                save_feature_settings(user_id, "presentation", PRES_DEFAULTS, style=val.lower())
                await sender.send(f"✅ Стиль: {val.lower()}\n\n" + pres_panel())
                return
            if key in ("theme", "тема", "оформление"):
                t = val.lower()
                if t in ("светлая", "light", "white", "светло"):
                    t = "light"
                elif t in ("тёмная", "темная", "dark", "чёрная", "черная"):
                    t = "dark"
                if t not in ("light", "dark"):
                    await sender.send("⚠️ `.презентация настройка theme light|dark`")
                    return
                save_feature_settings(user_id, "presentation", PRES_DEFAULTS, theme=t)
                await sender.send(f"✅ Тема: {'тёмная' if t == 'dark' else 'светлая'}\n\n" + pres_panel())
                return
            if key in ("bullets", "тезисы", "пункты") and val.isdigit():
                v = max(PRES_MIN_BULLETS, min(8, int(val)))
                save_feature_settings(user_id, "presentation", PRES_DEFAULTS, bullets=v)
                await sender.send(f"✅ Тезисов на слайд: {v}\n\n" + pres_panel())
                return
            if key in ("notes", "заметки"):
                v = _bool_arg(val)
                if v is None:
                    await sender.send("⚠️ `.презентация настройка notes on|off`")
                    return
                save_feature_settings(user_id, "presentation", PRES_DEFAULTS, notes=v)
                await sender.send(f"✅ Заметки: {'да' if v else 'нет'}\n\n" + pres_panel())
                return
            await sender.send("⚠️ Неизвестная настройка. Напиши `.презентация настройка`")
            return

        topic = " ".join(args).strip()
        if not topic:
            await sender.send(pres_panel())
            return
        st = await sender.send(f"📊 *Делаю презентацию:* {topic[:80]}…\nЭто может занять до пары минут.")
        data, filename, plan, err, fmt_out = await make_presentation(topic, cfg)
        if not data:
            try:
                await sender.edit(st.message_id, f"❌ Не получилось: {err}")
            except Exception:
                await sender.send(f"❌ Не получилось: {err}")
            return
        total_slides = len(plan.get("slides") or []) + 1
        try:
            await sender.document(
                data, filename,
                caption=f"📊 {plan.get('title') or topic[:80]} — слайдов: {total_slides}, формат: {fmt_out}"
            )
        except Exception as e:
            try:
                await sender.edit(st.message_id, f"❌ Не удалось отправить файл: {str(e)[:150]}")
            except Exception:
                pass
            return
        try:
            await sender.edit(st.message_id, f"✅ Готово: {filename} ({len(data) // 1024} КБ)")
        except Exception:
            pass
        return

    # ---------- DOX ----------
    if cmd == "dox":
        raw = " ".join(args).strip()
        phone_mode = bool(_DOX_PHONE_RE.fullmatch(raw)) and len(re.sub(r"\D", "", raw)) >= 10
        if phone_mode:
            st = await sender.send("📱 Разбираю номер…")
            lines = [header("📋 ПРОВЕРКА НОМЕРА", "📱")] + _dox_phone_report(raw)
            # поиск номера в открытых источниках
            try:
                status, body = await _dox_fetch(
                    f"https://html.duckduckgo.com/html/?q=%22{digits}%22", timeout=10
                )
                if status == 200:
                    import re as _re
                    urls = _re.findall(r'href="(https?://[^"]+)"', body)
                    # фильтруем duckduckgo redirect
                    cleaned = []
                    for u in urls:
                        if "duckduckgo.com" in u:
                            continue
                        cleaned.append(u)
                    if cleaned:
                        lines.append("")
                        lines.append("🔎 Открытые упоминания:")
                        for u in cleaned[:8]:
                            lines.append(f"• {u}")
            except Exception:
                pass
            await sender.edit(st.message_id, "\n".join(lines), parse_mode=None)
            return

        target = get_target(message) if not raw else None
        username = raw.lstrip("@") if raw else (getattr(target, "username", None) or "")
        if raw and not re.fullmatch(r"[A-Za-z0-9_.]{3,64}", username):
            await sender.send(
                "⚠️ Использование: `.dox` ответом · `.dox @ник` · `.dox +79991234567`"
            )
            return
        if not username and target is None:
            await sender.send("⚠️ Не нашёл цель: ответь на сообщение или укажи `.dox @ник`.")
            return

        st = await sender.send("🕵️ Собираю и проверяю открытые данные…")

        if target is not None:
            name = " ".join(
                str(x) for x in [getattr(target, "first_name", ""),
                                 getattr(target, "last_name", "")] if x
            )
        else:
            name = " ".join(await _dox_tg_names(username))

        lines = [header("📋 DOX-ОТЧЁТ (только открытые данные)", "🕵️")]
        if target is not None:
            lines += [
                f"👤 Имя: {getattr(target, 'first_name', '—')}",
                f"└ Фамилия: {getattr(target, 'last_name', '') or '—'}",
                f"└ Username: {('@' + username) if username else '—'}",
                f"└ ID: {getattr(target, 'id', '—')}",
            ]
        else:
            lines += [f"🔎 Ник: {username}", f"└ Имя на t.me: {name or '—'}"]
        lines.append("")

        if username:
            handles = {username}
            if target is not None and getattr(target, "username", None):
                handles.add(target.username)
            confirmed, checked, candidates, cli_note = await _dox_collect(
                username, _dox_names(name), handles
            )
            if confirmed:
                lines.append("🔗 ПОДТВЕРЖДЁННЫЕ ПРОФИЛИ (100%):")
                for site, url, proofs in confirmed:
                    lines.append(f"✅ {site} — {url}")
                    if proofs:
                        lines.append("   └ " + " · ".join(proofs))
            else:
                lines.append("🔗 Подтверждённых профилей не найдено.")
                lines.append(
                    "   Профиль считается подтверждённым, только если на странице "
                    "совпадает имя и есть перекрёстная ссылка на другой аккаунт/Telegram цели."
                )
            lines.append("")
            lines.append(
                f"🧪 Проверено сайтов: {checked} · кандидатов: {candidates} · "
                f"скрыто неподтверждённых: {max(0, candidates - len(confirmed))}"
            )
            lines.append(cli_note)
            # --- Sherlock / Maigret: поиск username по сайтам ---
            try:
                import asyncio as _aio
                sherlock_proc = await _aio.create_subprocess_exec(
                    "sherlock", username, "--print-found", "--timeout", "60",
                    stdout=_aio.subprocess.PIPE, stderr=_aio.subprocess.DEVNULL,
                )
                out, _ = await _aio.wait_for(sherlock_proc.communicate(), timeout=300)
                sherlock_text = out.decode("utf-8", errors="replace")
                sherlock_links = [l.strip() for l in sherlock_text.splitlines() if "http" in l]
                if sherlock_links:
                    lines.append("")
                    lines.append("🕵️ *Sherlock* (найденные профили):")
                    for l in sherlock_links[:30]:
                        lines.append(f"• {l}")
            except Exception as e:
                lines.append(f"⚠️ Sherlock недоступен: {e}")
            try:
                maigret_proc = await _aio.create_subprocess_exec(
                    "maigret", username, "--no-color", "--timeout", "60",
                    stdout=_aio.subprocess.PIPE, stderr=_aio.subprocess.DEVNULL,
                )
                out, _ = await _aio.wait_for(maigret_proc.communicate(), timeout=300)
                maigret_text = out.decode("utf-8", errors="replace")
                maigret_links = [l.strip() for l in maigret_text.splitlines() if "http" in l]
                if maigret_links:
                    lines.append("")
                    lines.append("🕵️ *Maigret* (найденные профили):")
                    for l in maigret_links[:30]:
                        lines.append(f"• {l}")
            except Exception as e:
                lines.append(f"⚠️ Maigret недоступен: {e}")
            lines.append("")
        else:
            lines.append("🔎 У цели нет username — поиск по нику невозможен.")

        lines.append("")
        lines.append("🔒 Без баз утечек и номерных баз: только публичные страницы и API.")
        lines.append(f"⏱ {datetime.now().strftime('%H:%M:%S')}")

        text = "\n".join(lines)
        for i in range(0, len(text), 3900):
            chunk = text[i:i + 3900]
            if i == 0:
                await sender.edit(st.message_id, chunk, parse_mode=None)
            else:
                await sender.send(chunk, parse_mode=None)
                await asyncio.sleep(0.2)
        return

    # ---------- CALC ----------
    if cmd in ("calc", "calculator"):
        if not args:
            await sender.send("⚠️ `.calc <выражение>`")
            return
        expr = " ".join(args)
        try:
            result = safe_eval(expr)
            await sender.send(header("🧮 КАЛЬКУЛЯТОР", "🧮") + f"📝 `{expr}` = *{result}*" + footer())
        except Exception:
            await sender.send("❌ Ошибка в выражении. Допустимы: + - * / // % **")
        return

    # ---------- NOTE ----------
    if cmd == "note":
        if not args:
            notes = get_notes(user_id)
            if not notes:
                await sender.send("ℹ️ Нет заметок. `.note <текст>`")
                return
            text = header("📝 ЗАМЕТКИ", "📝")
            for n in notes:
                text += f"*{n['note_id']}.* {n['note_text'][:50]} ({n['created_at'][:16]})\n"
            text += "\n🗑 `.note del <id>`"
            text += footer()
            await sender.send(text)
            return
        if args[0] == "del" and len(args) > 1:
            try:
                delete_note(user_id, int(args[1]))
                await sender.send("✅ Удалено")
            except Exception:
                await sender.send("❌ Ошибка удаления")
            return
        nid = save_note(user_id, " ".join(args))
        await sender.send(f"✅ Заметка #{nid} сохранена")
        return

    # ---------- REMIND ----------
    if cmd == "remind":
        if not args:
            rems = get_reminders(user_id)
            if not rems:
                await sender.send("ℹ️ Нет напоминаний. `.remind <текст> <минуты>`")
                return
            text = header("⏰ НАПОМИНАНИЯ", "⏰")
            for r in rems:
                text += f"*{r['reminder_id']}.* {r['reminder_text'][:30]} ({r['remind_at'][:16]})\n"
            text += "\n🗑 `.remind del <id>`"
            text += footer()
            await sender.send(text)
            return
        if args[0] == "del" and len(args) > 1:
            try:
                delete_reminder(user_id, int(args[1]))
                await sender.send("✅ Удалено")
            except Exception:
                await sender.send("❌ Ошибка удаления")
            return
        if len(args) < 2:
            await sender.send("⚠️ `.remind <текст> <минуты>`")
            return
        try:
            minutes = int(args[-1])
            if minutes < 1 or minutes > 60 * 24 * 7:
                raise ValueError
            remind_text = " ".join(args[:-1])
            remind_at = datetime.now() + timedelta(minutes=minutes)
            rid = save_reminder(user_id, sender.chat_id, remind_text, remind_at)
            await sender.send(f"✅ Напоминание #{rid} через {minutes} мин")
        except ValueError:
            await sender.send("❌ Укажи время в минутах (от 1 до 10080)")
        return

    # ---------- SCHEDULE (расписание) ----------
    if cmd == "schedule" or cmd == "rasp" or cmd == "расписание":
        st = get_schedule_settings(user_id)
        # сохраняем chat_id для рассылки
        save_schedule_settings(user_id, chat_id=sender.chat_id)
        if not args:
            msg = "📅 *Расписание*\n\n"
            msg += f"Утро: {st['morning_time']} | Вечер: {st['evening_time']}\n"
            msg += f"Рассылка: {'вкл' if st['enabled'] else 'выкл'} | Каникулы: {'да' if st['vacation'] else 'нет'}\n"
            if st['changes']:
                msg += f"Изменения ({st['changes_date']}): {st['changes']}\n"
            msg += "\nКоманды:\n"
            msg += ".schedule add <день> <время> <предмет> [заметка]\n"
            msg += ".schedule del <id>\n"
            msg += ".schedule list\n"
            msg += ".schedule today / tomorrow\n"
            msg += ".schedule vacation on|off\n"
            msg += ".schedule changes <текст> | clear\n"
            msg += ".schedule time morning|evening HH:MM\n"
            msg += ".schedule on|off\n"
            await sender.send(msg)
            return
        sub = args[0].lower()
        if sub in ("on", "off", "вкл", "выкл"):
            save_schedule_settings(user_id, enabled=1 if sub in ("on", "вкл") else 0)
            await sender.send("✅ Рассылка " + ("включена" if sub in ("on", "вкл") else "выключена"))
            return
        if sub == "vacation":
            val = args[1].lower() if len(args) > 1 else ""
            on = val in ("on", "вкл", "1", "да", "yes")
            save_schedule_settings(user_id, vacation=1 if on else 0)
            await sender.send("🏖 Каникулы " + ("включены" if on else "выключены"))
            return
        if sub == "changes":
            if len(args) > 1 and args[1].lower() == "clear":
                save_schedule_settings(user_id, changes="", changes_date="")
                await sender.send("✅ Изменения очищены")
                return
            txt = " ".join(args[1:])
            if not txt:
                await sender.send("⚠️ .schedule changes <текст>")
                return
            save_schedule_settings(user_id, changes=txt, changes_date=datetime.now().date().isoformat())
            await sender.send("✅ Изменения сохранены")
            return
        if sub == "time":
            if len(args) < 3:
                await sender.send("⚠️ .schedule time morning|evening HH:MM")
                return
            which = args[1].lower()
            t = args[2]
            if not re.match(r"^\d{1,2}:\d{2}$", t):
                await sender.send("❌ Формат времени HH:MM")
                return
            if which in ("morning", "утро"):
                save_schedule_settings(user_id, morning_time=t)
            elif which in ("evening", "вечер"):
                save_schedule_settings(user_id, evening_time=t)
            else:
                await sender.send("⚠️ morning или evening")
                return
            await sender.send("✅ Время обновлено")
            return
        if sub == "add":
            # .schedule add <день> <время> <предмет> [заметка...]
            if len(args) < 4:
                await sender.send("⚠️ .schedule add <день> <время> <предмет>")
                return
            day = parse_day(args[1])
            if day is None:
                await sender.send("❌ Неизвестный день. Примеры: пн, вт, 0-6, сегодня, завтра")
                return
            t = args[2]
            if not re.match(r"^\d{1,2}:\d{2}$", t):
                await sender.send("❌ Формат времени HH:MM")
                return
            subject = args[3]
            note = " ".join(args[4:]) if len(args) > 4 else ""
            rid = add_schedule_item(user_id, day, t, subject, note)
            await sender.send(f"✅ Добавлено #{rid}: {DAYS_RU[day]} {t} — {subject}")
            return
        if sub == "del" or sub == "delete":
            if len(args) < 2:
                await sender.send("⚠️ .schedule del <id>")
                return
            try:
                delete_schedule_item(user_id, int(args[1]))
                await sender.send("✅ Удалено")
            except Exception:
                await sender.send("❌ Ошибка удаления")
            return
        if sub == "list":
            items = get_schedule_items(user_id)
            if not items:
                await sender.send("ℹ️ Расписание пусто")
                return
            msg = "📋 *Всё расписание*\n"
            cur = None
            for r in items:
                if cur != r['day_of_week']:
                    cur = r['day_of_week']
                    msg += f"\n*{['Пн','Вт','Ср','Чт','Пт','Сб','Вс'][cur]}*\n"
                line = f"  #{r['item_id']} {r['time']} — {r['subject']}"
                if r['note']:
                    line += f" ({r['note']})"
                msg += line + "\n"
            await sender.send(msg)
            return
        if sub in ("today", "сегодня"):
            await sender.send(format_schedule_for_day(user_id, datetime.now().weekday(), "📅 Сегодня"))
            return
        if sub in ("tomorrow", "завтра"):
            await sender.send(format_schedule_for_day(user_id, (datetime.now()+timedelta(days=1)).weekday(), "📅 Завтра"))
            return
        if sub == "clear":
            if len(args) < 2:
                await sender.send("⚠️ .schedule clear <день>")
                return
            day = parse_day(args[1])
            if day is None:
                await sender.send("❌ Неизвестный день")
                return
            delete_schedule_day(user_id, day)
            await sender.send(f"✅ {['Пн','Вт','Ср','Чт','Пт','Сб','Вс'][day]} очищен")
            return
        if sub == "copy":
            if len(args) < 3:
                await sender.send("⚠️ .schedule copy <от> <до>")
                return
            src = parse_day(args[1]); dst = parse_day(args[2])
            if src is None or dst is None:
                await sender.send("❌ Неизвестный день")
                return
            copy_schedule_day(user_id, src, dst)
            await sender.send(f"✅ Скопировано {['Пн','Вт','Ср','Чт','Пт','Сб','Вс'][src]} → {['Пн','Вт','Ср','Чт','Пт','Сб','Вс'][dst]}")
            return
        if sub in ("show", "day"):
            if len(args) < 2:
                await sender.send("⚠️ .schedule show <день>")
                return
            day = parse_day(args[1])
            if day is None:
                await sender.send("❌ Неизвестный день")
                return
            await sender.send(format_schedule_for_day(user_id, day))
            return
        await sender.send("❓ Неизвестная подкоманда. `.schedule` — справка")

    # ---------- WEATHER ----------
    if cmd == "weather":
        if not args:
            await sender.send("⚠️ `.weather <город>`")
            return
        city = " ".join(args)
        status_msg = await sender.send(f"🌤 *Погода в {city}*...")
        data = await fetch_weather(city)

        if not data:
            await sender.edit(status_msg.message_id, "❌ Не удалось получить погоду. Попробуй позже.")
            return

        await sender.edit(
            status_msg.message_id,
            header(f"🌤 ПОГОДА В {city.upper()}", "🌤")
            + f"🌡 Температура: *{data['temp']}°C* (ощущ. {data['feels']}°C)\n"
            + f"📋 Состояние: *{data['desc']}*\n"
            + f"💨 Ветер: *{data['wind']} км/ч*\n"
            + f"💧 Влажность: *{data['humidity']}%*"
            + footer(),
        )
        return

    # ---------- TRANSLATE ----------
    if cmd == "translate":
        text = await need_reply_text()
        if not text:
            return
        status_msg = await sender.send("🌍 *Перевожу...*")
        translated = ""
        for attempt in range(3):
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        "https://api.mymemory.translated.net/get",
                        params={"q": text[:500], "langpair": "auto|ru"},
                        timeout=aiohttp.ClientTimeout(total=45),
                    ) as resp:
                        if resp.status == 200:
                            d = await resp.json()
                            translated = d.get("responseData", {}).get("translatedText", "")
                            break
            except Exception:
                pass
            await asyncio.sleep(1.5)

        if translated:
            await sender.edit(
                status_msg.message_id,
                header("🌍 ПЕРЕВОД", "🌍")
                + f"📝 *Оригинал:*\n{text[:200]}\n\n"
                + f"🇷🇺 *Перевод:*\n{translated}"
                + footer(),
            )
        else:
            await sender.edit(status_msg.message_id, "❌ Не удалось перевести. Попробуй позже.")
        return

    # ---------- WIKI ----------
    if cmd == "wiki":
        if not args:
            await sender.send("⚠️ `.wiki <запрос>`")
            return
        query = " ".join(args)
        status_msg = await sender.send(f"📚 *Ищу: {query}*")
        page_data = None
        for attempt in range(3):
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        "https://ru.wikipedia.org/w/api.php",
                        params={
                            "action": "query",
                            "format": "json",
                            "prop": "extracts|info",
                            "exintro": "1",
                            "explaintext": "1",
                            "redirects": "1",
                            "inprop": "url",
                            "titles": query,
                        },
                        headers={"User-Agent": "SaveModBot/1.0 (https://t.me/SavemodKopiy_bot)"},
                        timeout=aiohttp.ClientTimeout(total=40),
                    ) as resp:
                        if resp.status == 200:
                            d = await resp.json()
                            pages = d.get("query", {}).get("pages", {})
                            page_data = next(iter(pages.values())) if pages else {}
                            break
            except Exception:
                pass
            await asyncio.sleep(1.5)

        if not page_data:
            await sender.edit(status_msg.message_id, "❌ Ошибка поиска. Попробуй позже.")
            return

        extract = (page_data.get("extract") or "").strip()
        if not extract:
            await sender.edit(
                status_msg.message_id, f"❌ Ничего не найдено по запросу «{query}»"
            )
            return

        title = page_data.get("title", query)
        url = page_data.get("fullurl", "")
        await sender.edit(
            status_msg.message_id,
            header("📚 ВИКИПЕДИЯ", "📚")
            + f"🔍 *{title}*\n\n{extract[:800]}\n\n🔗 {url}"
            + footer(),
        )
        return

    # ---------- IP ----------
    if cmd == "ip":
        if not args:
            await sender.send("⚠️ `.ip <IP-адрес>`")
            return
        ip = args[0]
        ip_data = None
        for attempt in range(3):
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        f"http://ip-api.com/json/{ip}", timeout=aiohttp.ClientTimeout(total=40)
                    ) as resp:
                        if resp.status == 200:
                            d = await resp.json()
                            if d.get("status") == "success":
                                ip_data = d
                            break
            except Exception:
                pass
            await asyncio.sleep(1.5)

        if ip_data:
            await sender.send(
                header("🌐 ИНФО ПО IP", "🌐")
                + f"📡 IP: `{ip}`\n"
                + f"🌍 Страна: {ip_data.get('country', '—')}\n"
                + f"🏙 Регион: {ip_data.get('regionName', '—')}\n"
                + f"🏙 Город: {ip_data.get('city', '—')}\n"
                + f"🏢 ISP: {ip_data.get('isp', '—')}\n"
                + f"🏢 Орг: {ip_data.get('org', '—')}"
                + footer()
            )
        else:
            await sender.send("❌ Неверный IP или ошибка запроса")
        return

    # ---------- CHECK ----------
    if cmd == "check":
        if not message.reply_to_message or not message.reply_to_message.document:
            await sender.send("❌ Ответь на сообщение с файлом")
            return
        doc = message.reply_to_message.document
        await sender.send(
            header("📄 АНАЛИЗ ФАЙЛА", "📄")
            + f"📎 Имя: {doc.file_name}\n"
            + f"📦 Размер: {doc.file_size:,} байт\n"
            + f"📁 Тип: {doc.mime_type or 'неизвестно'}"
            + footer()
        )
        return

    # ---------- SW ----------
    if cmd == "sw":
        text = await need_reply_text()
        if not text:
            return
        await sender.send("✨ " + "".join(RU_EN.get(c.lower(), c) for c in text))
        return

    # ---------- MUTE / UNMUTE ----------
    if cmd in ('mute', 'unmute'):
        unmute = cmd == "unmute"
        target_id = None
        target_name = None
        if message.reply_to_message and message.reply_to_message.from_user:
            tu = message.reply_to_message.from_user
            target_id = tu.id
            target_name = tu.first_name or str(tu.id)
        elif getattr(message.chat, "type", None) == "private" and message.chat.id != user_id:
            target_id = message.chat.id
            target_name = getattr(message.chat, "first_name", None) or str(message.chat.id)
        if target_id is None:
            await sender.send("❌ Ответь на сообщение пользователя")
            return
        if not unmute and target_id == user_id:
            await sender.send("❌ Нельзя замутить себя!")
            return
        if unmute:
            remove_muted(target_id, sender.chat_id)
            await sender.send(f"🔊 {target_name} размучен.")
        else:
            add_muted(target_id, sender.chat_id, user_id)
            await sender.send(f"🔇 {target_name} замучен. Его сообщения будут удаляться.")
        return

    # ---------- AFK ----------
    if cmd == "afk":
        if args:
            set_afk(user_id, " ".join(args))
            await sender.send(f"✅ AFK включён: {' '.join(args)}")
        else:
            remove_afk(user_id)
            await sender.send("✅ AFK выключен")
        return

    # ---------- ANTIMUTE ----------
    if cmd == "antimute":
        new_val = not get_antimute(sender.chat_id)
        set_antimute(sender.chat_id, new_val)
        await sender.send(f"🛡 Антимут {'включён' if new_val else 'выключен'} для этого чата")
        return

    # ---------- KAWAII (режим / переписка ответа) ----------
    if cmd == "kawaii":
        if args and args[0].lower() in ("on", "off", "вкл", "выкл", "1", "0"):
            value = args[0].lower() in ("on", "вкл", "1")
            set_kawaii(user_id, value)
            await sender.send(f"🌸 Режим кавай {'включён' if value else 'выключен'}")
            return
        # Ответ на сообщение — сразу переписываем его в милый стиль
        reply_text = get_reply_text(message)
        if reply_text and not args:
            await sender.send(format_text(reply_text, "kawaii"), parse_mode=None)
            return
        if args and len(args) >= 1:
            # .kawaii <текст> — переписываем текст из команды
            await sender.send(format_text(" ".join(args), "kawaii"), parse_mode=None)
            return
        settings = get_user_settings(user_id)
        set_kawaii(user_id, not settings["kawaii"])
        new_state = not settings["kawaii"]
        await sender.send(
            f"🌸 Режим кавай {'включён ✨' if new_state else 'выключен'}\n"
            + (
                "Теперь твои сообщения будут переписываться в милый стиль автоматически."
                if new_state
                else "Сообщения больше не переписываются."
            )
        )
        return

    # ---------- KAWAII (форматирование текста) ----------
    if cmd in ("uwu", "kawaii_text"):
        text = await need_reply_text()
        if not text:
            return
        await sender.send(f"🌸 {format_text(text, 'kawaii')}", parse_mode=None)
        return

    # ---------- FORMATTING ----------
    if cmd in ("bold", "italic", "monospace", "underline", "leet", "mirror", "slutter", "zalgo"):
        text = await need_reply_text()
        if not text:
            return
        emoji_map = {
            "bold": "💪", "italic": "📝", "monospace": "⌨️", "underline": "📏",
            "leet": "🤖", "mirror": "🪞", "slutter": "🗣", "zalgo": "👹",
        }
        md_modes = {"bold", "italic", "monospace", "underline"}
        formatted = format_text(text, cmd)
        if cmd in md_modes:
            await sender.send(f"{emoji_map[cmd]} {formatted}")
        else:
            await sender.send(f"{emoji_map[cmd]} {formatted}", parse_mode=None)
        return

    if cmd in ("upper", "lower", "reverse"):
        text = await need_reply_text()
        if not text:
            return
        if cmd == "upper":
            await sender.send(f"🔠 {text.upper()}")
        elif cmd == "lower":
            await sender.send(f"🔡 {text.lower()}")
        else:
            await sender.send(f"🔄 {text[::-1]}")
        return

    if cmd == "len":
        text = await need_reply_text()
        if not text:
            return
        await sender.send(
            header("📏 ДЛИНА ТЕКСТА", "📏")
            + f"Символов: *{len(text)}*\n"
            + f"Слов: *{len(text.split())}*\n"
            + f"Пробелов: *{text.count(' ')}*"
            + footer()
        )
        return

    # ---------- GAMES ----------
    if cmd in ("flip", "coin"):
        await sender.send(f"🪙 {random.choice(['🦅 Орёл', '🪙 Решка'])}")
        return

    if cmd == "dice":
        await sender.dice()
        return

    if cmd in ("dart", "basket", "football", "bowling"):
        await sender.dice({"dart": "🎯", "basket": "🏀", "football": "⚽", "bowling": "🎳"}[cmd])
        return

    if cmd == "fortune":
        await sender.send(random.choice(FORTUNES))
        return

    if cmd == "love":
        heart = "❤️" * 5 + "\n" + "❤️" * 7 + "\n" + "❤️" * 9 + "\n" + "❤️" * 7 + "\n" + "❤️" * 5
        await sender.send("❤️\n" + heart)
        return

    if cmd == "rps":
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🗿 Камень", callback_data="rps_rock"),
                    InlineKeyboardButton(text="📄 Бумага", callback_data="rps_paper"),
                    InlineKeyboardButton(text="✂️ Ножницы", callback_data="rps_scissors"),
                ]
            ]
        )
        await sender.send(
            "🎮 *Камень-ножницы-бумага*\nВыбери свой ход:", reply_markup=keyboard
        )
        return

    if cmd == "guess":
        if not args:
            await sender.send("⚠️ `.guess <число 1-10>`")
            return
        try:
            user_guess = int(args[0])
            if not 1 <= user_guess <= 10:
                await sender.send("❌ Число от 1 до 10")
                return
            number = random.randint(1, 10)
            if user_guess == number:
                await sender.send(f"🎉 УГАДАЛ! Это было {number}!")
            else:
                await sender.send(f"❌ Не угадал! Я загадал {number}")
        except ValueError:
            await sender.send("❌ Введи число")
        return

    if cmd == "roulette":
        number = random.randint(0, 36)
        color = "🟢 Зелёное" if number == 0 else ("⚫ Чёрное" if number % 2 == 0 else "🔴 Красное")
        await sender.send(f"🎰 *Рулетка*\nВыпало: *{number}* — {color}")
        return

    if cmd == "slot":
        symbols = ["🍒", "🍋", "🍊", "🍇", "🔔", "💎", "7️⃣"]
        result = [random.choice(symbols) for _ in range(3)]
        if result[0] == result[1] == result[2]:
            win = "🎉 ДЖЕКПОТ!"
        elif len(set(result)) < 3:
            win = "🎯 Выигрыш!"
        else:
            win = "😔 Попробуй ещё!"
        await sender.send(f"🎰 *Слот*\n{' | '.join(result)}\n\n{win}")
        return

    if cmd == "ttt":
        if args and args[0].lower() == "reset":
            delete_game(user_id)
            await sender.send("🗑 Игра удалена")
            return
        game = get_game(user_id)
        if game and game.get("ttt"):
            await sender.send("⚠️ У тебя уже есть активная игра! Выиграй её или удали: `.ttt reset`")
            return
        field = [[" "] * 3 for _ in range(3)]
        save_game(user_id, {"ttt": field})
        keyboard = [
            [InlineKeyboardButton(text="⬜", callback_data=f"ttt_{i}_{j}") for j in range(3)]
            for i in range(3)
        ]
        await sender.send(
            "🎮 *Крестики-нолики*\nТвой ход (X):",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard),
        )
        return

    # ---------- WORDLE (игра в слова) ----------
    RU_WORDS_5 = [
        "абзац", "аборт", "автор", "адрес", "азарт", "актер", "акция", "альфа", "ампер",
        "ангар", "анекд", "арбуз", "арена", "армия", "архив", "аспид", "афиша", "бабка",
        "багаж", "базар", "баксы", "балет", "балка", "бампер", "банан", "бандж", "банкя",
        "барабан"[:5], "баран", "басня", "батар", "бахча", "башня", "бегун", "бидон",
        "бизнес"[:5], "билет", "биолог"[:5], "биржа", "битва", "близк"[:5], "бобер",
        "бокал", "болот", "бомба", "бонус", "бормот"[:5], "ботва", "бочка", "бренч",
        "букет", "бунт", "бурат"[:5], "бутон", "бытие", "вагон", "вазон", "валет",
        "вальс", "ванна", "варан", "ведро", "велеть"[:5], "вера"[:5], "весло", "встря"[:5],
        "вход", "вчера"[:5], "выбор", "выйти", "вялый", "гадать"[:5], "газон", "гамма",
        "гараж", "гарем", "гладь", "глина", "глубок"[:5], "гнев", "годы", "голов"[:5],
        "гонка", "гора", "горох", "гость", "грамм", "гранд", "гребя"[:5], "грибы",
        "груда", "грунт", "грязь", "губка", "гусар", "дается"[:5], "далеко"[:5],
        "данные"[:5], "дверь", "движок"[:5], "дебют", "декан", "дельта", "день", "дерев"[:5],
        "джаз", "джинн", "диван", "дизайн"[:5], "длина", "дождь", "должен"[:5], "домик",
        "дорог"[:5], "доска", "дочка", "дрова", "друг", "дубль", "дупло", "духи", "душа",
        "ебать"[:5], "едва", "едкий", "жаба", "жажда", "жалко", "жгучий"[:5], "желтый"[:5],
        "жемчуг"[:5], "женщина"[:5], "жесток"[:5], "живой", "жилет", "журнал"[:5], "забор",
        "завод", "загар", "закат", "залог", "замер", "занос"[:5], "запах", "заря", "засада"[:5],
        "звезда"[:5], "звонок"[:5], "здоров"[:5], "земля", "зерно", "значит"[:5], "зонт",
        "зрачок"[:5], "зубной"[:5], "игрок", "идея", "идиот", "идол", "изба", "изгиб",
        "измена"[:5], "изучать"[:5], "икона", "икота", "империя"[:5], "инвари"[:5],
        "индекс"[:5], "инерть"[:5], "интерес"[:5], "ирбис", "ирис", "исход", "история"[:5],
        "итог", "кабан", "кабин", "кавун", "кадет", "казак", "калитка"[:5], "камень",
        "канал", "капот", "карта", "каска", "касса", "кашель"[:5], "квас", "квита"[:5],
        "кедр", "кенгуру"[:5], "кино", "кислый"[:5], "класс", "клерк", "ключ", "книга",
        "кнопка"[:5], "кобра", "кожа", "колье", "комета"[:5], "конкур"[:5], "контр"[:5],
        "корабль"[:5], "корпус"[:5], "косой", "кость", "красный"[:5], "кровь", "крутой"[:5],
        "кубок", "кузен", "кулак", "культ", "кумир", "курить"[:5], "курс", "кутюр"[:5],
        "лавка", "лагерь"[:5], "ладно", "лакей", "лапка", "ларек", "лебедь"[:5], "левый",
        "легко", "лекция"[:5], "лента", "лепка", "лесник"[:5], "лететь"[:5], "лиана",
        "лидер", "лимит", "линия", "лирик", "литр", "лифт", "лицей", "лошадь"[:5], "луна",
        "лучше", "лысый", "льгот", "любовь"[:5], "люстра"[:5], "лютня", "магия", "мазут",
        "майор", "макет", "малой", "манго", "марка", "масло", "мастер"[:5], "матрос"[:5],
        "медный"[:5], "мелкий"[:5], "меньше"[:5], "мера", "место", "мечта", "минута"[:5],
        "мирный"[:5], "миф", "мнимый"[:5], "модный"[:5], "молния"[:5], "момент"[:5],
        "море", "мотив", "мотор", "мудрый"[:5], "музей", "музыка"[:5], "мусор", "муха",
        "набор", "навар", "навык", "надежда"[:5], "наивно"[:5], "найти", "налог", "намек",
        "нанос", "напит"[:5], "народ", "натиск"[:5], "начало"[:5], "неверный"[:5],
        "неделя"[:5], "нейлон", "немой", "нерв", "нести", "нефть", "нива", "низкий"[:5],
        "никто", "нитка", "ничто", "новый", "ноготь"[:5], "ноздря", "номер", "носок",
        "нужен", "нутро", "нюанс", "оазис", "обмен", "обмен"[:5], "обычно"[:5], "овощи",
        "овраг", "огонь", "однако"[:5], "олживый"[:5], "опера", "опыт", "орган", "орёл",
        "осень", "остров"[:5], "отбой", "отбор", "ответ", "отдел", "отказ", "отряд",
        "охота", "охрана"[:5], "ошпар"[:5], "павлин"[:5], "пазур"[:5], "пакет", "палиц"[:5],
        "палуба"[:5], "память"[:5], "панель"[:5], "папка", "паром", "паста", "паять",
        "пекло", "пенал", "пение", "пепел", "перец", "перо", "песок", "петля", "пешком"[:5],
        "пiazza"[:5], "пирог", "письмо"[:5], "пицца"[:5], "плавь", "планш"[:5], "пласт"[:5],
        "плечо", "плита", "пляж", "побег", "повар", "погод", "подар"[:5], "поезд",
        "позор", "покер", "поля", "помощь"[:5], "понять"[:5], "попса", "портр"[:5], "посад"[:5],
        "поток", "похоже"[:5], "почва", "поэт", "пояс", "прага"[:5], "прелесть"[:5], "принц"[:5],
        "приют"[:5], "проба", "прогул"[:5], "проект"[:5], "просто"[:5], "птица", "пугать"[:5],
        "пульт", "пункт", "пурга", "путь", "пчела", "пыль", "пышка"[:5], "пятно", "радар",
        "радуга"[:5], "разум", "район", "ракета"[:5], "ранец", "рано", "рапир"[:5], "раса",
        "раствор"[:5], "ребро", "ребус", "регби", "редис"[:5], "режим", "рейс", "рельс",
        "ремень"[:5], "ресница"[:5], "речка", "рифма", "робот", "ровно", "родео"[:5],
        "роль", "роман", "роса", "рубеж", "рубль", "ругать"[:5], "рулет"[:5], "руна",
        "рынок", "рыба", "рысь", "рюкзак"[:5], "рюмка", "рябина"[:5], "садовник"[:5],
        "самец", "сапог", "сбить", "сбор", "свадьба"[:5], "свежий"[:5], "свет", "свинья"[:5],
        "связь", "сделка"[:5], "седло", "сезон", "сеньор"[:5], "сила", "символ"[:5], "сирень",
        "сиски"[:5], "система"[:5], "ситец", "сиять", "сказка"[:5], "скорость"[:5], "скуча"[:5],
        "слава", "слияние"[:5], "слово", "слон", "слух", "смена", "смех", "смола", "смочь"[:5],
        "снаряд"[:5], "снег", "собака"[:5], "сова", "совет", "созыв", "сокол", "солон"[:5],
        "сонный"[:5], "соперник"[:5], "спальня"[:5], "спец"[:5], "список"[:5], "спор", "справа"[:5],
        "срам", "срок", "стадо", "станок"[:5], "старт", "стекло"[:5], "стена", "стервя"[:5],
        "стихи", "стойка"[:5], "страница"[:5], "струя", "суббота"[:5], "суета", "супер", "сфера",
        "схема", "сцена", "счёт", "сюрприз"[:5], "таблица"[:5], "тайга", "также"[:5], "талант"[:5],
        "танец", "тариф", "тачка", "тварь", "творить"[:5], "театр", "тень", "тепло", "терять"[:5],
        "тесно", "тетрад"[:5], "тигр", "типичный"[:5], "тире", "титул", "тишина"[:5], "ткач",
        "товар", "токар"[:5], "толпа", "тонкий"[:5], "топор", "торг", "трава", "трезвый"[:5],
        "трижды"[:5], "тройка"[:5], "трубка"[:5], "тумба", "тупик", "турист"[:5], "туча",
        "тыква", "тюрьма"[:5], "убогий"[:5], "убыток"[:5], "уважение"[:5], "ужас", "улица",
        "уметь", "умный", "улыбка"[:5], "умыть", "унция", "упор", "успех", "утро", "ухать",
        "уход", "фазан", "факел", "фамилия"[:5], "фанат", "фартук"[:5], "февраль"[:5],
        "феномен"[:5], "фея", "фибра", "физик", "фильм", "финал", "флаг", "флокс", "фокус",
        "фольга"[:5], "форма", "фото", "фраза", "фрукт", "функция"[:5], "фураж"[:5], "халат",
        "хамелеон"[:5], "хата", "хвост", "химия", "хирург"[:5], "хобот", "хозяин"[:5], "холм",
        "хочется"[:5], "худоба"[:5], "хурма", "царь", "цветок"[:5], "целик", "цемент"[:5],
        "центр", "цикада"[:5], "цинк", "цирк", "цитра", "цыпленок"[:5], "чайка", "чайник"[:5],
        "часы", "челн", "человек"[:5], "чемодан"[:5], "чепуха"[:5], "червяк"[:5], "черта",
        "число", "чистый"[:5], "читать"[:5], "чудо", "чужой", "чулок", "шаблон"[:5], "шанс",
        "шапка", "шатёр", "шахта"[:5], "шелк", "шепот"[:5], "шерсть"[:5], "шестёрка"[:5],
        "шишка", "шкаф", "школа"[:5], "шкура", "шланг", "шлем", "шлюз", "шов", "шоколад"[:5],
        "шорох", "шрам", "штаны", "штора", "штук", "шум", "щека", "щенок"[:5], "эбой"[:5],
        "эго", "экзамен"[:5], "элемент"[:5], "элита", "эмоция"[:5], "энергия"[:5], "эпатаж"[:5],
        "эпилог"[:5], "эпитет", "эпоха", "эрудит"[:5], "эскадра"[:5], "этика", "этюд", "эфир",
        "эффект"[:5], "эшелон"[:5], "юбилей"[:5], "юность", "юноша", "юрист", "юфть", "ягода",
        "ягоди"[:5], "ядро", "язык", "яйцо", "якорь", "яма", "янтарь"[:5], "яркий"[:5],
        "ярмарка"[:5], "ясный"[:5], "ятрь", "ячмень"[:5], "ящик", "ящер",
    ]

    if cmd == "wordle":
        if args and args[0].lower() == "reset":
            delete_wordle(user_id)
            await sender.send("🗑 Игра сброшена")
            return
        state = get_wordle(user_id)
        if state:
            await sender.send("⚠️ У тебя уже есть активная игра! Заверши её или сбрось: `.wordle reset`")
            return
        word = random.choice(RU_WORDS_5)
        set_wordle(user_id, word)
        await sender.send(
            "🟩🟨⬜ *Wordle (5 букв)*\n\n"
            "Я загадал слово из 5 букв!\n"
            "Пиши `.w <слово>` для попытки\n"
            "🟩 — буква на месте\n"
            "🟨 — буква в слове, но не на месте\n"
            "⬜ — буквы нет\n\n"
            f"Попыток: 6"
        )
        return

    if cmd == "w":
        state = get_wordle(user_id)
        if not state:
            await sender.send("⚠️ Нет активной игры. Начни: `.wordle`")
            return
        if not args:
            await sender.send("⚠️ `.w <5-буквенное слово>`")
            return
        guess = args[0].lower()
        if len(guess) != 5:
            await sender.send("⚠️ Слово должно быть из 5 букв")
            return
        word = state["word"]
        attempts = state["attempts"] + 1
        history = json.loads(state["history"])
        history.append(guess)
        update_wordle(user_id, attempts, history)

        result = []
        word_chars = list(word)
        guess_chars = list(guess)
        for i in range(5):
            if guess_chars[i] == word_chars[i]:
                result.append("🟩")
                word_chars[i] = None
            elif guess_chars[i] in word_chars:
                result.append("🟨")
                word_chars[word_chars.index(guess_chars[i])] = None
            else:
                result.append("⬜")

        display = ""
        for i, h in enumerate(history):
            r = "🟩🟨⬜"
            # Recalculate for display
            wc = list(word)
            gc = list(h)
            row_result = []
            for j in range(5):
                if gc[j] == wc[j]:
                    row_result.append("🟩")
                    wc[j] = None
                elif gc[j] in wc:
                    row_result.append("🟨")
                    wc[wc.index(gc[j])] = None
                else:
                    row_result.append("⬜")
            display += f"{i+1}. `{h}` {''.join(row_result)}\n"

        if guess == word:
            delete_wordle(user_id)
            update_fun_stats(user_id, "games_won")
            update_fun_stats(user_id, "games_played")
            await sender.send(f"🎉 *Угадал!* Слово: `{word}`\n\n{display}\nПопыток: {attempts}")
        elif attempts >= 6:
            delete_wordle(user_id)
            update_fun_stats(user_id, "games_played")
            await sender.send(f"💀 *Проиграл!* Слово было: `{word}`\n\n{display}")
        else:
            await sender.send(f"📝 Попытка {attempts}/6:\n{display}\nПродолжай: `.w <слово>`")
        return

    # ---------- HANGMAN (виселица) ----------
    RU_WORDS_HANG = [
        "программист", "компьютер", "телеграм", "бутерброд", "пельмень", "велосипед",
        "каштан", "ежедневник", "метеорит", "кенгуру", "крокодил", "альбатрос",
        "шифропрограмм"[:11], "экскаватор", "паровоз", "бабочка", "радиоузел"[:9],
        "лабиринт", "аппетит", "блокнот", "галерея", "деревня", "жонглер", "загадка",
        "интернет"[:9], "капуста", "лекарство"[:9], "машина", "ноутбук", "облако",
        "памятник"[:8], "ракета", "самолет", "телефон", "ураган", "фонарь", "хоккей",
        "цветок", "чемодан", "шоколад", "электрон"[:8], "ягодник"[:7], "якорь",
        "барабан", "вертолет"[:8], "гитара", "дерево", "ежевика", "жираф", "зонт",
        "игрушка"[:7], "йогурт", "кактус", "лыжник", "музыка", "носорог"[:7],
        "облако", "пальто", "рисунок"[:7], "собака", "тарелка", "укол", "фишка",
        "хлеб", "цапля", "черепаха"[:8], "шарик", "ящерица"[:8], "юрист",
    ]

    if cmd == "hangman":
        if args and args[0].lower() == "reset":
            delete_hangman(user_id)
            await sender.send("🗑 Игра сброшена")
            return
        state = get_hangman(user_id)
        if state:
            await sender.send("⚠️ У тебя уже есть активная игра! Заверши её или сбрось: `.hangman reset`")
            return
        word = random.choice(RU_WORDS_HANG)
        set_hangman(user_id, word)
        display = " ".join("_" for _ in word)
        await sender.send(
            "🪢 *Виселица*\n\n"
            f"Слово: `{display}`\n"
            f"Букв: {len(word)}\n\n"
            "Пиши `.h <буква>` или `.h слово`\n"
            "Ошибок: 0/6"
        )
        return

    if cmd == "h":
        state = get_hangman(user_id)
        if not state:
            await sender.send("⚠️ Нет активной игры. Начни: `.hangman`")
            return
        if not args:
            await sender.send("⚠️ `.h <буква>`")
            return
        guess = args[0].lower()
        word = state["word"]
        guessed = json.loads(state["guessed"])
        wrong = state["wrong"]

        if len(guess) == 1:
            if guess in guessed:
                await sender.send("⚠️ Эта буква уже была")
                return
            guessed.append(guess)
            if guess not in word:
                wrong += 1
        elif len(guess) == len(word):
            if guess == word:
                update_fun_stats(user_id, "games_won")
                update_fun_stats(user_id, "games_played")
                delete_hangman(user_id)
                await sender.send(f"🎉 *Угадал!* Слово: `{word}`")
                return
            else:
                wrong += 1
        else:
            await sender.send("⚠️ Введи одну букву или всё слово")
            return

        update_hangman(user_id, guessed, wrong)

        display = " ".join(ch if ch in guessed else "_" for ch in word)
        hangman_pics = [
            "⬜⬜⬜⬜⬜\n⬜\n⬜\n⬜",
            "⬜⬜⬜⬜⬜\n⬜   O\n⬜\n⬜",
            "⬜⬜⬜⬜⬜\n⬜   O\n⬜   |\n⬜",
            "⬜⬜⬜⬜⬜\n⬜   O\n⬜  /|\n⬜",
            "⬜⬜⬜⬜⬜\n⬜   O\n⬜  /|\\\n⬜",
            "⬜⬜⬜⬜⬜\n⬜   O\n⬜  /|\\\n⬜  /",
        ]
        pic = hangman_pics[min(wrong, 5)]

        if wrong >= 6:
            update_fun_stats(user_id, "games_played")
            delete_hangman(user_id)
            await sender.send(f"💀 *Проиграл!* Слово было: `{word}`\n\n{pic}")
        elif all(ch in guessed for ch in word):
            update_fun_stats(user_id, "games_won")
            update_fun_stats(user_id, "games_played")
            delete_hangman(user_id)
            await sender.send(f"🎉 *Угадал!* Слово: `{word}`")
        else:
            await sender.send(
                f"🪢 Виселица\n\n{pic}\n\n"
                f"Слово: `{display}`\n"
                f"Буквы: {' '.join(sorted(set(guessed)))}\n"
                f"Ошибок: {wrong}/6"
            )
        return

    # ---------- MEMORY (память) ----------
    if cmd == "memory":
        if args and args[0].lower() == "reset":
            delete_memory(user_id)
            await sender.send("🗑 Игра сброшена")
            return
        state = get_memory(user_id)
        if state:
            await sender.send("⚠️ У тебя уже есть активная игра! Заверши её или сбрось: `.memory reset`")
            return
        emojis = random.sample(["🍎", "🍌", "🍇", "🍓", "🍊", "🍑", "🍍", "🥝"], 8)
        cards = emojis + emojis
        random.shuffle(cards)
        set_memory(user_id, cards)
        display = " ".join(f"`{i+1}`" for i in range(16))
        await sender.send(
            "🧠 *Память (найди пары)*\n\n"
            f"Позиции: {display}\n\n"
            "Пиши `.m <первая> <вторая>` (например `.m 3 7`)\n"
            "Найди все 8 пар!"
        )
        return

    if cmd == "m":
        state = get_memory(user_id)
        if not state:
            await sender.send("⚠️ Нет активной игры. Начни: `.memory`")
            return
        if len(args) < 2:
            await sender.send("⚠️ `.m <номер1> <номер2>`")
            return
        try:
            a, b = int(args[0]) - 1, int(args[1]) - 1
        except ValueError:
            await sender.send("⚠️ Введи номера от 1 до 16")
            return
        if not (0 <= a < 16 and 0 <= b < 16) or a == b:
            await sender.send("⚠️ Введи два разных номера от 1 до 16")
            return
        cards = json.loads(state["cards"])
        matched = json.loads(state["matched"])
        if a in matched or b in matched:
            await sender.send("⚠️ Одна из карточек уже найдена")
            return

        if cards[a] == cards[b]:
            matched.extend([a, b])
            update_memory(user_id, [], matched)
            if len(matched) == 16:
                update_fun_stats(user_id, "games_won")
                update_fun_stats(user_id, "games_played")
                delete_memory(user_id)
                await sender.send(f"🎉 *Все пары найдены!* ({cards[a]})")
            else:
                await sender.send(f"✅ Пара найдена! {cards[a]}\nПар осталось: {(16 - len(matched)) // 2}")
        else:
            await sender.send(f"❌ Не пара: {cards[a]} и {cards[b]}")
        return

    # ---------- MATH (быстрый счёт) ----------
    if cmd == "math":
        if args and args[0].lower() == "reset":
            delete_game(user_id)
            await sender.send("🗑 Игра сброшена")
            return
        game = get_game(user_id)
        if game and game.get("math"):
            await sender.send("⚠️ Уже есть активная игра! Заверши её или сбрось: `.math reset`")
            return
        a = random.randint(1, 50)
        b = random.randint(1, 50)
        op = random.choice(["+", "-", "*"])
        answer = {"+": a + b, "-": a - b, "*": a * b}[op]
        save_game(user_id, {"math": {"a": a, "b": b, "op": op, "answer": answer, "score": 0, "total": 0}})
        await sender.send(
            "🧮 *Быстрый счёт*\n\n"
            f"Сколько будет: *{a} {op} {b}?*\n\n"
            "Пиши `.ans <число>`\n"
            "5 вопросов. Поехали!"
        )
        return

    if cmd == "ans":
        game = get_game(user_id)
        if not game or not game.get("math"):
            await sender.send("⚠️ Нет активной игры. Начни: `.math`")
            return
        if not args:
            await sender.send("⚠️ `.ans <число>`")
            return
        try:
            user_ans = int(args[0])
        except ValueError:
            await sender.send("❌ Введи число")
            return
        math_state = game["math"]
        math_state["total"] += 1
        if user_ans == math_state["answer"]:
            math_state["score"] += 1
            feedback = "✅ Верно!"
        else:
            feedback = f"❌ Неверно! Было: {math_state['answer']}"

        if math_state["total"] >= 5:
            score = math_state["score"]
            if score >= 4:
                update_fun_stats(user_id, "games_won")
            update_fun_stats(user_id, "games_played")
            delete_game(user_id)
            rating = "🏆 Отлично!" if score >= 4 else ("👍 Неплохо" if score >= 3 else "😅 Ещё потренируйся")
            await sender.send(f"{feedback}\n\n{rating}\nРезультат: *{score}/5*")
        else:
            a = random.randint(1, 50)
            b = random.randint(1, 50)
            op = random.choice(["+", "-", "*"])
            answer = {"+": a + b, "-": a - b, "*": a * b}[op]
            math_state.update({"a": a, "b": b, "op": op, "answer": answer})
            save_game(user_id, {"math": math_state})
            await sender.send(
                f"{feedback}\n\n"
                f"Вопрос {math_state['total'] + 1}/5\n"
                f"*{a} {op} {b}* = ?\n"
                f"Твой счёт: {math_state['score']}"
            )
        return

    # ---------- BATTLE (битва с ботом) ----------
    if cmd == "battle":
        if args and args[0].lower() == "reset":
            delete_battle(user_id)
            await sender.send("🗑 Битва сброшена")
            return
        state = get_battle(user_id)
        if state:
            await sender.send("⚠️ У тебя уже есть активная битва! Продолжи или сбрось: `.battle reset`")
            return
        set_battle(user_id)
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="⚔️ Атака", callback_data="bat_attack"),
                    InlineKeyboardButton(text="🛡 Защита", callback_data="bat_defend"),
                    InlineKeyboardButton(text="💚 Лечить", callback_data="bat_heal"),
                ]
            ]
        )
        await sender.send(
            "⚔️ *Битва с ботом*\n\n"
            "Твоё HP: 100 | HP бота: 100\n\n"
            "Выбери действие:",
            reply_markup=keyboard,
        )
        return

    # ---------- 8BALL (магический шар) ----------
    if cmd in ("8ball", "шар", "ball"):
        if not args:
            await sender.send("⚠️ `.8ball <вопрос>`")
            return
        answers = [
            "🔮 Да, определённо!", "🔮 Без сомнений!", "🔮 Да!", "🔮 Скорее всего.",
            "🔮 Возможно.", "🔮 Спроси позже.", "🔮 Не могу сказать.",
            "🔮 Скорее нет.", "🔮 Нет.", "🔮 Нет, ни в коем случае!",
            "🔮 Глупый вопрос! 😄", "🔮 Звёзды говорят — да! ⭐",
        ]
        await sender.send(random.choice(answers))
        return

    # ---------- RATE (оценка) ----------
    if cmd == "rate":
        if not args:
            await sender.send("⚠️ `.rate <текст>`")
            return
        text = " ".join(args)
        score = random.randint(0, 10)
        stars = "⭐" * score + "☆" * (10 - score)
        await sender.send(f"📊 *Оценка*\n\n{text}\n{stars}\n\n{score}/10")
        return

    # ---------- SHIP (пара) ----------
    if cmd == "ship":
        if not args or len(args) < 2:
            await sender.send("⚠️ `.ship <имя1> <имя2>`")
            return
        name1, name2 = args[0], args[1]
        percent = random.randint(0, 100)
        hearts = "❤️" * (percent // 10) + "🤍" * (10 - percent // 10)
        verdict = "💘 Идеальная пара!" if percent >= 80 else (
            "💕 Отличная пара!" if percent >= 60 else (
                "🤔 Средне..." if percent >= 40 else (
                    "😬 Не очень" if percent >= 20 else "💔 Мимо кассы"
                )
            )
        )
        await sender.send(
            f"💘 *Совместимость*\n\n{name1} + {name2}\n{hearts}\n\n"
            f"*{percent}%*\n{verdict}"
        )
        return

    # ---------- REACTIONS (реакции) ----------
    REACTIONS = {
        "hug": ("🤗", "обнимашки"),
        "slap": ("👋", "шлепок"),
        "pat": ("🤚", "поглаживание"),
        "wink": ("😉", "подмигивание"),
        "dance": ("💃", "танцует"),
        "cry": ("😢", "плачет"),
        "kiss": ("😘", "поцелуй"),
        "angry": ("😡", "злится"),
        "smile": ("😊", "улыбается"),
        "laugh": ("🤣", "смеётся"),
        "facepalm": ("🤦", "лицепаль"),
        "think": ("🤔", "задумался"),
        "clap": ("👏", "аплодирует"),
        "highfive": ("🙌", "пять"),
        "poke": ("👉", "тычет"),
    }
    if cmd in REACTIONS:
        emoji, label = REACTIONS[cmd]
        target = get_target(message)
        await sender.send(f"{emoji} {target.first_name} {label}!")
        return

    # ---------- URBAN (город сленга) ----------
    if cmd == "urban":
        if not args:
            await sender.send("⚠️ `.urban <слово>`")
            return
        query = " ".join(args)
        status_msg = await sender.send(f"📖 *Ищу: {query}*")
        definition = None
        for attempt in range(3):
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        "https://api.urbandictionary.com/v0/define",
                        params={"term": query},
                        timeout=aiohttp.ClientTimeout(total=30),
                    ) as resp:
                        if resp.status == 200:
                            d = await resp.json()
                            if d.get("list"):
                                definition = d["list"][0]["definition"][:400]
                                example = d["list"][0].get("example", "")[:200]
                                thumbs = d["list"][0].get("thumbs_up", 0)
                                await sender.edit(
                                    status_msg.message_id,
                                    header("📖 URBAN DICTIONARY", "📖")
                                    + f"🔍 *{query}*\n\n{definition}\n\n"
                                    + (f"📝 *Пример:* {example}\n\n" if example else "")
                                    + f"👍 Лайков: {thumbs}"
                                    + footer(),
                                )
                                return
                            break
            except Exception:
                pass
            await asyncio.sleep(1.5)
        await sender.edit(status_msg.message_id, f"❌ Не найдено: «{query}»")
        return

    # ---------- QUOTE (цитата) ----------
    if cmd == "quote":
        status_msg = await sender.send("💬 *Ищу цитату...*")
        quotes = None
        for attempt in range(3):
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        "https://api.quotable.io/random",
                        timeout=aiohttp.ClientTimeout(total=30),
                    ) as resp:
                        if resp.status == 200:
                            d = await resp.json()
                            quotes = d
                            break
            except Exception:
                pass
            await asyncio.sleep(1.5)
        if quotes:
            await sender.edit(
                status_msg.message_id,
                header("💬 ЦИТАТА", "💬")
                + f"_{quotes.get('content', '')}_\n\n— *{quotes.get('author', 'Неизвестен')}*"
                + footer(),
            )
        else:
            local_quotes = [
                ("Будь изменением, которое хочешь увидеть в мире.", "Махатма Ганди"),
                ("Единственный способ делать великую работу — любить то, что делаешь.", "Стив Джобс"),
                ("Жизнь — это то, что происходит, пока ты строишь другие планы.", "Джон Леннон"),
                ("Простота — это высшая степень совершенства.", "Леонардо да Винчи"),
                ("Не бойся врагов, которые атакуют тебя. Бойся друзей, которые обманывают.", "Фридрих Ницше"),
            ]
            q, a = random.choice(local_quotes)
            await sender.edit(
                status_msg.message_id,
                header("💬 ЦИТАТА", "💬") + f"_{q}_\n\n— *{a}*" + footer(),
            )
        return

    # ---------- CURRENCY (курс валют) ----------
    if cmd == "currency":
        if len(args) < 2:
            await sender.send("⚠️ `.currency <сумма> <валюта>`\nНапример: `.currency 100 USD`")
            return
        try:
            amount = float(args[0])
        except ValueError:
            await sender.send("❌ Введи число")
            return
        currency = args[1].upper()
        status_msg = await sender.send(f"💱 *Конвертирую {amount} {currency}...*")
        rate_data = None
        for attempt in range(3):
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        f"https://api.exchangerate-api.com/v4/latest/{currency}",
                        timeout=aiohttp.ClientTimeout(total=30),
                    ) as resp:
                        if resp.status == 200:
                            d = await resp.json()
                            rate_data = d
                            break
            except Exception:
                pass
            await asyncio.sleep(1.5)
        if rate_data and "rates" in rate_data:
            rates = rate_data["rates"]
            lines = [header(f"💱 {amount} {currency}", "💱")]
            for target in ["RUB", "EUR", "UAH", "BYN", "KZT", "USD"]:
                if target in rates and target != currency:
                    converted = amount * rates[target]
                    lines.append(f"  {target}: *{converted:,.2f}*")
            lines.append(footer())
            await sender.edit(status_msg.message_id, "\n".join(lines))
        else:
            await sender.edit(status_msg.message_id, "❌ Не удалось получить курс валют")
        return

    # ---------- QR (QR-код) ----------
    if cmd == "qr":
        if not args:
            await sender.send("⚠️ `.qr <текст или ссылка>`")
            return
        text = " ".join(args)
        qr_url = f"https://api.qrserver.com/v1/create-qr-code/?size=300x300&data={text}"
        await sender.photo(qr_url, caption=f"📱 QR-код для: {text[:50]}")
        return

    # ---------- TIMER (таймер) ----------
    if cmd == "timer":
        if not args or not args[0].isdigit():
            await sender.send("⚠️ `.timer <секунды>`")
            return
        seconds = min(int(args[0]), 3600)
        await sender.send(f"⏱ Таймер запущен: {seconds} сек")
        await asyncio.sleep(seconds)
        await sender.send(f"⏰ *Таймер! {seconds} сек прошло!*")
        return

    # ---------- COINFLIP (монетка с записью) ----------
    if cmd == "coinflip":
        result = random.choice(["Орёл", "Решка"])
        await sender.send(f"🪙 *{result}*")
        return

    # ---------- RANDOM (случайное число) ----------
    if cmd == "random":
        if len(args) < 2:
            lo, hi = 1, 100
        else:
            try:
                lo, hi = int(args[0]), int(args[1])
            except ValueError:
                await sender.send("❌ Введи два числа")
                return
            if lo > hi:
                lo, hi = hi, lo
        await sender.send(f"🎲 Случайное число: *{random.randint(lo, hi)}*")
        return

    # ---------- DICE ROLL (кубики) ----------
    if cmd == "roll":
        count = min(int(args[0]), 10) if args and args[0].isdigit() else 2
        rolls = [random.randint(1, 6) for _ in range(count)]
        await sender.send(f"🎲 Кости: {' + '.join(map(str, rolls))} = *{sum(rolls)}*")
        return

    # ---------- FORTUNE TELLER ----------
    if cmd == "horoscope":
        signs = {
            "овен": "♈", "телец": "♉", "близнецы": "♊", "рак": "♋",
            "лев": "♌", "дева": "♍", "весы": "♎", "скорпион": "♏",
            "стрелец": "♐", "козерог": "♑", "водолей": "♒", "рыбы": "♓",
        }
        if not args:
            await sender.send("⚠️ `.horoscope <знак зодиака>`")
            return
        sign = args[0].lower()
        if sign not in signs:
            await sender.send("❌ Неизвестный знак зодиака")
            return
        fortunes = [
            "Сегодня отличный день для новых начинаний! 🌟",
            "Будь осторожен с финансами — возможны неожиданные траты. 💸",
            "Любовь уже рядом — присмотрись к окружению. ❤️",
            "Твои идеи оценят — не бойся высказаться. 💡",
            "Сконцентрируйся на главном, остальное подождёт. 🎯",
            "Сюрприз ждёт тебя сегодня! 🎁",
            "День благоприятен для учёбы и саморазвития. 📚",
            "Отдыхай больше — выгорание не за горами. 🧘",
        ]
        await sender.send(
            f"{signs[sign]} *Гороскоп*\n\n"
            f"Знак: {sign.capitalize()}\n"
            f"{random.choice(fortunes)}"
        )
        return

    # ---------- FUN STATS ----------
    if cmd == "funstats":
        s = get_fun_stats(user_id)
        await sender.send(
            header("🎮 МОЯ СТАТИСТИКА", "🎮")
            + f"🏆 Побед: *{s['games_won']}*\n"
            + f"🎮 Игр сыграно: *{s['games_played']}*\n"
            + f"😂 Шуток: *{s['jokes_sent']}*"
            + footer()
        )
        return

    # ---------- DELETED (просмотр удалённых) ----------
    if cmd == "deleted":
        # В личке бота — показываем последний активный бизнес-чат владельца
        target_chat = sender.chat_id
        if sender.conn_id is None:
            last = get_last_chat(user_id)
            if last is None and neondb.enabled():
                last = await neon_call(neondb.get_last_chat, user_id)
            if last is not None:
                target_chat = last
        if args and args[0].lower() == "clear":
            # clear в текущем/последнем чате
            clear_deleted_messages(target_chat)
            await sender.send("✅ Сохранённые удалённые сообщения очищены.")
            return
        show_all = bool(args) and args[0].lower() == "all"
        msgs = []
        if not show_all:
            msgs = get_deleted_messages(target_chat, 20)
            if not msgs and neondb.enabled():
                msgs = await neon_call(neondb.get_deleted, target_chat, 20) or []
        if not msgs and not show_all:
            # fallback: показываем из всех чатов
            show_all = True
            msgs = get_deleted_messages_all(20)
            if not msgs and neondb.enabled():
                msgs = await neon_call(neondb.get_deleted, None, 20) or []
        if show_all and not msgs:
            await sender.send(
                "🗑 Нет сохранённых удалённых сообщений.\n\n"
                "Удаления приходят из Business-чатов (бот должен видеть сообщения); "
                "в обычных чатах Telegram такие события не присылает."
            )
            return
        text = header("🗑 УДАЛЁННЫЕ (ВСЕ ЧАТЫ)" if show_all else "🗑 УДАЛЁННЫЕ СООБЩЕНИЯ", "🗑")
        for m in msgs:
            text += _deleted_entry(m, show_chat=show_all)
        text += f"Всего: {len(msgs)}"
        text += footer()
        await sender.send(text)
        return

    # ---------- EDITS (просмотр изменённых) ----------
    if cmd in ("edits", "изменённые", "правки"):
        target_chat = sender.chat_id
        if sender.conn_id is None:
            last = get_last_chat(user_id)
            if last is None and neondb.enabled():
                last = await neon_call(neondb.get_last_chat, user_id)
            if last is not None:
                target_chat = last
        show_all = bool(args) and args[0].lower() == "all"
        limit = 20
        if args:
            try:
                limit = max(5, min(100, int(args[0])))
                show_all = False
            except ValueError:
                pass
        msgs = []
        if not show_all:
            msgs = get_edited_messages(target_chat, limit)
            if not msgs and neondb.enabled():
                msgs = await neon_call(neondb.get_edited, target_chat, limit) or []
        if not msgs:
            show_all = True
            msgs = get_edited_messages(None, limit)
            if not msgs and neondb.enabled():
                msgs = await neon_call(neondb.get_edited, None, limit) or []
        if not msgs:
            await sender.send(
                "✏️ Нет сохранённых изменённых сообщений.\n\n"
                "Изменения приходят из Business-чатов (бот должен видеть сообщения)."
            )
            return
        text = header("✏️ ИЗМЕНЁННЫЕ (ВСЕ ЧАТЫ)" if show_all else "✏️ ИЗМЕНЁННЫЕ СООБЩЕНИЯ", "✏️")
        for m in msgs:
            text += _edited_entry(m, show_chat=show_all)
        text += f"Всего: {len(msgs)}"
        text += footer()
        await sender.send(text)
        return

    # ---------- AUTORESPONDER (автоответчик) ----------
    if cmd == "auto":
        if not args:
            auto = get_autoresponder(sender.chat_id)
            if auto:
                status = "✅ Включён" if auto["is_active"] else "❌ Выключен"
                await sender.send(
                    header("🤖 АВТООТВЕТЧИК", "🤖")
                    + f"Статус: {status}\n"
                    + f"Ответ: {auto['response'] or 'не задан'}\n"
                    + f"Ключевое слово: {auto['pattern'] or 'любое'}\n\n"
                    + "Команды:\n"
                    + "`.auto on` — включить\n"
                    + "`.auto off` — выключить\n"
                    + "`.auto set <текст>` — задать ответ\n"
                    + "`.auto keyword <слово>` — отвечать только на это слово\n"
                    + "`.auto test` — тест"
                    + footer()
                )
            else:
                await sender.send(
                    "🤖 Автоответчик не настроен.\n\n"
                    "`.auto set <текст>` — задать ответ\n"
                    "`.auto on` — включить\n"
                    "`.auto off` — выключить\n"
                    "`.auto keyword <слово>` — отвечать только на слово"
                )
            return
        action = args[0].lower()
        if action == "on":
            set_autoresponder(sender.chat_id, True)
            await sender.send("✅ Автоответчик включён")
        elif action == "off":
            set_autoresponder(sender.chat_id, False)
            await sender.send("❌ Автоответчик выключен")
        elif action == "set":
            if len(args) < 2:
                await sender.send("⚠️ `.auto set <текст ответа>`")
                return
            response_text = " ".join(args[1:])
            auto = get_autoresponder(sender.chat_id)
            is_active = auto["is_active"] if auto else True
            set_autoresponder(sender.chat_id, is_active, response=response_text)
            await sender.send(f"✅ Ответ задан: {response_text}")
        elif action == "keyword":
            if len(args) < 2:
                set_autoresponder(sender.chat_id, get_autoresponder(sender.chat_id)["is_active"] if get_autoresponder(sender.chat_id) else False, pattern="")
                await sender.send("✅ Ключевое слово очищено — отвечаю на все сообщения")
                return
            keyword = " ".join(args[1:])
            auto = get_autoresponder(sender.chat_id)
            is_active = auto["is_active"] if auto else True
            set_autoresponder(sender.chat_id, is_active, pattern=keyword)
            await sender.send(f"✅ Отвечаю только на сообщения, содержащие: «{keyword}»")
        elif action == "test":
            auto = get_autoresponder(sender.chat_id)
            if not auto or not auto["response"]:
                await sender.send("❌ Ответ не задан")
                return
            await sender.send(f"🤖 *Тест:* {auto['response']}")
        else:
            await sender.send("❌ Неизвестное действие. Смотри `.auto`")
        return

    # ---------- MTPROTO (ключи для чтения СТАРОЙ истории) ----------
    if cmd in ("mtproto", "mtproto_api", "apikeys", "мтпрото"):
        if len(args) < 2 or not args[0].isdigit():
            await sender.send(
                "🔑 *MTProto-ключи* — чтобы .history читал СТАРЫЕ сообщения "
                "(до 5000), а не только новые\n\n"
                "1. Открой https://my.telegram.org (свой номер)\n"
                "2. API development tools → создай приложение\n"
                "3. Скопируй api_id и api_hash и отправь:\n"
                "`.mtproto <api_id> <api_hash>`\n\n"
                "Пример: `.mtproto 123456 0123456789abcdef0123456789abcdef`\n\n"
                "💡 Вход в аккаунт: Telegram блокирует код, введённый в чат. "
                "Надёжно — запусти на компьютере: `python mtproto_login.py`"
            )
            return
        api_id_val, api_hash_val = args[0], args[1]
        env_path = os.path.join(BASE_DIR, ".env")
        try:
            with open(env_path, encoding="utf-8") as f:
                env_lines = f.read().splitlines()
        except OSError:
            env_lines = []
        new_lines, has_id, has_hash = [], False, False
        for ln in env_lines:
            if ln.startswith("TG_API_ID="):
                new_lines.append(f"TG_API_ID={api_id_val}")
                has_id = True
            elif ln.startswith("TG_API_HASH="):
                new_lines.append(f"TG_API_HASH={api_hash_val}")
                has_hash = True
            else:
                new_lines.append(ln)
        if not has_id:
            new_lines.append(f"TG_API_ID={api_id_val}")
        if not has_hash:
            new_lines.append(f"TG_API_HASH={api_hash_val}")
        with open(env_path, "w", encoding="utf-8") as f:
            f.write("\n".join(new_lines) + "\n")
        # активируем сразу, без перезапуска
        os.environ["TG_API_ID"] = api_id_val
        os.environ["TG_API_HASH"] = api_hash_val

        await sender.send("✅ Ключи MTProto сохранены!\n⏳ Проверяю чтение истории…")
        chat_test = sender.chat_id
        if sender.conn_id is None:
            chat_test = get_last_chat(user_id) or chat_test
        test_msgs = await fetch_history_pyrogram(chat_test, 5, user_id)
        if test_msgs:
            await sender.send(
                f"✅ Работает! Прочитано {len(test_msgs)} старых сообщений.\n\n"
                "Теперь напиши `.history 3000` — и получишь статистику "
                "по реальной истории переписки."
            )
        else:
            await sender.send(
                "⚠️ Ключи сохранены, но прочитать историю не вышло.\n\n"
                "Нужен вход в аккаунт MTProto:\n"
                "1. `.login +79001234567` — номер аккаунта\n"
                "2. код придёт в Telegram\n"
                "3. `.code <код>` — завершить вход\n\n"
                "`.history` по собранной ботом части работает и без этого.\n\n"
                "💡 Надёжный вход без кода в чате: `python mtproto_login.py`"
            )
        return

    # ---------- LOGIN (вход в MTProto для чтения старой истории) ----------
    if cmd in ("login", "логин", "войти"):
        phone_raw = " ".join(args).strip()
        digits = "".join(c for c in phone_raw if c.isdigit())
        if len(digits) < 10:
            markup = _webapp_login_markup(user_id)
            text = (
                "📱 Нужен номер аккаунта в международном формате:\n"
                "`.login +79001234567`\n\n"
                "Код придёт в Telegram (не SMS). Потом: `.code <код>`\n\n"
            )
            if markup:
                text += (
                    "🌐 Или войди через Web App — номер и код в одном окне, "
                    "сессия сразу сохранится в базе.\n\n"
                )
            text += (
                "⚠️ Telegram блокирует вход, если код введён в чат. "
                "Надёжный способ: Web App или `python mtproto_login.py` на компьютере."
            )
            await sender.send(text, reply_markup=markup)
            return
        api_id_v = (os.getenv("TG_API_ID") or "").strip()
        api_hash_v = (os.getenv("TG_API_HASH") or "").strip()
        if not api_id_v or not api_hash_v:
            await sender.send(
                "🔑 Сначала введи ключи: `.mtproto <api_id> <api_hash>`\n"
                "(my.telegram.org → API development tools)"
            )
            return
        phone = "+" + digits

        # закрываем прошлую попытку
        prev = pending_mtproto_login.pop(user_id, None)
        if prev:
            try:
                await prev["app"].disconnect()
            except Exception:
                pass

        try:
            from pyrogram import Client
        except ImportError:
            await sender.send("⚠️ Pyrogram не установлен: `pip install pyrogram`")
            return
        workdir = os.path.join(BASE_DIR, "sessions")
        existing_str, _existing_name = await _load_mtproto_session_string(user_id)
        if existing_str:
            app = Client(f"login_{user_id}", api_id=int(api_id_v),
                         api_hash=api_hash_v, session_string=existing_str,
                         in_memory=True)
        else:
            app = Client(f"login_{user_id}", api_id=int(api_id_v),
                         api_hash=api_hash_v, workdir=workdir)
        await sync_mtproto_time(force=True)
        try:
            await asyncio.wait_for(app.connect(), timeout=25)
        except Exception as e:
            log.info("MTProto login connect fail: %s", str(e)[:150])
            try:
                await app.disconnect()
            except Exception:
                pass
            await sender.send("⚠️ Не удалось подключиться к MTProto. Попробуй через минуту.")
            return
        try:
            stored_uid = await app.storage.user_id()
        except Exception:
            stored_uid = None
        if stored_uid:
            if not existing_str:
                sess_str = None
                try:
                    sess_str = await app.export_session_string()
                except Exception as e:
                    log.info("MTProto export_session_string fail: %s", str(e)[:150])
                if sess_str:
                    await _store_mtproto_session(f"login_{user_id}", sess_str, user_id)
            try:
                await app.disconnect()
            except Exception:
                pass
            await sender.send(
                "✅ Сессия уже авторизована!\nНапиши `.history 3000` — старая "
                "переписка доступна."
            )
            return
        try:
            sent = await asyncio.wait_for(app.send_code(phone), timeout=25)
        except Exception as e:
            log.info("MTProto send_code fail: %s", str(e)[:150])
            try:
                await app.disconnect()
            except Exception:
                pass
            await sender.send(
                f"⚠️ Не удалось отправить код ({type(e).__name__}).\n"
                "Проверь номер в формате +79001234567 и попробуй ещё раз."
            )
            return
        pending_mtproto_login[user_id] = {
            "app": app, "phone": phone,
            "hash": sent.phone_code_hash, "ts": time.time(),
        }
        markup = _webapp_login_markup(user_id)
        web_hint = (
            "\n\n🌐 Если код не приходит в чат — открой Web App и войди там."
            if markup else ""
        )
        await sender.send(
            "📤 Код отправлен в **Telegram** (сообщение от Telegram, не SMS).\n\n"
            "Напиши: `.code <код>`\n"
            "Код действует ~2 минуты, попытка — 15 минут.\n\n"
            "⚠️ Если Telegram погасит код (ввод в чат блокируется) — "
            "войди локально: `python mtproto_login.py`."
            + web_hint,
            reply_markup=markup,
        )
        return

    if cmd in ("code", "код"):
        code = "".join(c for c in " ".join(args) if c.isdigit())
        if not code:
            await sender.send("⚠️ Пример: `.code 12345`")
            return
        pend = pending_mtproto_login.get(user_id)
        if not pend or time.time() - pend["ts"] > 900:
            pending_mtproto_login.pop(user_id, None)
            if pend:
                try:
                    await pend["app"].disconnect()
                except Exception:
                    pass
            await sender.send("⌛ Время вышло. Начни заново: `.login +номер`")
            return
        try:
            await asyncio.wait_for(
                pend["app"].sign_in(pend["phone"], pend["hash"], code), timeout=25
            )
        except Exception as e:
            msg = str(e) or type(e).__name__
            log.info("MTProto sign_in fail: %s", msg[:150])
            if "PHONE_CODE_EXPIRED" in msg:
                resent = False
                try:
                    sent2 = await asyncio.wait_for(
                        pend["app"].resend_code(pend["phone"], pend["hash"]),
                        timeout=20,
                    )
                    pend["hash"] = getattr(sent2, "phone_code_hash", pend["hash"])
                    pend["ts"] = time.time()
                    resent = True
                except Exception as e2:
                    log.info("MTProto resend_code fail: %s", str(e2)[:150])
                if resent:
                    await sender.send(
                        "♻️ Код истёк — отправил **новый** код в Telegram.\n"
                        "Введи: `.code <новый код>` (действует ~2 минуты)."
                    )
                else:
                    await sender.send(
                        "⌛ Код истёк, а переотправить не удалось."
                    )
                await sender.send(
                    "💡 Telegram блокирует вход кодом из чата. Надёжно — "
                    "`python mtproto_login.py` на компьютере с ботом."
                )
                return
            await sender.send(
                f"❌ Код не принят: {msg[:150]}\n\n"
                "Проверь код в сообщении от Telegram и повтори `.code <код>` "
                "(если прошло больше 2 минут — сначала `.login` заново).\n\n"
                "💡 Если Telegram гасит код при вводе в чат — войди локально: "
                "`python mtproto_login.py`."
            )
            return
        pending_mtproto_login.pop(user_id, None)
        sess_str = None
        try:
            sess_str = await pend["app"].export_session_string()
        except Exception as e:
            log.info("MTProto export_session_string fail: %s", str(e)[:150])
        try:
            await pend["app"].disconnect()
        except Exception:
            pass
        if sess_str:
            await _store_mtproto_session(f"acc_{user_id}", sess_str, user_id)
        await sender.send(
            "✅ Вход выполнен! Сессия сохранена"
            + (" в базе данных" if sess_str and neondb.enabled() else "")
            + ".\n⏳ Проверяю чтение старой истории…"
        )
        chat_t = sender.chat_id
        if sender.conn_id is None:
            chat_t = get_last_chat(user_id) or chat_t
        test_msgs = await fetch_history_pyrogram(chat_t, 5, user_id)
        if test_msgs:
            await sender.send(
                f"✅ Работает! Прочитано {len(test_msgs)} старых сообщений.\n\n"
                "Напиши `.history 3000` — получишь статистику по всей переписке."
            )
        else:
            await sender.send(
                "✅ Авторизация прошла, но прочитать этот чат не удалось — "
                "возможно, аккаунт из сессии не участник чата.\n\n"
                "Проверь: `.history` (по накопленной ботом части)."
            )
        return

    # ---------- HISTORY (статистика чата + AI-анализ) ----------
    if cmd in ("history", "история", "stats", "стат"):
        raw_args = list(args)
        mode = None
        if raw_args:
            first_l = raw_args[0].lower()
            if first_l in history_ai.MODES:
                mode = first_l
                raw_args = raw_args[1:]
            elif first_l in ("ии", "нейро", "нейронка"):
                mode = "ai"
                raw_args = raw_args[1:]

        # Быстрые режимы без загрузки переписки
        if mode in ("stop", "cancel"):
            n = history_ai.cancel_user(user_id)
            await sender.send(
                "⏹ Останавливаю текущий анализ…" if n else "ℹ️ Активного анализа нет.",
                parse_mode=None,
            )
            return
        if mode == "help":
            await sender.send(history_ai.HistoryCommandHandler.help_text(), parse_mode=None)
            return

        # Лимит сообщений: число или all/все/0 (для ask/context не трогаем текст)
        limit = 1000
        hargs = list(raw_args)
        if mode not in ("ask", "context"):
            picked_limit = False
            for i, tok in enumerate(hargs):
                tl = tok.lower()
                if not picked_limit and tl in ("all", "все", "0"):
                    limit = 30000
                    hargs.pop(i)
                    picked_limit = True
                    break
                if not picked_limit and tl.lstrip("-").isdigit():
                    val = int(tl)
                    if mode in (None, "ai", "day", "week", "month", "export") and val < 50:
                        await sender.send(
                            "⚠️ `.history [50-30000]` или `.history all` — например `.history 30000`"
                        )
                        return
                    limit = max(50, min(30000, val))
                    hargs.pop(i)
                    picked_limit = True
                    break
            if mode is None and not picked_limit and hargs and hargs[0].lower() not in ("help",):
                # Неизвестный аргумент (например `.history abc`) — подсказка
                tok0 = hargs[0].lower()
                if tok0 not in history_ai.MODES:
                    await sender.send(
                        "⚠️ `.history [50-30000]` или `.history all` — например `.history 30000`\n"
                        "Новые режимы: `.history help`",
                        parse_mode=None,
                    )
                    return
        elif mode == "context" and hargs:
            pass

        chat_id = sender.chat_id
        if sender.conn_id is None:
            # В личке бота — берём последний активный бизнес-чат владельца
            last = get_last_chat(user_id)
            if last is None:
                if mode == "clear":
                    n = history_ai.AnalysisStore(DB_PATH).clear_chat_cache(chat_id)
                    await sender.send(f"🧹 Кэш анализа очищен: {n} записей.", parse_mode=None)
                    return
                await sender.send(
                "📭 Истории пока нет.\n\n"
                "Бот накапливает переписку в подключённых бизнес-чатах. "
                "Напиши `.history` прямо в нужном чате — и статистика будет по нему.\n"
                "Для СТАРОЙ переписки: `.mtproto <api_id> <api_hash>`."
                )
                return
            chat_id = last

        if mode == "clear":
            n = history_ai.AnalysisStore(DB_PATH).clear_chat_cache(chat_id)
            await sender.send(f"🧹 Кэш анализа очищен: {n} записей. Следующий запуск пересчитает всё заново.",
                              parse_mode=None)
            return

        status = await sender.send(f"⏳ Загружаю до {limit} сообщений…")

        info: dict = {}
        msgs = await fetch_history_pyrogram(chat_id, limit, user_id, info=info)
        source = "mtproto" if msgs else "db"
        if not msgs:
            msgs = get_history_messages(chat_id, limit)
        if not msgs:
            await sender.edit(
                status.message_id,
                "📭 История пуста.\n\n"
                "• Напиши `.history` после переписки — бот уже накапливает сообщения.\n"
                "• Для СТАРОЙ переписки введи ключи: `.mtproto <api_id> <api_hash>`\n"
                "  (my.telegram.org → API development tools).",
                parse_mode=None,
            )
            return

        try:
            await sender.delete(status.message_id)
        except Exception:
            pass

        # Помечаем удалённые и в MTProto-выборке (ID совпадают с БД)
        del_ids = get_deleted_ids(chat_id)
        if del_ids:
            for m in msgs:
                if m.get("message_id") in del_ids:
                    m["deleted"] = 1

        # Все AI-режимы (.history ai/verdict/ask/...): новый модульный движок
        if mode is not None:
            if mode == "ai":
                # Совместимость со старым `.history ai`: флаги + итог ИИ
                report = build_history_stats(msgs, user_id, source=source, meta=info,
                                             include_flags=False)
                await _send_report(sender, report)
                await _history_ai(sender, msgs, user_id, source)
            handler = _make_history_ai_handler(sender, user_id, chat_id, msgs, source, info)
            await handler.handle(mode, hargs, msgs, source=source, meta=info)
            return

        # Обычный .history: статистика (с графиками и флагами) + AI-часть
        report = build_history_stats(msgs, user_id, source=source, meta=info,
                                     include_flags=True)
        await _send_report(sender, report)
        handler = _make_history_ai_handler(sender, user_id, chat_id, msgs, source, info)
        await handler.handle("full", [], msgs, source=source, meta=info)
        return

    # ---------- INSTANT (мгновенный автоответ в ЛС) ----------
    if cmd in ("instant", "instantreply", "мгновенный"):
        if args and args[0].lower() in ("on", "вкл", "1"):
            response = " ".join(args[1:]) if len(args) > 1 else None
            set_instant_reply(user_id, True, response)
            inst = get_instant_reply(user_id)
            await sender.send(
                "⚡ Мгновенный автоответ ВКЛЮЧЁН\n"
                f"💬 Ответ: {inst['response']}\n\n"
                "Теперь на каждое входящее сообщение в ЛС сразу придёт ответ "
                "от твоего имени — даже если сам не отвечаешь.\n"
                "⚡ `.instant set <текст>` — свой текст (можно `{name}` для имени)"
            )
            return
        if args and args[0].lower() in ("off", "выкл", "0"):
            set_instant_reply(user_id, False)
            await sender.send("❌ Мгновенный автоответ выключен")
            return
        if args and args[0].lower() == "set":
            if len(args) < 2:
                await sender.send("⚠️ `.instant set <текст ответа>`")
                return
            response_text = " ".join(args[1:])
            active = get_instant_reply(user_id)
            set_instant_reply(user_id, bool(active and active["is_active"]), response_text)
            await sender.send(f"✅ Ответ задан: {response_text}")
            return
        inst = get_instant_reply(user_id)
        if not inst:
            await sender.send(
                "⚡ *Мгновенный автоответ*\n\n"
                "Отвечает сразу на каждое сообщение в ЛС от твоего имени.\n\n"
                "`.instant on` — включить (дефолтный текст)\n"
                "`.instant on <текст>` — включить со своим текстом\n"
                "`.instant set <текст>` — сменить текст\n"
                "`.instant off` — выключить"
            )
            return
        state = "включён ✅" if inst["is_active"] else "выключен ❌"
        await sender.send(
            f"⚡ Мгновенный автоответ: {state}\n💬 Ответ: {inst['response']}"
        )
        return

    # ---------- JOKE (шутка) ----------
    if cmd in ("joke", "анекдот"):
        status_msg = await sender.send("😂 *Ищу шутку...*")
        joke_text = None
        for attempt in range(2):
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        "https://v2.jokeapi.dev/joke/Programming,Miscellaneous?lang=ru",
                        timeout=aiohttp.ClientTimeout(total=20),
                    ) as resp:
                        if resp.status == 200:
                            d = await resp.json()
                            if d.get("type") == "single":
                                joke_text = d.get("joke", "")
                            elif d.get("type") == "twopart":
                                joke_text = f"{d.get('setup', '')}\n\n{d.get('delivery', '')}"
                            break
            except Exception:
                pass
            await asyncio.sleep(1)
        if not joke_text:
            local_jokes = [
                "— Почему программисты путают Хэллоуин и Рождество?\n— Потому что Oct 31 = Dec 25.",
                "— Сколько программистов нужно, чтобы вкрутить лампочку?\n— Ни одного, это аппаратная проблема.",
                "— Что сказал 0 числу 8?\n— Классный пояс!",
                "— Какой язык программирования любят пираты?\n— Р!",
                "— Почему Java-разработчики путают Рождество и Хэллоуин?\n— Потому что Oct 31 = Dec 25.",
            ]
            joke_text = random.choice(local_jokes)
        update_fun_stats(user_id, "jokes_sent")
        await sender.edit(status_msg.message_id, f"😂 *Шутка:*\n\n{joke_text}")
        return

    # ---------- CURRENCY rates (курс ЦБ) ----------
    if cmd == "weather2":
        await sender.send("Используй `.weather <город>`")
        return

    # ---------- FUN ----------
    if cmd == "choose":
        if not args:
            await sender.send("⚠️ `.choose вариант1 | вариант2`")
            return
        choices = " ".join(args).split("|")
        if len(choices) < 2:
            await sender.send("⚠️ Раздели варианты через `|`")
            return
        await sender.send(f"🎲 Я выбираю: *{random.choice(choices).strip()}*")
        return

    if cmd == "spam":
        if not args:
            await sender.send("⚠️ `.spam <текст> [кол-во]`")
            return
        text = " ".join(args)
        count = 5
        if len(args) > 1 and args[-1].isdigit():
            count = min(int(args[-1]), 15)
            text = " ".join(args[:-1])
        for i in range(count):
            await sender.send(f"{i + 1}. {text}")
            await asyncio.sleep(0.15)
        return

    if cmd == "typing":
        if not args:
            await sender.send("⚠️ `.typing <текст>`")
            return
        await sender.send("⌨️ Набираю...")
        await asyncio.sleep(0.8)
        await sender.send("⌨️ " + " ".join(args))
        return

    if cmd == "trol":
        cfg = get_feature_settings(user_id, "trol", TROL_DEFAULTS)
        sub = args[0].lower() if args else ""

        def trol_panel() -> str:
            c2 = get_feature_settings(user_id, "trol", TROL_DEFAULTS)
            return (
                "😈 *TROL — настройки ИИ-тролля*\n"
                + "-" * 28 + "\n"
                f"Жёсткость: {c2.get('harshness', 4)}/5\n"
                f"Маты: {'разрешены' if c2.get('mat') else 'запрещены'}\n"
                f"Диалог-тролль: {'включён ✅' if c2.get('enabled') else 'выключен ❌'}\n"
                f"Шанс ответить на входящее: {c2.get('chance', 100)}%\n\n"
                "`.trol on` / `.trol off` — сам отвечает и троллит в диалоге (личные Business-чаты)\n"
                "`.trol chance 100` — как часто отвечать на входящие (%)\n"
                "`.trol ai <текст>` — ответить/обозвать в ответ (или ответом на сообщение)\n"
                "`.trol <текст>` — печатать текст по словам\n"
                "`.trol harshness 1-5` — жёсткость (1 мягко … 5 очень жёстко)\n"
                "`.trol mat on|off` — с матами или без"
            )

        if not args:
            await sender.send(trol_panel())
            return
        if sub in ("on", "off", "вкл", "выкл", "dialog", "диалог", "режим"):
            if sub in ("dialog", "диалог", "режим"):
                v = _bool_arg(args[1]) if len(args) >= 2 else None
            else:
                v = _bool_arg(sub)
            if v is None:
                await sender.send("⚠️ `.trol on` / `.trol off`")
                return
            save_feature_settings(user_id, "trol", TROL_DEFAULTS, enabled=v)
            await sender.send(
                ("✅ Тролль-диалог включён. Буду сам отвечать и троллить собеседника в личных Business-чатах."
                 if v else "❌ Тролль-диалог выключен.")
                + "\n\n" + trol_panel()
            )
            return
        if sub in ("chance", "шанс", "частота") and len(args) >= 2 and args[1].isdigit():
            v = max(0, min(100, int(args[1])))
            save_feature_settings(user_id, "trol", TROL_DEFAULTS, chance=v)
            await sender.send(f"✅ Шанс ответить на входящее: {v}%\n\n" + trol_panel())
            return
        if sub in ("harshness", "жесткость", "жёсткость", "level", "жёсткость") and len(args) >= 2 and args[1].isdigit():
            v = max(1, min(5, int(args[1])))
            save_feature_settings(user_id, "trol", TROL_DEFAULTS, harshness=v)
            await sender.send(f"✅ Жёсткость: {v}/5\n\n" + trol_panel())
            return
        if sub in ("mat", "маты", "мат") and len(args) >= 2:
            v = _bool_arg(args[1])
            if v is None:
                await sender.send("⚠️ `.trol mat on|off`")
                return
            save_feature_settings(user_id, "trol", TROL_DEFAULTS, mat=v)
            await sender.send(f"✅ Маты: {'разрешены' if v else 'запрещены'}\n\n" + trol_panel())
            return
        if sub == "ai":
            rest = " ".join(args[1:]).strip()
            target_name = "собеседник"
            target_text = ""
            reply = message.reply_to_message
            if reply:
                ru = getattr(reply, "from_user", None)
                if ru:
                    target_name = ru.first_name or ru.username or str(ru.id)
                target_text = reply.text or reply.caption or ""
            if rest:
                target_text = (target_text + " " + rest).strip()
            if not target_text:
                await sender.send("⚠️ Ответь на сообщение или напиши: `.trol ai <текст>`")
                return
            st = await sender.send("😈 *Придумываю ответку…*")
            answer, err = await ai_trol_roast(
                target_name, target_text, int(cfg.get("harshness", 4)), bool(cfg.get("mat", True))
            )
            if answer:
                try:
                    await sender.edit(st.message_id, answer, parse_mode=None)
                except TelegramAPIError:
                    await sender.send(answer, parse_mode=None)
            else:
                try:
                    await sender.edit(st.message_id, f"❌ ИИ недоступен.\n{err}")
                except TelegramAPIError:
                    await sender.send(f"❌ ИИ недоступен.\n{err}")
            return
        words = " ".join(args).split()
        for i in range(len(words)):
            await sender.send(" ".join(words[: i + 1]))
            await asyncio.sleep(0.2)
        return

    if cmd == "troll":
        target = get_target(message)
        for _ in range(3):
            await sender.send(f"{target.first_name}: {random.choice(TROLLS)}")
            await asyncio.sleep(0.3)
        return

    if cmd in ("holiday", "поздравление", "праздник"):
        cfg = get_feature_settings(user_id, "holiday", HOLIDAY_DEFAULTS)
        sub = args[0].lower() if args else ""

        def holiday_panel() -> str:
            c2 = get_feature_settings(user_id, "holiday", HOLIDAY_DEFAULTS)
            return (
                "🎉 *HOLIDAY — поздравления от ИИ*\n"
                + "-" * 28 + "\n"
                f"Тон: {c2.get('tone', 'тёплый')}\n"
                f"Слов: ~{c2.get('words', 50)}\n"
                f"Опечатки: {'да' if c2.get('typos') else 'нет'}\n"
                f"Эмодзи: {'да' if c2.get('emoji') else 'нет'}\n\n"
                "`.holiday <праздник>` — придумать поздравление\n"
                "`.holiday <праздник> | кому` — указать получателя\n"
                "`.holiday tone тёплый|смешной|официальный|романтичный|дружеский|торжественный`\n"
                "`.holiday words 60` — примерно слов (10–400)\n"
                "`.holiday typos on|off` — добавить опечатки\n"
                "`.holiday emoji on|off` — эмодзи"
            )

        if not args or sub in ("set", "настройки", "settings"):
            if sub in ("set", "настройки", "settings") and len(args) >= 3:
                key = args[1].lower()
                val = " ".join(args[2:])
                if key in ("tone", "тон"):
                    if val.lower() not in HOLIDAY_TONES:
                        await sender.send("⚠️ Тон: " + ", ".join(HOLIDAY_TONES))
                        return
                    save_feature_settings(user_id, "holiday", HOLIDAY_DEFAULTS, tone=val.lower())
                elif key in ("words", "слов", "слова"):
                    if not val.isdigit():
                        await sender.send("⚠️ `.holiday words 60`")
                        return
                    save_feature_settings(user_id, "holiday", HOLIDAY_DEFAULTS,
                                          words=max(10, min(400, int(val))))
                elif key in ("typos", "опечатки"):
                    v = _bool_arg(val)
                    if v is None:
                        await sender.send("⚠️ `.holiday typos on|off`")
                        return
                    save_feature_settings(user_id, "holiday", HOLIDAY_DEFAULTS, typos=v)
                elif key in ("emoji", "эмодзи"):
                    v = _bool_arg(val)
                    if v is None:
                        await sender.send("⚠️ `.holiday emoji on|off`")
                        return
                    save_feature_settings(user_id, "holiday", HOLIDAY_DEFAULTS, emoji=v)
                else:
                    await sender.send("⚠️ Неизвестная настройка. Напиши `.holiday`")
                    return
                await sender.send("✅ Сохранено.\n\n" + holiday_panel())
                return
            await sender.send(holiday_panel())
            return
        if sub in ("tone", "тон") and len(args) >= 2:
            val = " ".join(args[1:]).lower()
            if val not in HOLIDAY_TONES:
                await sender.send("⚠️ Тон: " + ", ".join(HOLIDAY_TONES))
                return
            save_feature_settings(user_id, "holiday", HOLIDAY_DEFAULTS, tone=val)
            await sender.send(f"✅ Тон: {val}\n\n" + holiday_panel())
            return
        if sub in ("words", "слов", "слова") and len(args) >= 2 and args[1].isdigit():
            v = max(10, min(400, int(args[1])))
            save_feature_settings(user_id, "holiday", HOLIDAY_DEFAULTS, words=v)
            await sender.send(f"✅ Слов: ~{v}\n\n" + holiday_panel())
            return
        if sub in ("typos", "опечатки") and len(args) >= 2:
            v = _bool_arg(args[1])
            if v is None:
                await sender.send("⚠️ `.holiday typos on|off`")
                return
            save_feature_settings(user_id, "holiday", HOLIDAY_DEFAULTS, typos=v)
            await sender.send(f"✅ Опечатки: {'да' if v else 'нет'}\n\n" + holiday_panel())
            return
        if sub in ("emoji", "эмодзи") and len(args) >= 2:
            v = _bool_arg(args[1])
            if v is None:
                await sender.send("⚠️ `.holiday emoji on|off`")
                return
            save_feature_settings(user_id, "holiday", HOLIDAY_DEFAULTS, emoji=v)
            await sender.send(f"✅ Эмодзи: {'да' if v else 'нет'}\n\n" + holiday_panel())
            return
        raw_args = " ".join(args).strip()
        if "|" in raw_args:
            holiday, recipient = [x.strip() for x in raw_args.split("|", 1)]
        else:
            holiday, recipient = raw_args, ""
        if not holiday:
            await sender.send("⚠️ `.holiday <праздник> | кому`")
            return
        st = await sender.send("🎉 *Придумываю поздравление…*")
        answer, err = await ai_holiday_greeting(
            holiday, recipient, str(cfg.get("tone", "тёплый")),
            int(cfg.get("words", 50)), bool(cfg.get("typos")), bool(cfg.get("emoji", True))
        )
        if answer:
            try:
                await sender.edit(st.message_id, answer, parse_mode=None)
            except TelegramAPIError:
                await sender.send(answer, parse_mode=None)
        else:
            try:
                await sender.edit(st.message_id, f"❌ ИИ недоступен.\n{err}")
            except TelegramAPIError:
                await sender.send(f"❌ ИИ недоступен.\n{err}")
        return

    if cmd == "compliment":
        target = get_target(message)
        await sender.send(f"{target.first_name}, {random.choice(COMPLIMENTS)}")
        return

    if cmd == "nk":
        await sender.send(f"{random.choice(NEKOS)} Ня!")
        return

    if cmd == "gifts":
        target = get_target(message)
        gifts = random.sample(
            ["Стикерпак", "Премиум", "Аватарка", "Эмодзи-пак", "Бэкграунд", "Реакции"], 3
        )
        await sender.send(
            f"🎁 *Подарки {target.first_name}*\n\n" + "\n".join(f"🎁 {g}" for g in gifts)
        )
        return

    if cmd == "short":
        text = await need_reply_text()
        if not text:
            return
        words = text.split()
        if len(words) <= 5:
            await sender.send("⚠️ Слишком коротко")
            return
        await sender.send(f"📝 *Кратко:* {' '.join(words[:7])}...")
        return

    if cmd == "reply":
        if not message.reply_to_message:
            await sender.send("❌ Ответь на сообщение")
            return
        orig = message.reply_to_message.text or "(без текста)"
        await sender.send(f"💬 Ответ на: {orig[:80]}")
        return

    if cmd == "meme":
        await sender.animation(random.choice(MEMES), caption="🎉 Мем!")
        return

    # ---------- MEDIA ----------
    if cmd == "lq":
        if not message.reply_to_message or not message.reply_to_message.photo:
            await sender.send("❌ Ответь на фото")
            return
        level = 1
        if args and args[0].isdigit():
            level = min(int(args[0]), 3)
        photo = message.reply_to_message.photo[-1]
        file = await photo.get_file()
        img_data = await file.download_as_bytearray()
        img = Image.open(BytesIO(img_data)).convert("RGB")
        factor = level * 2
        img = img.resize(
            (max(1, img.width // factor), max(1, img.height // factor)), Image.Resampling.LANCZOS
        )
        img = img.resize((img.width * factor, img.height * factor), Image.Resampling.NEAREST)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=max(1, 20 - level * 5))
        buf.seek(0)
        await sender.photo(buf, caption=f"🐶 Шакалил! (ур. {level})")
        return

    if cmd == "ench":
        if not message.reply_to_message or not message.reply_to_message.photo:
            await sender.send("❌ Ответь на фото")
            return
        photo = message.reply_to_message.photo[-1]
        file = await photo.get_file()
        img_data = await file.download_as_bytearray()
        img = Image.open(BytesIO(img_data)).convert("RGB")
        img = ImageEnhance.Contrast(img).enhance(1.3)
        img = ImageEnhance.Color(img).enhance(1.2)
        img = ImageEnhance.Sharpness(img).enhance(1.5)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=95)
        buf.seek(0)
        await sender.photo(buf, caption="✨ Улучшено!")
        return

    # ---------- UNKNOWN ----------
    await sender.send(f"❌ Неизвестная команда: `.{cmd}`\n💡 Список: `.help`")


# ============================================================
# AI — мультипровайдер (бесплатные облачные API + фоллбэки)
# ============================================================

AI_SYSTEM = (
    "Ты — полезный ассистент. Отвечай кратко, по-русски, по делу. "
    "Без лишних вступлений."
)

# Ключи и адреса провайдеров, совместимых с OpenAI Chat Completions.
# Порядок = порядок опроса. Нет ключей — провайдер пропускается.
# Модели: перечисляются через запятую в .env; если не заданы — бот спросит
# список моделей у провайдера (GET /models) и возьмёт первые рабочие.
def _split_env(*values: str) -> list[str]:
    out: list[str] = []
    for value in values:
        for part in (value or "").split(","):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return out


def _env_keys(*names: str) -> list[str]:
    return [k for k in (os.getenv(n, "").strip() for n in names) if k]


def _provider(name: str, base_env: str, base_default: str,
              key_names: tuple[str, ...], models_env: tuple[str, ...] = (),
              prefer_free: bool = False, key: str = "") -> dict:
    base = (os.getenv(base_env, base_default) or "").strip().rstrip("/")
    models: list[str] = []
    for env_name in models_env:
        models = _split_env(*models, os.getenv(env_name, ""))
    return {"key": key or name.lower(), "name": name, "base": base,
            "keys": _env_keys(*key_names), "models": models,
            "prefer_free": prefer_free}


OPENAI_COMPAT_PROVIDERS = [
    _provider("Groq", "GROQ_BASE_URL", "https://api.groq.com/openai/v1",
              ("GROQ_API_KEY", "GROQ_API_KEY_2"),
              ("GROQ_MODEL", "GROQ_MODEL_FALLBACK"), key="groq"),
    _provider("TokenRouter (DeepSeek/GLM)", "TOKENROUTER_BASE_URL",
              "https://api.tokenrouter.com/v1", ("TOKENROUTER_API_KEY",),
              ("TOKENROUTER_MODELS",), key="tokenrouter"),
    _provider("OpenRouter", "OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1",
              ("OPENROUTER_API_KEY", "OPENROUTER_API_KEY_2"),
              ("OPENROUTER_MODEL", "OPENROUTER_MODEL_FALLBACK"), key="openrouter"),
    _provider("Requesty", "REQUESTY_BASE_URL", "https://router.requesty.ai/v1",
              ("REQUESTY_API_KEY",), ("REQUESTY_MODEL",), key="requesty"),
    _provider("SambaNova", "SAMBANOVA_BASE_URL", "https://api.sambanova.ai/v1",
              ("SAMBANOVA_API_KEY",), ("SAMBANOVA_MODEL",), key="sambanova"),
    _provider("ElisArt (DeepSeek)", "ELISART_BASE_URL", "https://api.elisart.ru/v1",
              ("ELISART_API_KEY",), ("ELISART_MODEL",), key="elisart"),
    _provider("InferX", "INFERX_BASE_URL", "", ("INFERX_API_KEY",),
              ("INFERX_MODEL",), key="inferx"),
    _provider("Cohara", "COHARA_BASE_URL", "", ("COHARA_API_KEY",),
              ("COHARA_MODEL",), key="cohara"),
    _provider("TokenHarbor", "TOKENHARBOR_BASE_URL", "https://tokenharbor.ai/v1",
              ("TOKENHARBOR_API_KEY",), ("TOKENHARBOR_MODEL",),
              prefer_free=True, key="tokenharbor"),
    _provider("Свой OpenAI-совместимый", "AI_BASE_URL", "", ("AI_API_KEY",),
              ("AI_MODEL",), key="custom"),
]

# Не-чат модели, которые не надо перебирать при авто-обнаружении
_MODEL_SKIP = ("whisper", "tts", "embed", "moderation", "dall-e", "image",
               "audio", "transcribe", "speech", "rerank", "ocr", "guard")
_MODEL_CACHE: dict[str, list[str]] = {}


async def _discover_models(base: str, key: str) -> list[str]:
    """Список моделей провайдера через GET /models (кэш на процесс)."""
    if base in _MODEL_CACHE:
        return _MODEL_CACHE[base]
    models: list[str] = []
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{base}/models",
                headers={"Authorization": f"Bearer {key}"},
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    for item in data.get("data") or []:
                        mid = str(item.get("id") or "").strip()
                        if mid and not any(bad in mid.lower() for bad in _MODEL_SKIP):
                            models.append(mid)
    except Exception as e:  # noqa: BLE001
        log.info("Список моделей %s недоступен: %s", base, e)
    _MODEL_CACHE[base] = models
    return models


async def _chat_once(base: str, key: str, model: str,
                     query: str, max_tokens: int | None = None,
                     temperature: float | None = None,
                     system: str | None = None) -> tuple[str | None, str, bool]:
    """Один запрос. Возвращает (ответ, ошибка, пробовать_ли_следующую_модель)."""
    payload = {
        "messages": [
            {"role": "system", "content": system or AI_SYSTEM},
            {"role": "user", "content": query},
        ],
        "temperature": 0.7 if temperature is None else temperature,
        "max_tokens": int(max_tokens or 900),
    }
    if model:
        payload["model"] = model
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{base}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {key}"},
                timeout=aiohttp.ClientTimeout(total=45),
            ) as resp:
                body = await resp.text()
                if resp.status == 200:
                    try:
                        data = json.loads(body)
                        text = data["choices"][0]["message"]["content"]
                    except (KeyError, IndexError, ValueError, TypeError):
                        return None, "непонятный ответ сервера", True
                    if isinstance(text, list):
                        text = "".join(
                            str(p.get("text", "")) for p in text if isinstance(p, dict)
                        )
                    if text and str(text).strip():
                        return str(text).strip(), "", True
                    return None, "пустой ответ модели", True
                if resp.status in (401, 403):
                    return None, f"ключ недействителен ({resp.status})", False
                if resp.status == 429:
                    return None, "лимит запросов (429)", True
                if resp.status == 402:
                    return None, "нужен оплаченный тариф (402)", True
                try:
                    msg = json.loads(body).get("error", {}).get("message", body)
                except Exception:  # noqa: BLE001
                    msg = body
                if resp.status in (400, 404, 422):
                    return None, f"модель {model or '?'} недоступна ({resp.status}): {str(msg)[:80]}", True
                return None, f"{resp.status}: {str(msg)[:100]}", True
    except asyncio.TimeoutError:
        return None, "таймаут", True
    except Exception as e:  # noqa: BLE001
        return None, str(e)[:120], True


async def _openai_compat(provider: dict, query: str,
                         max_models: int = 6,
                         only_model: str | None = None,
                         max_tokens: int | None = None,
                         temperature: float | None = None,
                         system: str | None = None) -> tuple[str | None, str]:
    """Запрос к OpenAI-совместимому API: перебирает ключи и модели."""
    base = provider.get("base", "")
    keys = provider.get("keys") or []
    if not keys or not base.startswith("http"):
        return None, ""
    if only_model:
        models = [only_model]
    else:
        models = list(provider.get("models") or [])
        if not models:
            models = await _discover_models(base, keys[0])
            if not models:
                return None, f"{provider['name']}: нет доступных моделей"
        if provider.get("prefer_free"):
            # Сначала бесплатные модели (:free / -free): у роутеров они бесплатны
            models.sort(key=lambda m: 0 if "free" in m.lower() else 1)
    errors: list[str] = []
    for key in keys:
        for model in models[:max_models]:
            text, err, try_next = await _chat_once(
                base, key, model, query,
                max_tokens=max_tokens, temperature=temperature, system=system,
            )
            if text:
                return text, ""
            if err:
                errors.append(f"{provider['name']}: {err}")
            if not try_next:
                break
    return None, (errors[-1] if errors else f"{provider['name']}: нет ответа")


async def _pollinations(query: str, max_tokens: int | None = None,
                        temperature: float | None = None,
                        system: str | None = None) -> tuple[str | None, str]:
    """Pollinations.ai — бесплатно и без ключа. Лимит: 1 ответ / 30 сек на IP,
    поэтому при 402 ждём и повторяем."""
    url = "https://text.pollinations.ai/openai"
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": query})
    payload = {"model": "openai", "messages": messages}
    if max_tokens:
        payload["max_tokens"] = int(max_tokens)
    if temperature is not None:
        payload["temperature"] = temperature
    for attempt in range(3):
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url, json=payload, timeout=aiohttp.ClientTimeout(total=50)
                ) as resp:
                    body = await resp.text()
                    if resp.status == 200:
                        data = json.loads(body)
                        text = data["choices"][0]["message"]["content"]
                        if text and text.strip():
                            return text.strip(), ""
                        return None, "Пустой ответ модели"
                    if resp.status == 402 and attempt < 2:
                        # FREE_LIMIT: ждём окно лимита и повторяем
                        await asyncio.sleep(31)
                        continue
                    return None, f"Pollinations ({resp.status}): {body[:150]}"
        except asyncio.TimeoutError:
            return None, "Pollinations: таймаут"
        except Exception as e:
            return None, f"Pollinations: {str(e)[:150]}"
    return None, "Pollinations: лимит исчерпан, попробуй позже"


async def _gemini(query: str, only_model: str | None = None,
                  max_tokens: int | None = None,
                  temperature: float | None = None,
                  system: str | None = None) -> tuple[str | None, str]:
    """Google Gemini — если доступен из региона. Перебирает ключи и модели."""
    if not GEMINI_KEYS:
        return None, ""
    last_error = "Неизвестная ошибка"
    sys_text = system or AI_SYSTEM
    prompt_text = f"{sys_text}\n\nВопрос: {query}" if not system else f"{sys_text}\n\n{query}"
    payload = {
        "contents": [{"parts": [{"text": prompt_text}]}],
        "generationConfig": {
            "temperature": 0.7 if temperature is None else temperature,
            "maxOutputTokens": int(max_tokens or 800),
            "topP": 0.95,
        },
    }
    models = [only_model] if only_model else GEMINI_MODELS
    for api_key in GEMINI_KEYS:
        for api_version in ("v1", "v1beta"):
            for model in models:
                url = (
                f"https://generativelanguage.googleapis.com/{api_version}/models/"
                f"{model}:generateContent?key={api_key}"
            )
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.post(
                        url, json=payload, timeout=aiohttp.ClientTimeout(total=45)
                    ) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            try:
                                text = data["candidates"][0]["content"]["parts"][0]["text"]
                            except (KeyError, IndexError):
                                last_error = "Пустой ответ от модели"
                                continue
                            if text.strip():
                                return text.strip(), ""
                            last_error = "Модель вернула пустой ответ"
                        else:
                            body = await resp.text()
                            try:
                                msg = json.loads(body).get("error", {}).get("message", body)
                            except Exception:
                                msg = body
                            last_error = f"{model}: {str(msg)[:150]}"
                            if resp.status not in (400, 404, 429, 503):
                                # регион/доступ — дальше не пробуем эту модель
                                continue
            except asyncio.TimeoutError:
                last_error = f"{model}: таймаут"
            except Exception as e:
                last_error = f"{model}: {str(e)[:150]}"
    return None, last_error


# ============================================================
# AI CHAIN — настраиваемый порядок моделей для всех AI-задач
# ============================================================

def _ai_provider_all() -> list[dict]:
    """Все провайдеры с ключами (ключи = provider.key)."""
    return [{"key": "gemini", "name": "Google Gemini"}] + [
        {"key": p["key"], "name": p["name"]} for p in OPENAI_COMPAT_PROVIDERS
    ] + [{"key": "pollinations", "name": "Pollinations.ai (без ключа)"}]


def ai_provider_by_key(key: str) -> dict | None:
    for p in OPENAI_COMPAT_PROVIDERS:
        if p["key"] == key:
            return p
    return None


def ai_provider_available(key: str) -> bool:
    if key == "gemini":
        return bool(GEMINI_KEYS)
    if key == "pollinations":
        return True
    p = ai_provider_by_key(key)
    return bool(p and p["keys"] and (p["base"] or "").startswith("http"))


def default_ai_chain() -> list[dict]:
    """Лучший порядок по умолчанию: Gemini (лучше всех держит русский),
    затем OpenAI-совместимые с ключами, в конце Pollinations (без ключа)."""
    chain: list[dict] = []
    if GEMINI_KEYS:
        for m in GEMINI_MODELS:
            chain.append({"provider": "gemini", "model": m})
    for p in OPENAI_COMPAT_PROVIDERS:
        if not p["keys"] or not (p["base"] or "").startswith("http"):
            continue
        models = list(p.get("models") or [])
        if models:
            for m in models:
                chain.append({"provider": p["key"], "model": m})
        else:
            chain.append({"provider": p["key"], "model": ""})
    chain.append({"provider": "pollinations", "model": "openai"})
    return chain


def get_ai_chain() -> list[dict]:
    """Текущий порядок: сохранённый пользователем или лучший по умолчанию."""
    with db() as c:
        row = c.execute("SELECT chain FROM ai_chain WHERE id = 1").fetchone()
    if row and row["chain"]:
        try:
            data = json.loads(row["chain"])
            if isinstance(data, list):
                valid = [
                    {"provider": str(x.get("provider", "")).strip(),
                     "model": str(x.get("model", "") or "").strip()}
                    for x in data
                    if isinstance(x, dict) and str(x.get("provider", "")).strip()
                ]
                if valid:
                    return valid
        except Exception:
            pass
    return default_ai_chain()


def save_ai_chain(chain: list[dict]):
    with db() as c:
        c.execute(
            "REPLACE INTO ai_chain (id, chain, updated_at) VALUES (1, ?, CURRENT_TIMESTAMP)",
            (json.dumps(chain, ensure_ascii=False),),
        )


def reset_ai_chain():
    with db() as c:
        c.execute("DELETE FROM ai_chain WHERE id = 1")


def parse_ai_chain(text: str) -> tuple[list[dict], str]:
    """Разбор строки вида `gemini:gemini-3.5-flash, groq, pollinations`.
    Возвращает (цепочка, ошибка)."""
    parts = [p for p in re.split(r"[,\s]+", (text or "").strip()) if p]
    if not parts:
        return [], "пустой список"
    known = {x["key"] for x in _ai_provider_all()}
    chain: list[dict] = []
    for part in parts:
        if ":" in part:
            key, model = part.split(":", 1)
        else:
            key, model = part, ""
        key = key.strip().lower()
        model = model.strip()
        if key not in known:
            return [], f"неизвестный провайдер «{key}» (доступно: {', '.join(sorted(known))})"
        chain.append({"provider": key, "model": model})
    return chain, ""


def ai_chain_entry_text(step: dict) -> str:
    key = step.get("provider", "")
    model = step.get("model") or ""
    return f"{key}:{model}" if model else key


def ai_chain_report() -> str:
    chain = get_ai_chain()
    lines = ["🧠 *ПОРЯДОК МОДЕЛЕЙ ДЛЯ ВСЕХ AI-ЗАДАЧ*", "-" * 28]
    for i, step in enumerate(chain, 1):
        key = step.get("provider", "")
        model = step.get("model") or "авто"
        ok = "✅" if ai_provider_available(key) else "⚪"
        lines.append(f"{i}. {ok} `{key}` · `{model}`")
    lines += [
        "",
        "⚙️ `.aimodels set gemini:gemini-3.5-flash, groq, pollinations` — задать свой порядок",
        "🧹 `.aimodels add groq:llama-3.3-70b-versatile 2` — вставить позицию 2",
        "⬆️⬇️ `.aimodels up 2` / `.aimodels down 1` — сдвинуть",
        "🗑 `.aimodels del 2` — убрать",
        "⭐ `.aimodels best` — вернуть лучший порядок по умолчанию",
        "Провайдеры: " + ", ".join(f"{x['key']}" for x in _ai_provider_all()),
        "⚪ = нет ключа/адреса, сейчас пропускается",
    ]
    return "\n".join(lines)


async def _ai_chain_step(step: dict, query: str, max_tokens: int | None = None,
                        temperature: float | None = None,
                        system: str | None = None) -> tuple[str | None, str]:
    key = (step.get("provider") or "").strip()
    model = (step.get("model") or "").strip()
    if key == "gemini":
        return await _gemini(query, only_model=model or None, max_tokens=max_tokens,
                             temperature=temperature, system=system)
    if key == "pollinations":
        return await _pollinations(query, max_tokens=max_tokens,
                                   temperature=temperature, system=system)
    p = ai_provider_by_key(key)
    if not p:
        return None, f"неизвестный провайдер {key}"
    return await _openai_compat(p, query, only_model=model or None,
                                max_tokens=max_tokens, temperature=temperature,
                                system=system)


async def ai_ask(query: str, prefer_quality: bool = False,
                 max_tokens: int | None = None,
                 temperature: float | None = None,
                 system: str | None = None) -> tuple[str | None, str]:
    """Возвращает (ответ, ошибка). Идёт по настроенному порядку моделей
    (.aimodels), пока одна не ответит. Порядок один для всех AI-задач."""
    del prefer_quality  # порядок теперь задаёт цепочка .aimodels
    errors: list[str] = []
    for step in get_ai_chain():
        key = (step.get("provider") or "").strip()
        if not key or not ai_provider_available(key):
            continue
        answer, err = await _ai_chain_step(step, query, max_tokens=max_tokens,
                                           temperature=temperature, system=system)
        if answer:
            return answer, ""
        if err:
            errors.append(f"{key}: {err}")
    return None, "; ".join(errors[:3]) or "Все AI-провайдеры недоступны"


# ============================================================
# AI HEALTH — живая проверка каждого провайдера (для `.ai`)
# ============================================================

async def _probe_openai(provider: dict) -> tuple[str, bool, str]:
    """Проверка OpenAI-совместимого провайдера живым запросом."""
    if not (provider.get("base") or "").startswith("http"):
        return provider["name"], False, "не задан base URL (см. .env)"
    started = time.monotonic()
    answer, err = await _openai_compat(provider, "Ответь одним словом: ок", max_models=2)
    ms = int((time.monotonic() - started) * 1000)
    if answer:
        return provider["name"], True, f"{ms} мс"
    return provider["name"], False, (err or "нет ответа")[:120]


async def _probe_gemini() -> tuple[str, bool, str]:
    if not GEMINI_KEYS:
        return "Google Gemini", False, "ключ не задан"
    started = time.monotonic()
    try:
        answer, err = await asyncio.wait_for(_gemini("Ответь одним словом: ок"), 40)
    except asyncio.TimeoutError:
        return "Google Gemini", False, "таймаут (40 с)"
    ms = int((time.monotonic() - started) * 1000)
    if answer:
        return "Google Gemini", True, f"{ms} мс"
    return "Google Gemini", False, (err or "нет ответа")[:120]


async def _probe_pollinations() -> tuple[str, bool, str]:
    started = time.monotonic()
    try:
        answer, err = await asyncio.wait_for(_pollinations("Ответь одним словом: ок"), 30)
    except asyncio.TimeoutError:
        return "Pollinations.ai", False, "лимит/таймаут (30 с)"
    ms = int((time.monotonic() - started) * 1000)
    if answer:
        return "Pollinations.ai", True, f"{ms} мс"
    return "Pollinations.ai", False, (err or "нет ответа")[:120]


async def ai_health() -> tuple[list[tuple[str, bool, str]], list[str]]:
    """Проверяет все провайдеры живыми запросами (параллельно).
    Возвращает список результатов и список провайдеров без ключа."""
    tasks = [_probe_openai(p) for p in OPENAI_COMPAT_PROVIDERS if p["keys"]]
    tasks.append(_probe_gemini())
    tasks.append(_probe_pollinations())
    raw = await asyncio.gather(*tasks, return_exceptions=True)
    checked: list[tuple[str, bool, str]] = []
    for item in raw:
        if isinstance(item, BaseException):
            checked.append(("провайдер", False, str(item)[:120]))
        else:
            checked.append(item)
    unused = [p["name"] for p in OPENAI_COMPAT_PROVIDERS if not p["keys"]]
    return checked, unused


_CYR_RE = re.compile(r"[а-яёА-ЯЁ]")
_LAT_RE = re.compile(r"[A-Za-z]")


def _is_russian(text: str, threshold: float = 0.35) -> bool:
    t = text or ""
    cyr = len(_CYR_RE.findall(t))
    lat = len(_LAT_RE.findall(t))
    return cyr > 0 and cyr / max(1, cyr + lat) >= threshold


async def ai_ask_ru(query: str, prefer_quality: bool = True) -> tuple[str | None, str]:
    """ai_ask + гарантия русского ответа: при английском — повтор с жёстким
    требованием, иначе ошибка (вызывающий показывает локальный анализ)."""
    answer, err = await ai_ask(query, prefer_quality=prefer_quality)
    if answer and _is_russian(answer):
        return answer, ""
    hard = ("ВАЖНО: ответ должен быть ИСКЛЮЧИТЕЛЬНО на русском языке. "
            "Английский запрещён (кроме имён и дословных цитат).\n\n")
    answer2, err2 = await ai_ask(hard + query, prefer_quality=prefer_quality)
    if answer2 and _is_russian(answer2):
        return answer2, ""
    if answer or answer2:
        return None, "Модель отвечает не по-русски"
    return None, err2 or err or "Все AI-провайдеры недоступны"


# ============================================================
# HISTORY AI — адаптер к цепочке .aimodels
# ============================================================

async def _history_ai_ask(prompt: str, **kwargs):
    """Адаптер: модули history_ai не знают о aiogram и провайдерах."""
    return await ai_ask(prompt, **kwargs)


def _history_ai_available() -> bool:
    try:
        return any(
            ai_provider_available(str(step.get("provider") or ""))
            for step in get_ai_chain()
        )
    except Exception:
        return False


def _history_ai_provider_label() -> str:
    try:
        steps = []
        for step in get_ai_chain()[:4]:
            prov = str(step.get("provider") or "")
            if prov and ai_provider_available(prov):
                steps.append(f"{prov}:{step.get('model') or 'auto'}")
        return "chain:" + (",".join(steps) if steps else "none")
    except Exception:
        return "chain:unknown"


def _make_history_ai_handler(sender, user_id: int, chat_id: int,
                             msgs: list[dict], source: str, meta: dict):
    client = history_ai.AIClient(
        _history_ai_ask,
        available_check=_history_ai_available,
        provider_label=_history_ai_provider_label(),
    )
    store = history_ai.AnalysisStore(DB_PATH)

    def _stats_text(ds):
        return build_history_stats(ds.msgs, user_id, source=source, meta=meta,
                                   include_flags=True)

    return history_ai.HistoryCommandHandler(
        sender, user_id, chat_id, client, store, stats_text_fn=_stats_text,
    )


# ============================================================
# FEATURES НА НЕЙРОСЕТИ: .trol ai / .holiday / .fullai
# ============================================================

TROL_DEFAULTS = {"harshness": 4, "mat": True, "enabled": False, "chance": 100}
HOLIDAY_DEFAULTS = {"tone": "тёплый", "words": 50, "typos": False, "emoji": True}
HOLIDAY_TONES = ("тёплый", "смешной", "официальный", "романтичный", "дружеский", "торжественный")
FULLAI_DEFAULTS = {
    "enabled": False,
    "ask": True,
    "ask_chance": 40,
    "style": True,
    "emoji": True,
    "chance": 30,
    "interval": 90,
    "chat_id": 0,
    "history": 300,
    "last_proactive": "",
    "replacements": [["чё", "чо"], ["шо", "что"], ["ваще", "вообще"]],
    "questions": [],
    "recent_questions": [],
}
FULLAI_QUESTION_POOL = [
    "Как дела?", "Что нового?", "Как прошёл день?", "Чем занимаешься?",
    "Как настроение?", "Что интересного сегодня было?", "Как выходные?",
    "Как работа/учёба?", "Что думаешь об этом?", "А у тебя как?",
    "Как самочувствие?", "Какие планы на вечер?", "Что слушаешь сейчас?",
    "Где сейчас находишься?", "Как давно этим занимаешься?",
]


def _question_sentences(text: str) -> list[str]:
    """Предложения-вопросы из текста."""
    out: list[str] = []
    for part in re.split(r"(?<=[?!.])\s+|\n+", text or ""):
        p = part.strip()
        if p.endswith("?") and len(p) > 2:
            out.append(p[:160])
    return out


def apply_fullai_replacements(text: str, rules) -> str:
    """Заменяет запрещённые слова/фразы по правилам [[что, на что], ...].
    Пустая замена (или «-»/«удалить») — слово убирается."""
    if not text:
        return text
    clean: list[tuple[str, str]] = []
    for item in rules or []:
        if isinstance(item, (list, tuple)) and len(item) >= 1:
            src = str(item[0] or "").strip()
            dst = str(item[1] if len(item) > 1 else "").strip()
            if src:
                clean.append((src, dst))
    for src, dst in sorted(clean, key=lambda x: len(x[0]), reverse=True):
        remove = dst.lower() in ("", "-", "удалить", "del", "delete", "нет")
        pattern = re.compile(
            r"(?<![\wа-яёА-ЯЁ])" + re.escape(src) + r"(?![\wа-яёА-ЯЁ])",
            re.IGNORECASE,
        )

        def _repl(m, _dst=dst, _remove=remove):
            if _remove:
                return ""
            m0 = m.group(0)
            if m0[:1].isupper() and _dst:
                return _dst[:1].upper() + _dst[1:]
            return _dst

        text = pattern.sub(_repl, text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r",\s*,+", ",", text)
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)
    return text.strip()


def _bool_arg(value: str) -> bool | None:
    v = (value or "").strip().lower()
    if v in ("on", "1", "да", "вкл", "true", "yes", "включить"):
        return True
    if v in ("off", "0", "нет", "выкл", "false", "no", "выключить"):
        return False
    return None


async def ai_trol_roast(target_name: str, target_text: str,
                        harshness: int, mat: bool,
                        dialogue: str = "") -> tuple[str | None, str]:
    """ИИ-троллинг: жёстко унизить собеседника в ответ на его слова."""
    harshness = max(1, min(5, int(harshness)))
    level = {
        1: "мягко, с иронией и лёгкой подколкой",
        2: "колко, с сарказмом, но без грубости",
        3: "довольно жёстко и обидно",
        4: "очень жёстко, беспощадно, без пощады",
        5: "максимально жёстко, сокрушительно, как последний тролль в чате",
    }[harshness]
    mat_rule = (
        "Маты и грубые ругательства разрешены и уместны."
        if mat else
        "БЕЗ матов и грубых ругательств — только едкая ирония, сарказм и унижение словами."
    )
    context = ""
    if dialogue:
        context = "Переписка (последние сообщения):\n" + dialogue[:2500] + "\n\n"
    query = (
        "Ты — дерзкий тролль в интернет-переписке и сам ведёшь диалог. "
        "Отвечай собеседнику на его последнее сообщение: подкалывай, унижай и обзывай его в ответ. "
        "Не повторяй свои прошлые ответки.\n"
        f"Уровень жёсткости: {harshness}/5 — {level}.\n"
        f"{mat_rule}\n"
        f"Собеседник: {target_name or 'собеседник'}.\n"
        f"Его последнее сообщение: «{(target_text or '')[:600]}»\n\n"
        f"{context}"
        "Напиши одну короткую убийственную ответку (1–2 предложения). "
        "Только текст ответки, без пояснений и без кавычек. На русском языке."
    )
    return await ai_ask(query)


async def ai_trol_dialog(owner_id: int, chat_id: int, harshness: int, mat: bool,
                         target_name: str = "собеседник") -> tuple[str | None, str]:
    """Тролль сам отвечает в диалоге: берёт контекст переписки и троллит."""
    rows = get_history_messages(chat_id, 16) if chat_id else []
    lines: list[str] = []
    last_in = ""
    name = target_name
    for r in rows:
        txt = str(r.get("text") or "")[:300]
        if r.get("sender_id") == owner_id:
            who = "Я"
        else:
            who = r.get("sender_name") or target_name or "Собеседник"
            last_in = txt
            name = who
        lines.append(f"{who}: {txt}")
    return await ai_trol_roast(name, last_in, harshness, mat, dialogue="\n".join(lines))


async def ai_holiday_greeting(holiday: str, recipient: str, tone: str,
                              words: int, typos: bool,
                              emoji: bool) -> tuple[str | None, str]:
    """ИИ придумывает поздравление под праздник и настройки."""
    words = max(10, min(400, int(words)))
    typo_rule = (
        "Сделай 2–4 естественные опечатки и пропущенные запятые, "
        "как будто человек быстро писал с телефона."
        if typos else
        "Пиши без опечаток и грамматически правильно."
    )
    emoji_rule = "Добавь уместные эмодзи." if emoji else "Без эмодзи."
    query = (
        f"Придумай поздравление с событием: «{holiday}».\n"
        f"Кому: {recipient or 'другу'}.\n"
        f"Тон: {tone}.\n"
        f"Объём: примерно {words} слов.\n"
        f"{emoji_rule}\n{typo_rule}\n"
        "Верни только текст поздравления, без пояснений. На русском языке."
    )
    return await ai_ask(query)


# --- fullai: анализ стиля владельца и общение как он ---

def get_owner_history(owner_id: int, limit: int = 300) -> list[dict]:
    """Сообщения, написанные самим владельцем (во всех чатах)."""
    with db() as c:
        rows = c.execute(
            "SELECT chat_id, text, created_at FROM chat_history "
            "WHERE sender_id = ? AND deleted = 0 AND text NOT LIKE '.%' "
            "ORDER BY id DESC LIMIT ?",
            (owner_id, limit),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]


def get_last_owner_chat(owner_id: int) -> int | None:
    """Последний ЛС-чат владельца в бизнес-истории (chat_id > 0)."""
    with db() as c:
        row = c.execute(
            "SELECT chat_id FROM chat_history WHERE owner_id = ? AND chat_id > 0 "
            "ORDER BY id DESC LIMIT 1",
            (owner_id,),
        ).fetchone()
        return row["chat_id"] if row else None


def get_fullai_profile(owner_id: int) -> dict:
    return get_feature_settings(owner_id, "fullai_profile",
                                {"text": "", "at": "", "count": 0})


async def build_fullai_profile(owner_id: int,
                               limit: int = 300) -> tuple[str | None, str]:
    """ИИ анализирует сообщения владельца и описывает его стиль письма."""
    msgs = get_owner_history(owner_id, max(10, min(2000, int(limit))))
    texts = [str(m.get("text") or "").strip() for m in msgs]
    texts = [t for t in texts if t]
    if len(texts) < 3:
        return None, "Мало твоих сообщений в истории (нужно хотя бы 3)"
    sample = "\n".join(f"- {t[:250]}" for t in texts[-limit:])
    query = (
        "Проанализируй сообщения одного человека в Telegram и опиши его стиль письма.\n"
        "Укажи: тон и настроение, длину сообщений, лексику и сленг, "
        "характерные словечки и фразы, пунктуацию, использование эмодзи, "
        "как он шутит, как задаёт вопросы, как начинает и заканчивает диалог.\n"
        "Напиши кратко и конкретно, чтобы другой человек смог писать точно так же.\n\n"
        f"Сообщения:\n{sample}"
    )
    answer, err = await ai_ask(query)
    if not answer:
        return None, err
    profile = answer.strip()[:4000]
    save_feature_settings(owner_id, "fullai_profile", None,
                          text=profile,
                          at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                          count=len(texts))
    return profile, ""


async def fullai_generate(owner_id: int, chat_id: int, mode: str = "reply",
                          hint: str = "",
                          force_question: bool | None = None) -> tuple[str | None, str]:
    """Сгенерировать сообщение от первого лица в стиле владельца.
    mode: reply — ответить на последнее входящее, first — написать первым."""
    cfg = get_feature_settings(owner_id, "fullai", FULLAI_DEFAULTS)
    profile = get_fullai_profile(owner_id)
    style_text = profile.get("text") or ""
    if cfg.get("style") and not style_text:
        built, _err = await build_fullai_profile(owner_id, int(cfg.get("history") or 300))
        if built:
            style_text = built
    rows = get_history_messages(chat_id, 16) if chat_id else []
    lines = []
    interlocutor_questions: list[str] = []
    for r in rows:
        txt = str(r.get("text") or "")[:300]
        who = "Я" if r.get("sender_id") == owner_id else (r.get("sender_name") or "Собеседник")
        if r.get("sender_id") != owner_id:
            interlocutor_questions += _question_sentences(txt)
        lines.append(f"{who}: {txt}")
    dialogue = "\n".join(lines) or "(переписки пока нет)"
    recent_q = [str(x) for x in (cfg.get("recent_questions") or []) if str(x).strip()]
    custom_q = [str(x).strip() for x in (cfg.get("questions") or []) if str(x).strip()]
    q_pool = custom_q + [q for q in FULLAI_QUESTION_POOL if q not in custom_q]
    if force_question is None:
        ask_chance = max(0, min(100, int(cfg.get("ask_chance", 40) or 0)))
        want_question = bool(cfg.get("ask")) and random.randint(1, 100) <= ask_chance
    else:
        want_question = bool(cfg.get("ask")) and bool(force_question)
    if not cfg.get("ask"):
        ask_rule = "Не задавай собеседнику никаких вопросов."
    elif want_question:
        ask_rule = (
            "В этом сообщении задай собеседнику ОДИН вопрос — только по теме текущего "
            "разговора (о том, что обсуждается прямо сейчас). "
            "Не задавай вопрос, если собеседник уже задавал такой или похожий вопрос. "
            "Не повторяй свои недавние вопросы и не перефразируй их — выбери свежий вариант."
        )
        if recent_q:
            ask_rule += " Твои недавние вопросы (не повторяй): " + "; ".join(recent_q[-12:]) + "."
        if interlocutor_questions:
            ask_rule += (" Собеседник уже спрашивал (такое не спрашивай): "
                         + "; ".join(interlocutor_questions[-8:]) + ".")
        ask_rule += " Варианты-подсказки: " + "; ".join(q_pool[:12]) + "."
    else:
        ask_rule = "В этом сообщении НЕ задавай вопросов — только ответь по смыслу."
    repl_rules = cfg.get("replacements") or []
    repl_parts: list[str] = []
    for item in repl_rules:
        if isinstance(item, (list, tuple)) and len(item) >= 1:
            src = str(item[0] or "").strip()
            dst = str(item[1] if len(item) > 1 else "").strip()
            if not src:
                continue
            if dst.lower() in ("", "-", "удалить", "del", "delete", "нет"):
                repl_parts.append(f"«{src}» запрещено — не пиши это слово")
            else:
                repl_parts.append(f"вместо «{src}» пиши «{dst}»")
    repl_block = (
        "Запрещённые слова и замены (соблюдай строго): " + "; ".join(repl_parts) + ".\n"
        if repl_parts else ""
    )
    emoji_rule = "Эмодзи используй только если это в твоём стиле." if cfg.get("emoji") else "Не используй эмодзи."
    style_block = (
        f"Твой стиль письма (копируй его точно):\n{style_text[:3000]}\n\n"
        if cfg.get("style") and style_text else
        "Пиши просторечно и естественно, как живой человек в Telegram.\n\n"
    )
    if mode == "first":
        task = (
            "Начни разговор первым — напиши короткое живое сообщение собеседнику. "
            "Не упоминай, что ты ИИ или бот."
        )
    else:
        task = (
            "Ответь на последнее сообщение собеседника так, как ответил бы ты сам. "
            "Не упоминай, что ты ИИ или бот."
        )
    if hint:
        task += f" Подсказка по смыслу: {hint}."
    query = (
        "Ты — реальный человек и переписываешься в Telegram от первого лица как владелец аккаунта. "
        "Не раскрывай, что это ИИ.\n"
        f"{task}\n{ask_rule}\n{emoji_rule}\n{repl_block}"
        "Пиши коротко, как в мессенджере. Только текст сообщения, без пояснений и кавычек. "
        "На русском языке.\n\n"
        f"{style_block}"
        f"Переписка с собеседником (последние сообщения):\n{dialogue}"
    )
    answer, err = await ai_ask(query)
    if answer:
        answer = apply_fullai_replacements(answer, repl_rules)
        asked = _question_sentences(answer)
        if asked:
            save_feature_settings(owner_id, "fullai", FULLAI_DEFAULTS,
                                  recent_questions=(recent_q + asked)[-25:])
    return answer, err


async def fullai_tick():
    """Фоновый цикл: иногда писать первым в стиле владельца."""
    with db() as c:
        rows = c.execute(
            "SELECT user_id FROM feature_settings WHERE feature = 'fullai'"
        ).fetchall()
    now = datetime.now()
    for row in rows:
        owner_id = row["user_id"]
        cfg = get_feature_settings(owner_id, "fullai", FULLAI_DEFAULTS)
        if not cfg.get("enabled"):
            continue
        interval = max(5, int(cfg.get("interval") or 90)) * 60
        last_at = str(cfg.get("last_proactive") or "")
        if last_at:
            try:
                if (now - datetime.fromisoformat(last_at)).total_seconds() < interval:
                    continue
            except Exception:
                pass
        if random.randint(1, 100) > max(0, min(100, int(cfg.get("chance") or 0))):
            continue
        chat_id = int(cfg.get("chat_id") or 0) or get_last_owner_chat(owner_id)
        if not chat_id or chat_id < 0:
            continue
        conn_id = get_connection(owner_id)
        if not conn_id:
            continue
        try:
            answer, _err = await fullai_generate(owner_id, chat_id, mode="first")
            if answer:
                await Sender(chat_id, conn_id).send(answer, parse_mode=None)
                save_feature_settings(owner_id, "fullai", FULLAI_DEFAULTS,
                                      last_proactive=now.isoformat(timespec="seconds"))
                log.info("fullai: написал первым owner=%s chat=%s", owner_id, chat_id)
        except Exception as e:
            log.warning("fullai tick failed: %s", e)


# --- Презентации (.презентация) ---

PRES_DEFAULTS = {
    "slides": 8,
    "images": True,
    "format": "pptx",
    "style": "деловой",
    "theme": "light",
    "bullets": 6,
    "notes": True,
}
PRES_MIN_BULLETS = 6
PRES_HF_SPACE = os.getenv("PRES_IMAGE_HF_SPACE", "black-forest-labs-flux-1-schnell").strip()
PRES_OVH_IMAGE_URL = os.getenv(
    "PRES_IMAGE_OVH_URL",
    "https://stable-diffusion-xl.endpoints.kepler.ai.cloud.ovh.net/api/text2image"
).strip()
_PRES_OVH_LOCK = asyncio.Lock()
_PRES_OVH_LAST = 0.0
PRES_GEMINI_IMAGE_MODELS = [
    m.strip() for m in os.getenv(
        "PRES_GEMINI_IMAGE_MODELS",
        "gemini-3.1-flash-image,gemini-3.1-flash-lite-image,gemini-2.5-flash-image"
    ).split(",") if m.strip()
]
PRES_STYLES = ("деловой", "креативный", "минимализм", "яркий", "научный", "продающий")
PRES_FORMATS = ("pptx", "pdf", "txt")
PRES_THEMES = {
    "light": {"bg": (250, 250, 252), "accent": (37, 99, 235), "text": (24, 28, 38), "muted": (90, 98, 115)},
    "dark": {"bg": (18, 22, 32), "accent": (96, 165, 250), "text": (240, 244, 250), "muted": (170, 180, 200)},
}
_PRES_FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")


def _pres_font(size: int, bold: bool = False):
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    try:
        return ImageFont.truetype(os.path.join(_PRES_FONT_DIR, name), size)
    except Exception:
        try:
            return ImageFont.load_default(size=size)
        except Exception:
            return ImageFont.load_default()


PRES_SYSTEM = (
    "Ты — составитель презентаций. Ты отдаёшь строго валидный JSON, без markdown, "
    "без комментариев и без эмодзи. Никогда не пиши в тексте слайдов служебные поля "
    "(image_prompt, notes, bullets, title) и JSON-разметку. Каждый тезис — длинная "
    "законченная мысль с конкретными фактами, цифрами, названиями или примерами. "
    "Запрещены пустые заголовки и пункты вроде «Самое важное», «Выводы», «Итоги» "
    "без конкретики: если слайд называется «Выводы» или «Самое важное», каждый его "
    "пункт должен называть конкретный факт, цифру или имя по теме."
)
_PRES_SERVICE_MARKERS = (
    "image_prompt", "image prompt", "промпт для картинки", "prompt for image",
    '"title"', '"bullets"', '"notes"', '"slides"', '"subtitle"',
)
_PRES_BAD_TITLE = (
    "logo", "icon", "diagram", "diagramma", "scheme", "map", "chart", "graph",
    "flag", "coat of arms", "stamp", "coin", "banknote", "poster", "screenshot",
    "newspaper", "magazine", "book", "page", "scan", "patent", "document",
    "manuscript", "cover", "clipart", "svg", "герб", "флаг", "логотип",
    "схема", "диаграмма", "карта", "график", "марка", "монета",
)


def _pres_clean_text(value, limit: int = 0) -> str:
    """Убирает markdown-символы и служебный мусор из текста слайда."""
    text = str(value or "").replace("\u00a0", " ")
    text = re.sub(r"```[A-Za-z0-9_-]*", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"[*_`#>]+", "", text)
    text = re.sub(r"^\s*(?:[-•·–—]+|\d+[.)])\s*", "", text)
    text = re.sub(r"\s+", " ", text).strip(" \"'«»")
    if limit and len(text) > limit:
        text = text[:limit].rstrip(" ,;:.-—") + "…"
    return text


def _pres_is_service_line(text: str) -> bool:
    low = (text or "").lower()
    if any(m in low for m in _PRES_SERVICE_MARKERS):
        return True
    packed = re.sub(r"[\s_`*:;]+", "", low)
    if any(m in packed for m in ("imageprompt", "promptforimage", "промптдлякартинки",
                                  '"title"', '"bullets"', '"notes"', '"slides"')):
        return True
    if any(ch in low for ch in "{}[]"):
        return True
    stripped = low.strip()
    if stripped.startswith("```"):
        return True
    return False


def _pres_clean_image_prompt(value) -> str:
    if isinstance(value, list):
        value = ", ".join(str(x) for x in value if x)
    text = str(value or "").strip()
    text = re.sub(r"^.*?image[_ ]?prompt\s*[:=]\s*", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = _pres_clean_text(text, 200)
    if not text or _pres_is_service_line(text):
        return ""
    return text


def _pres_clean_slide(s) -> dict | None:
    if not isinstance(s, dict):
        return None
    title = _pres_clean_text(s.get("title") or s.get("heading") or s.get("заголовок"), 90)
    if _pres_is_service_line(title):
        title = ""
    bl = s.get("bullets")
    if bl is None:
        bl = s.get("points") or s.get("items") or s.get("текст") or s.get("content")
    if isinstance(bl, str):
        bl = re.split(r"[\n;]+", bl)
    if not isinstance(bl, list):
        bl = []
    bullets: list[str] = []
    for b in bl:
        t = _pres_clean_text(b, 190)
        if not t or _pres_is_service_line(t):
            continue
        if t in bullets:
            continue
        bullets.append(t)
    notes_raw = s.get("notes") or s.get("speaker_notes") or s.get("заметки")
    if isinstance(notes_raw, list):
        notes_raw = " ".join(str(x) for x in notes_raw if x)
    notes = _pres_clean_text(notes_raw, 900) if notes_raw else ""
    if _pres_is_service_line(notes):
        notes = ""
    if not title and not bullets:
        return None
    return {
        "title": title,
        "bullets": bullets[:8],
        "image_prompt": _pres_clean_image_prompt(s.get("image_prompt") or s.get("image") or s.get("picture")),
        "notes": notes,
    }


def _pres_json_try(raw: str):
    """Пытается разобрать JSON, в том числе обрезанный по лимиту токенов."""
    s = (raw or "").strip()
    if not s:
        return None
    candidates = [s]
    # отрезаем всё после последних закрытых объектов и закрываем скобки
    positions = [m.start() for m in re.finditer(r"\}", s)]
    for pos in reversed(positions[-6:]):
        piece = s[:pos + 1].rstrip().rstrip(",")
        stack: list[str] = []
        in_str = False
        esc = False
        for ch in piece:
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch in "{[":
                stack.append(ch)
            elif ch in "}]":
                if stack:
                    stack.pop()
        if in_str:
            continue
        closers = "".join("}" if x == "{" else "]" for x in reversed(stack))
        candidates.append(piece + closers)
    for cand in candidates:
        for variant in (cand, cand.replace("“", '"').replace("”", '"').replace("’", "'"),
                        re.sub(r",\s*([}\]])$", r"\1", cand)):
            try:
                return json.loads(variant)
            except Exception:
                continue
    return None


def _parse_presentation_json(answer: str) -> dict | None:
    text = (answer or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    start, end = text.find("{"), text.rfind("}")
    data = None
    if start >= 0 and end > start:
        data = _pres_json_try(text[start:end + 1])
    if data is None and start >= 0:
        data = _pres_json_try(text[start:])
    if data is None and text.startswith("["):
        arr = _pres_json_try(text)
        if isinstance(arr, list):
            data = {"slides": arr}
    if isinstance(data, list):
        data = {"slides": data}
    if not isinstance(data, dict):
        return None
    raw_slides = data.get("slides") or data.get("слайды") or data.get("content")
    if not isinstance(raw_slides, list):
        return None
    slides: list[dict] = []
    for s in raw_slides:
        cleaned = _pres_clean_slide(s)
        if cleaned:
            slides.append(cleaned)
    if not slides:
        return None
    title = _pres_clean_text(data.get("title"), 140)
    if _pres_is_service_line(title):
        title = ""
    subtitle = _pres_clean_text(data.get("subtitle"), 200)
    if _pres_is_service_line(subtitle):
        subtitle = ""
    return {
        "title": title,
        "subtitle": subtitle,
        "image_prompt": _pres_clean_image_prompt(data.get("image_prompt")),
        "slides": slides,
    }


def _fallback_presentation_plan(topic: str, answer: str, total: int, bullets: int) -> dict:
    lines: list[str] = []
    for ln in (answer or "").splitlines():
        raw = ln.strip()
        if not raw:
            continue
        if _pres_is_service_line(raw) or '"' in raw or "{" in raw or "}" in raw:
            continue
        t = _pres_clean_text(raw, 190)
        if len(t) > 2 and not _pres_is_service_line(t):
            lines.append(t)
    bullets = max(PRES_MIN_BULLETS, int(bullets))
    lines = lines[:bullets * max(1, total - 1)]
    slides: list[dict] = []
    per = bullets
    for i in range(0, len(lines), per):
        part = lines[i:i + per]
        if part:
            slides.append({
                "title": part[0][:80],
                "bullets": part[:bullets],
                "image_prompt": "",
                "notes": "",
            })
    if not slides:
        slides = [{
            "title": topic[:80],
            "bullets": ["ИИ не смог разобрать ответ, попробуй ещё раз"],
            "image_prompt": "",
            "notes": "",
        }]
    return {"title": topic[:120], "subtitle": "", "image_prompt": "", "slides": slides}


def _pres_filler_slides(topic: str, need: int, bullets: int) -> list[dict]:
    """Крайний случай, если ИИ не дал достаточно слайдов. Все пункты с темой."""
    t = (topic or "тема").strip()[:60] or "тема"
    bullets = max(PRES_MIN_BULLETS, int(bullets))
    names = [
        (f"Ключевые факты: {t}", [
            f"«{t}» — основная тема: главные факты и примеры, которые важно знать.",
            f"Что именно известно по теме «{t}» и какие цифры это подтверждают.",
            f"Кто и что влияет на тему «{t}»: ключевые участники, события и сроки.",
            f"Самый показательный пример по теме «{t}» и почему он важен.",
            f"Частые заблуждения о теме «{t}» и что говорят факты.",
            f"Что стоит запомнить о теме «{t}» перед следующим слайдом.",
        ]),
        (f"Как это работает: {t}", [
            f"Основные принципы и механизмы темы «{t}» простыми словами.",
            f"Из каких этапов или частей состоит «{t}» на практике.",
            f"Что влияет на результат в теме «{t}» сильнее всего.",
            f"Как связаны между собой ключевые элементы темы «{t}».",
            f"Простой пример из жизни, который объясняет «{t}».",
            f"Что произойдёт, если применять знания о «{t}» неправильно.",
        ]),
        (f"Преимущества: {t}", [
            f"Что даёт тема «{t}» на практике и где польза заметнее всего.",
            f"Какие задачи помогает решить «{t}» быстрее и проще.",
            f"Экономия времени, денег или ресурсов благодаря теме «{t}».",
            f"Рост качества и результата: в чём это выражается.",
            f"Для кого тема «{t}» особенно полезна и почему.",
            f"Как измерить пользу от темы «{t}» в цифрах.",
        ]),
        (f"Трудности и решения: {t}", [
            f"Главные трудности и риски, которые связаны с темой «{t}».",
            f"Типичные ошибки в теме «{t}» и как их не допустить.",
            f"Что проверить в первую очередь, если что-то пошло не так.",
            f"Какие решения помогают обойти ограничения темы «{t}».",
            f"Кого позвать на помощь или где искать данные по «{t}».",
            f"Как снизить риски и сохранить результат по теме «{t}».",
        ]),
        (f"Практические шаги: {t}", [
            f"С чего начать изучение или применение темы «{t}» уже сейчас.",
            f"Что подготовить заранее, чтобы тема «{t}» сработала.",
            f"Первый конкретный шаг по теме «{t}» на этой неделе.",
            f"Второй шаг: что сделать после первого результата.",
            f"Как проверить и измерить результат по теме «{t}».",
            f"Что делать дальше, чтобы закрепить результат.",
        ]),
        (f"Выводы: {t}", [
            f"Главный вывод по теме «{t}»: что именно важно и почему.",
            f"Ключевой факт о теме «{t}», который стоит запомнить слушателям.",
            f"Что из темы «{t}» применять сразу, а что изучить позже.",
            f"Какая цифра или пример по теме «{t}» сильнее всего доказывают мысль.",
            f"Главный риск темы «{t}» и как его обойти.",
            f"Следующий шаг по теме «{t}» после этой презентации.",
        ]),
    ]
    out: list[dict] = []
    i = 0
    while len(out) < need:
        name, bl = names[i % len(names)]
        if i >= len(names):
            name = f"{name} {i // len(names) + 1}"
        out.append({
            "title": name,
            "bullets": [b.format(t=t) for b in bl][:bullets],
            "image_prompt": "",
            "notes": "",
        })
        i += 1
    return out[:need]


def _normalize_presentation_plan(plan: dict, topic: str, total: int, bullets: int) -> dict:
    total = max(3, min(30, int(total)))
    content = total - 1
    bullets = max(PRES_MIN_BULLETS, min(8, int(bullets)))
    plan = plan or {}
    title = _pres_clean_text(plan.get("title"), 140) or _pres_clean_text(topic, 120) or "Презентация"
    subtitle = _pres_clean_text(plan.get("subtitle"), 200)
    if _pres_is_service_line(subtitle):
        subtitle = ""
    cover_prompt = _pres_clean_image_prompt(plan.get("image_prompt"))
    slides = [s for s in (plan.get("slides") or []) if isinstance(s, dict)][:content]
    if len(slides) < content:
        slides.extend(_pres_filler_slides(topic, content - len(slides), bullets))
    fixed: list[dict] = []
    for i, sl in enumerate(slides):
        t = _pres_clean_text(sl.get("title"), 90)
        if _pres_is_service_line(t):
            t = ""
        bl: list[str] = []
        for b in (sl.get("bullets") or []):
            x = _pres_clean_text(b, 190)
            if x and not _pres_is_service_line(x) and x not in bl:
                bl.append(x)
        bl = bl[:bullets]
        if not t:
            t = f"Слайд {i + 2}"
        ip = _pres_clean_image_prompt(sl.get("image_prompt"))
        if not ip:
            ip = cover_prompt or _pres_clean_text(f"{topic} {t}", 120)
        nt = _pres_clean_text(sl.get("notes"), 900) if sl.get("notes") else ""
        if _pres_is_service_line(nt):
            nt = ""
        fixed.append({"title": t, "bullets": bl, "image_prompt": ip, "notes": nt})
    if not cover_prompt:
        cover_prompt = _pres_clean_text(topic, 120)
    return {"title": title, "subtitle": subtitle, "image_prompt": cover_prompt, "slides": fixed}


async def _ai_more_presentation_slides(topic: str, style: str, existing: list[dict],
                                       missing: int, bullets: int) -> list[dict]:
    """Просит ИИ добрать недостающие слайды до нужного количества."""
    bullets = max(PRES_MIN_BULLETS, int(bullets))
    titles = "; ".join(str(s.get("title") or "") for s in existing)[:700]
    lang = ("Язык текста — русский." if _CYR_RE.search(topic or "")
            else "Language of the text: English.")
    query = (
        f"Тема презентации: «{topic}». Стиль: {style}. {lang}\n"
        f"Уже есть слайды: {titles or '(пока нет)'}.\n"
        f"Добавь ровно {missing} новых содержательных слайдов в том же стиле, не повторяй уже готовые.\n"
        f"На каждом слайде: title (до 70 символов), bullets — от {PRES_MIN_BULLETS} до {bullets} "
        "длинных тезисов по 120–180 символов каждый (целые мысли с фактами, цифрами, именами; "
        "без markdown и нумерации; никаких пустых заголовков вроде «Самое важное» без конкретики), "
        "image_prompt (4–8 английских слов, конкретная сцена/объект для картинки именно этого слайда), "
        "notes (1–3 предложения).\n"
        "Верни ТОЛЬКО валидный JSON-массив объектов вида "
        '[{"title": "...", "bullets": ["...", "..."], "image_prompt": "...", "notes": "..."}]'
        f" — ровно {missing} элементов."
    )
    answer, _err = await ai_ask(query, max_tokens=min(12000, 900 + missing * 800),
                               temperature=0.7, system=PRES_SYSTEM)
    if not answer:
        return []
    t = re.sub(r"```(?:json)?", "", answer, flags=re.IGNORECASE).strip()
    blobs = []
    for a, b in (("[", "]"), ("{", "}")):
        s, e = t.find(a), t.rfind(b)
        if s >= 0 and e > s:
            blobs.append(t[s:e + 1])
    data = None
    for blob in blobs:
        data = _pres_json_try(blob)
        if data is not None:
            break
    items = None
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("slides") or data.get("слайды")
    out: list[dict] = []
    seen = {str(x.get("title") or "").lower() for x in existing}
    for s in items or []:
        c = _pres_clean_slide(s)
        if not c:
            continue
        key = (c.get("title") or "").lower()
        if key and key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out[:missing]


async def _ai_enrich_presentation_slides(topic: str, style: str, slides: list[dict],
                                         bullets: int) -> list[dict]:
    """Дополняет слайды, где меньше 6 длинных тезисов."""
    bullets = max(PRES_MIN_BULLETS, int(bullets))
    def _needs_more(s: dict) -> bool:
        bl = s.get("bullets") or []
        if len(bl) < PRES_MIN_BULLETS:
            return True
        short = sum(1 for b in bl if len(str(b)) < 60)
        return short >= max(2, len(bl) // 2)

    need_idx = [i for i, s in enumerate(slides)
                if isinstance(s, dict) and _needs_more(s)]
    if not need_idx:
        return slides
    need = [slides[i] for i in need_idx]
    lang = ("Язык текста — русский." if _CYR_RE.search(topic or "")
            else "Language of the text: English.")
    brief = json.dumps([
        {"title": str(s.get("title") or "")[:90],
         "bullets": [str(b)[:190] for b in (s.get("bullets") or [])][:8]}
        for s in need
    ], ensure_ascii=False)[:3500]
    query = (
        f"Тема презентации: «{topic}». Стиль: {style}. {lang}\n"
        f"Вот слайды, где не хватает тезисов: {brief}\n"
        f"Для КАЖДОГО слайда из списка верни полный слайд с теми же title и image_prompt, но с "
        f"{PRES_MIN_BULLETS}–{bullets} длинными тезисами по 120–180 символов каждый. "
        "Тезисы конкретные: факты, цифры, имена, даты, примеры, аргументы; не повторяй уже "
        "написанное и не пиши пустые фразы вроде «это самое важное» без того, что именно важно. "
        "Если заголовок пустой или общий («Самое важное», «Выводы», «Итоги»), каждый тезис "
        "должен называть конкретный факт или имя по теме. Без markdown и нумерации.\n"
        "Верни ТОЛЬКО валидный JSON-массив объектов вида "
        '[{"title": "...", "bullets": ["..."], "image_prompt": "...", "notes": "..."}]'
        f" — ровно {len(need)} элементов в том же порядке."
    )
    answer, _err = await ai_ask(query, max_tokens=min(12000, 900 + len(need) * 800),
                               temperature=0.6, system=PRES_SYSTEM)
    if not answer:
        return slides
    t = re.sub(r"```(?:json)?", "", answer, flags=re.IGNORECASE).strip()
    blobs = []
    for a, b in (("[", "]"), ("{", "}")):
        s, e = t.find(a), t.rfind(b)
        if s >= 0 and e > s:
            blobs.append(t[s:e + 1])
    data = None
    for blob in blobs:
        data = _pres_json_try(blob)
        if data is not None:
            break
    items = data if isinstance(data, list) else (
        (data.get("slides") or data.get("слайды")) if isinstance(data, dict) else None)
    cleaned = []
    for s in items or []:
        c = _pres_clean_slide(s)
        if c:
            cleaned.append(c)
    if not cleaned:
        return slides
    # сопоставляем по порядку, если количество совпало; иначе по заголовку
    by_title = {(c.get("title") or "").lower(): c for c in cleaned if c.get("title")}
    for pos, i in enumerate(need_idx):
        old = slides[i]
        cand = cleaned[pos] if len(cleaned) == len(need_idx) else by_title.get(
            str(old.get("title") or "").lower())
        if not cand:
            continue
        new_b = cand.get("bullets") or []
        old_b = old.get("bullets") or []
        if len(new_b) >= max(len(old_b), PRES_MIN_BULLETS):
            old["bullets"] = new_b[:bullets]
        elif len(new_b) > len(old_b):
            old["bullets"] = (old_b + [b for b in new_b if b not in old_b])[:bullets]
        if not old.get("image_prompt") and cand.get("image_prompt"):
            old["image_prompt"] = cand["image_prompt"]
        if not old.get("notes") and cand.get("notes"):
            old["notes"] = cand["notes"]
    return slides


async def ai_presentation_plan(topic: str, cfg: dict) -> tuple[dict | None, str]:
    total = max(3, min(30, int(cfg.get("slides") or 8)))
    bullets = max(PRES_MIN_BULLETS, min(8, int(cfg.get("bullets") or PRES_DEFAULTS["bullets"])))
    style = cfg.get("style") or "деловой"
    content_slides = max(1, total - 1)
    if _CYR_RE.search(topic or ""):
        lang_line = ("Язык ВСЕГО текста презентации (title, subtitle, слайды, заметки) — русский. "
                     "Ни одного английского слова в тексте слайдов (кроме имён и терминов).")
    else:
        lang_line = ("Language of the whole deck (title, subtitle, slides, notes): English. "
                     "Do not answer in Russian.")
    query = (
        f"Тема запроса пользователя: «{topic}»\n\n"
        "Подготовь презентацию. Требования:\n"
        f"- {lang_line}\n"
        f"- Стиль: {style}.\n"
        f"- Всего ровно {total} слайдов: 1 титульный + ровно {content_slides} содержательных.\n"
        "- На каждом содержательном слайде: короткий заголовок (до 70 символов) и от "
        f"{PRES_MIN_BULLETS} до {bullets} длинных тезисов.\n"
        "- Тезис — одна законченная мысль длиной 120–180 символов, без markdown и нумерации. "
        "Не пиши короткие обрывки из 2–3 слов: нужны полные содержательные строки.\n"
        "- Тезисы конкретные: цифры, факты, имена, даты, аргументы и примеры, а не общие слова.\n"
        "- Последний содержательный слайд — конкретные выводы по теме: каждый пункт называет, "
        "что именно важно и почему, с фактом или цифрой. Пустые заголовки и пункты вроде "
        "«Самое важное», «Выводы», «Итоги» без конкретики запрещены.\n"
        "- notes — 2–3 предложения о том, что сказать вслух на этом слайде.\n"
        "- image_prompt — ОБЯЗАТЕЛЬНОЕ поле каждого слайда и титульного слайда: 4–8 английских слов, "
        "конкретная сцена, объект или метафора для иллюстрации именно этого слайда (разные для разных слайдов).\n"
        "- Титульный слайд: title — название презентации, subtitle — одна строка (для кого/о чём), "
        "image_prompt — английское описание титульной картинки.\n"
        "- НИКОГДА не пиши слова image_prompt, notes, bullets, title и JSON-разметку внутри текста "
        "заголовков, тезисов, подзаголовка и заметок — только в соответствующих полях JSON.\n\n"
        "Верни ТОЛЬКО JSON такой формы (без markdown):\n"
        '{"title": "...", "subtitle": "...", "image_prompt": "...", "slides": ['
        '{"title": "...", "bullets": ["...", "..."], "image_prompt": "...", "notes": "..."}]}\n'
        f"В массиве slides — ровно {content_slides} содержательных слайдов (без титульного)."
    )
    max_tokens = min(12000, 2000 + content_slides * 700)
    answer, err = await ai_ask(query, max_tokens=max_tokens, temperature=0.6, system=PRES_SYSTEM)
    if not answer:
        return None, err
    plan = _parse_presentation_json(answer)
    if not plan:
        plan = _fallback_presentation_plan(topic, answer, total, bullets)
    else:
        have = [s for s in plan.get("slides") or [] if isinstance(s, dict)][:content_slides]
        plan["slides"] = have
        missing = content_slides - len(have)
        if missing > 0:
            extra = await _ai_more_presentation_slides(topic, style, have, missing, bullets)
            if extra:
                have.extend(extra)
                plan["slides"] = have
    have2 = [s for s in plan.get("slides") or [] if isinstance(s, dict)]
    have2 = await _ai_enrich_presentation_slides(topic, style, have2, bullets)
    plan["slides"] = have2
    plan = _normalize_presentation_plan(plan, topic, total, bullets)
    return plan, ""


def _pres_search_query(prompt: str, topic: str = "", title: str = "") -> str:
    q = str(prompt or "")
    q = re.sub(
        r"(?i)\b(no text|no letters|no words|no watermark|4k|8k|hd|high quality|"
        r"photorealistic|photo|illustration|image prompt)\b", " ", q)
    q = re.sub(r"[^\w\s-]+", " ", q, flags=re.UNICODE)
    words = [w for w in q.split() if len(w) > 1][:8]
    if not words:
        words = [w for w in f"{topic} {title}".split() if len(w) > 1][:8]
    return " ".join(words) or (topic or "")[:60] or "abstract"


async def _pres_wikimedia_image(query: str, seed: int, timeout: int = 15) -> Image.Image | None:
    """Ищет подходящее фото/иллюстрацию по теме слайда в Wikimedia Commons."""
    q = _pres_search_query(query)
    if not q:
        return None
    params = {
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": f"{q} filetype:bitmap", "gsrnamespace": "6", "gsrlimit": "10",
        "prop": "imageinfo", "iiprop": "url|mime|size", "iiurlwidth": "1280",
    }
    headers = {"User-Agent": "SaveModBot/1.0 (Telegram bot; https://t.me/tr5plbot)"}
    data = None
    async with aiohttp.ClientSession(headers=headers) as sess:
        for attempt in range(2):
            try:
                async with sess.get(
                    "https://commons.wikimedia.org/w/api.php", params=params,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as resp:
                    if resp.status == 200:
                        payload = await resp.json(content_type=None)
                        if isinstance(payload, dict) and "query" in payload:
                            data = payload
                            break
            except Exception as e:
                log.info("presentation image search failed: %s", str(e)[:100])
            await asyncio.sleep(1.0 + attempt)
        if not isinstance(data, dict):
            return None
        pages = (data.get("query") or {}).get("pages") or {}
        items = sorted(pages.values(), key=lambda p: p.get("index", 99))
        candidates: list[tuple[str, float]] = []
        for p in items:
            title = str(p.get("title") or "")
            low = title.lower()
            if any(w in low for w in _PRES_BAD_TITLE):
                continue
            ii = (p.get("imageinfo") or [{}])[0]
            mime = str(ii.get("mime") or "").lower()
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                continue
            w, h = int(ii.get("width") or 0), int(ii.get("height") or 0)
            if w < 600 or h < 340:
                continue
            ratio = w / max(1, h)
            if ratio < 1.15 or ratio > 2.6:
                continue
            url = ii.get("thumburl") or ii.get("url")
            if url:
                candidates.append((str(url), ratio))
        if not candidates:
            return None
        wide = [c for c in candidates if 1.45 <= c[1] <= 2.2] or candidates
        pick = wide[seed % min(len(wide), 3)][0]
        urls = [pick] + [c[0] for c in wide if c[0] != pick][:2]
        for url in urls:
            try:
                async with sess.get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                    if resp.status != 200:
                        continue
                    raw = await resp.read()
                if len(raw) < 2000:
                    continue
                img = Image.open(BytesIO(raw))
                img = img.convert("RGB")
                img.load()
                if img.width < 500 or img.height < 300:
                    continue
                return img
            except Exception as e:
                log.info("presentation image fetch failed: %s", str(e)[:100])
    return None


async def _pres_gemini_image(prompt: str, timeout: int = 25) -> Image.Image | None:
    """Генерация картинки через Gemini image-модель (если есть квота)."""
    if not GEMINI_KEYS or not PRES_GEMINI_IMAGE_MODELS:
        return None
    import base64
    full = ("Generate a high-quality 16:9 horizontal photograph or realistic illustration "
            f"for a presentation slide. No text, no letters, no words, no watermark. Scene: {prompt}")
    payload = {
        "contents": [{"parts": [{"text": full}]}],
        "generationConfig": {"responseModalities": ["IMAGE"]},
    }
    for api_key in GEMINI_KEYS:
        for model in PRES_GEMINI_IMAGE_MODELS:
            try:
                async with aiohttp.ClientSession() as sess:
                    async with sess.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                        params={"key": api_key}, json=payload,
                        headers={"Content-Type": "application/json"},
                        timeout=aiohttp.ClientTimeout(total=timeout),
                    ) as resp:
                        if resp.status != 200:
                            await resp.read()
                            continue
                        data = await resp.json(content_type=None)
                for cand in (data.get("candidates") or []):
                    for part in ((cand.get("content") or {}).get("parts") or []):
                        inl = part.get("inlineData") or part.get("inline_data")
                        b64 = (inl or {}).get("data")
                        if not b64:
                            continue
                        raw = base64.b64decode(b64)
                        if len(raw) < 2000:
                            continue
                        img = Image.open(BytesIO(raw)).convert("RGB")
                        img.load()
                        if img.width < 400 or img.height < 250:
                            continue
                        return img
            except Exception as e:
                log.info("presentation gemini image failed (%s): %s", model, str(e)[:100])
    return None


async def _pres_hf_image(prompt: str, seed: int, timeout: int = 60) -> Image.Image | None:
    """Генерация картинки через FLUX.1-schnell (публичный Hugging Face Space)."""
    if not PRES_HF_SPACE:
        return None
    full = (f"{prompt}. High quality, clean, 16:9 wide composition, "
            "photorealistic or detailed digital illustration, no text, no letters, no watermark")
    space = PRES_HF_SPACE.strip("/")
    base = f"https://{space}.hf.space/gradio_api/call/infer"
    payload = {"data": [full, int(seed) % 2147483647, False, 1024, 576, 4]}
    headers = {"User-Agent": "SaveModBot/1.0 (Telegram bot; https://t.me/tr5plbot)"}
    for attempt in range(2):
        try:
            async with aiohttp.ClientSession(headers=headers) as sess:
                async with sess.post(base, json=payload,
                                     timeout=aiohttp.ClientTimeout(total=min(timeout, 35))) as resp:
                    if resp.status != 200:
                        log.info("presentation HF image submit failed: %s", resp.status)
                        await asyncio.sleep(1.5)
                        continue
                    call = await resp.json(content_type=None)
                event_id = str((call or {}).get("event_id") or "")
                if not event_id:
                    log.info("presentation HF image: no event_id")
                    await asyncio.sleep(1.5)
                    continue
                async with sess.get(f"{base}/{event_id}",
                                    timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                    if resp.status != 200:
                        log.info("presentation HF image event failed: %s", resp.status)
                        await asyncio.sleep(1.5)
                        continue
                    sse = await resp.text()
                url = ""
                for line in sse.splitlines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    chunk = line[5:].strip()
                    if not chunk or chunk == "null":
                        continue
                    try:
                        data = json.loads(chunk)
                    except Exception:
                        continue
                    items = data if isinstance(data, list) else [data]
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        u = item.get("url")
                        if not u and isinstance(item.get("image"), dict):
                            u = item["image"].get("url")
                        if u and str(u).startswith("http"):
                            url = str(u)
                if not url:
                    log.info("presentation HF image: no url in SSE: %s", sse[:120].replace("\n", " "))
                    await asyncio.sleep(1.5)
                    continue
                async with sess.get(url, timeout=aiohttp.ClientTimeout(total=min(timeout, 30))) as resp:
                    if resp.status != 200:
                        log.info("presentation HF image download failed: %s", resp.status)
                        await asyncio.sleep(1.5)
                        continue
                    raw = await resp.read()
            if len(raw) < 3000:
                log.info("presentation HF image too small: %s bytes", len(raw))
                await asyncio.sleep(1.5)
                continue
            img = Image.open(BytesIO(raw)).convert("RGB")
            img.load()
            if img.width < 500 or img.height < 300:
                continue
            return img
        except Exception as e:
            log.info("presentation HF image failed (attempt %s): %s", attempt + 1, str(e)[:120])
            await asyncio.sleep(1.5)
    return None


async def _pres_ovh_image(prompt: str, seed: int, timeout: int = 45) -> Image.Image | None:
    """SDXL через OVHcloud AI Endpoints (бесплатно, 2 запроса в минуту)."""
    global _PRES_OVH_LAST
    if not PRES_OVH_IMAGE_URL:
        return None
    full = (f"{prompt}, high quality, detailed, wide composition, no text, no letters, no watermark")
    payload = {
        "prompt": full,
        "negative_prompt": "text, letters, words, watermark, logo, blurry, low quality, deformed, extra limbs",
    }
    token = os.getenv("OVH_AI_ENDPOINTS_ACCESS_TOKEN", "").strip()
    headers = {"Content-Type": "application/json", "accept": "application/octet-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with _PRES_OVH_LOCK:
        wait = _PRES_OVH_LAST + 31.0 - time.monotonic()
        if wait > 40:
            log.info("presentation OVH image skipped: rate limit")
            return None
        if wait > 0:
            await asyncio.sleep(wait)
        _PRES_OVH_LAST = time.monotonic()
        try:
            async with aiohttp.ClientSession() as sess:
                async with sess.post(PRES_OVH_IMAGE_URL, json=payload, headers=headers,
                                     timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                    if resp.status != 200:
                        log.info("presentation OVH image failed: %s", resp.status)
                        return None
                    raw = await resp.read()
            if len(raw) < 3000:
                return None
            img = Image.open(BytesIO(raw)).convert("RGB")
            img.load()
            if img.width < 400 or img.height < 400:
                return None
            return img
        except Exception as e:
            log.info("presentation OVH image failed: %s", str(e)[:120])
            return None


async def _pres_download_image(prompt: str, seed: int, timeout: int = 60) -> Image.Image | None:
    """Викимедиа → ИИ-генерация. Локальную абстракцию НИКОГДА не рисуем."""
    if not prompt:
        return None
    img = await _pres_wikimedia_image(prompt, seed, timeout=min(timeout, 20))
    if img is not None:
        return img
    img = await _pres_gemini_image(prompt, timeout=25)
    if img is not None:
        log.info("presentation image: generated by Gemini")
        return img
    img = await _pres_hf_image(prompt, seed, timeout=60)
    if img is not None:
        log.info("presentation image: generated by FLUX")
        return img
    img = await _pres_ovh_image(prompt, seed, timeout=45)
    if img is not None:
        log.info("presentation image: generated by OVH SDXL")
    return img


def _fit_cover(img: Image.Image, w: int, h: int) -> Image.Image:
    ratio = max(w / img.width, h / img.height)
    nw, nh = max(1, int(img.width * ratio + 0.5)), max(1, int(img.height * ratio + 0.5))
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
    img = img.resize((nw, nh), resample)
    left, top = (nw - w) // 2, (nh - h) // 2
    return img.crop((left, top, left + w, top + h))


def _wrap_text(draw, text: str, font, max_width: int) -> list[str]:
    words = str(text or "").split()
    lines: list[str] = []
    cur = ""
    for w in words:
        test = (cur + " " + w).strip()
        try:
            tw = draw.textlength(test, font=font)
        except Exception:
            tw = len(test) * getattr(font, "size", 20) * 0.6
        if tw <= max_width or not cur:
            cur = test
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _build_txt(plan: dict, cfg: dict) -> bytes:
    lines = [str(plan.get("title") or "Презентация").upper()]
    if plan.get("subtitle"):
        lines.append(str(plan["subtitle"]))
    lines.append("")
    for i, sl in enumerate(plan.get("slides") or [], 2):
        lines.append(f"=== Слайд {i}: {sl.get('title') or ''} ===")
        for b in sl.get("bullets") or []:
            lines.append(f"• {b}")
        if cfg.get("notes") and sl.get("notes"):
            lines.append(f"[Заметки: {sl['notes']}]")
        lines.append("")
    return "\n".join(lines).encode("utf-8")


def _build_pptx(plan: dict, cfg: dict, images: list) -> bytes:
    from pptx import Presentation
    from pptx.util import Inches, Pt
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
    from pptx.enum.shapes import MSO_SHAPE

    theme = PRES_THEMES.get(str(cfg.get("theme") or "light"), PRES_THEMES["light"])

    def rgb(c):
        return RGBColor(*c)

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    def set_bg(slide, color):
        fill = slide.background.fill
        fill.solid()
        fill.fore_color.rgb = rgb(color)

    def add_rect(slide, x, y, w, h, color):
        shp = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, x, y, w, h)
        shp.fill.solid()
        shp.fill.fore_color.rgb = rgb(color)
        shp.line.fill.background()

    def add_text(slide, text, x, y, w, h, size, color, bold=False,
                 align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP):
        tb = slide.shapes.add_textbox(x, y, w, h)
        tf = tb.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = anchor
        tf.margin_left = tf.margin_right = Pt(4)
        tf.margin_top = tf.margin_bottom = Pt(2)
        p = tf.paragraphs[0]
        p.alignment = align
        first = True
        for line in str(text).split("\n"):
            if not first:
                p = tf.add_paragraph()
                p.alignment = align
            r = p.add_run()
            r.text = line
            r.font.size = Pt(size)
            r.font.bold = bold
            r.font.color.rgb = rgb(color)
            r.font.name = "Calibri"
            first = False
        return tb

    def add_img(slide, img, x, y, w, h):
        buf = BytesIO()
        _fit_cover(img, 1100, 800).save(buf, "JPEG", quality=88)
        buf.seek(0)
        slide.shapes.add_picture(buf, x, y, w, h)

    # титульный слайд
    s = prs.slides.add_slide(blank)
    set_bg(s, theme["bg"])
    add_rect(s, 0, 0, prs.slide_width, Inches(0.18), theme["accent"])
    img0 = images[0] if (cfg.get("images") and images) else None
    text_w = Inches(7.2) if img0 is not None else prs.slide_width - Inches(1.2)
    add_text(s, plan.get("title") or "Презентация", Inches(0.7), Inches(1.7), text_w,
             Inches(2.5), 40, theme["text"], True, anchor=MSO_ANCHOR.MIDDLE)
    add_rect(s, Inches(0.75), Inches(4.4), Inches(1.6), Inches(0.08), theme["accent"])
    if plan.get("subtitle"):
        add_text(s, plan["subtitle"], Inches(0.7), Inches(4.65), text_w, Inches(1.5),
                 20, theme["muted"])
    if img0 is not None:
        add_img(s, img0, Inches(8.2), Inches(0.7), Inches(4.5), Inches(6.1))

    for idx, sl in enumerate(plan.get("slides") or [], 1):
        s = prs.slides.add_slide(blank)
        set_bg(s, theme["bg"])
        add_rect(s, 0, 0, prs.slide_width, Inches(0.12), theme["accent"])
        title_txt = sl.get("title") or f"Слайд {idx + 1}"
        add_text(s, title_txt, Inches(0.6), Inches(0.42),
                 prs.slide_width - Inches(1.2), Inches(1.0),
                 30 if len(title_txt) <= 56 else 24, theme["text"], True)
        add_rect(s, Inches(0.65), Inches(1.42), Inches(1.2), Inches(0.06), theme["accent"])
        img = images[idx] if idx < len(images) else None
        if not cfg.get("images"):
            img = None
        body_w_in = 6.8 if img is not None else 12.13
        bullets = sl.get("bullets") or []
        b_size = 11
        for cand in (20, 19, 18, 17, 16, 15, 14, 13, 12, 11):
            cpl = max(14, int(body_w_in * 72 / (cand * 0.55)))
            lines = sum(max(1, -(-len(str(b)) // cpl)) for b in bullets)
            need_h = lines * cand * 1.22 / 72 + max(0, len(bullets) - 1) * 6 / 72
            b_size = cand
            if need_h <= 5.05:
                break
        tb = s.shapes.add_textbox(Inches(0.65), Inches(1.85), Inches(body_w_in), Inches(5.1))
        tf = tb.text_frame
        tf.word_wrap = True
        for i, b in enumerate(bullets):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.space_after = Pt(max(3, b_size // 3))
            r = p.add_run()
            r.text = "• " + str(b)
            r.font.size = Pt(b_size)
            r.font.color.rgb = rgb(theme["text"])
            r.font.name = "Calibri"
        if img is not None:
            add_img(s, img, Inches(7.8), Inches(1.7), Inches(5.0), Inches(4.5))
        if cfg.get("notes") and sl.get("notes"):
            try:
                s.notes_slide.notes_text_frame.text = str(sl["notes"])
            except Exception:
                pass

    out = BytesIO()
    prs.save(out)
    return out.getvalue()


def _build_pdf(plan: dict, cfg: dict, images: list) -> bytes:
    theme = PRES_THEMES.get(str(cfg.get("theme") or "light"), PRES_THEMES["light"])
    W, H = 1280, 720
    pages = []

    def new_page():
        im = Image.new("RGB", (W, H), theme["bg"])
        return im, ImageDraw.Draw(im)

    def paste_img(im, img, x, y, w, h):
        if img is not None:
            im.paste(_fit_cover(img, w, h), (x, y))

    # титульный
    im, d = new_page()
    d.rectangle([0, 0, W, 14], fill=theme["accent"])
    img0 = images[0] if (cfg.get("images") and images) else None
    text_w = 660 if img0 is not None else W - 100
    f_title, f_sub = _pres_font(52, True), _pres_font(26)
    y = 200
    for line in _wrap_text(d, plan.get("title") or "Презентация", f_title, text_w):
        d.text((60, y), line, font=f_title, fill=theme["text"])
        y += 64
    d.rectangle([64, y + 10, 200, y + 18], fill=theme["accent"])
    y += 50
    for line in _wrap_text(d, plan.get("subtitle") or "", f_sub, text_w):
        d.text((60, y), line, font=f_sub, fill=theme["muted"])
        y += 34
    paste_img(im, img0, 760, 80, 460, 560)
    pages.append(im)

    f_h, f_b, f_num = _pres_font(36, True), _pres_font(23), _pres_font(16)
    for idx, sl in enumerate(plan.get("slides") or [], 1):
        im, d = new_page()
        d.rectangle([0, 0, W, 10], fill=theme["accent"])
        y = 40
        for line in _wrap_text(d, sl.get("title") or f"Слайд {idx + 1}", f_h, W - 110)[:2]:
            d.text((55, y), line, font=f_h, fill=theme["text"])
            y += 46
        d.rectangle([58, y + 6, 160, y + 13], fill=theme["accent"])
        y += 34
        img = images[idx] if idx < len(images) else None
        if not cfg.get("images"):
            img = None
        text_w = 640 if img is not None else W - 110
        bullets = sl.get("bullets") or []
        avail_h = max(80, (H - 45) - y)
        f_b, b_size, line_h = _pres_font(13), 13, 18
        for cand in (23, 22, 21, 20, 19, 18, 17, 16, 15, 14, 13):
            f_try = _pres_font(cand)
            total_lines = 0
            for b in bullets:
                total_lines += len(_wrap_text(d, "• " + str(b), f_try, text_w))
            lh = int(cand * 1.38)
            gap_try = max(6, cand // 2)
            total_h = total_lines * lh + max(0, len(bullets) - 1) * gap_try
            if total_h <= avail_h:
                f_b, b_size, line_h = f_try, cand, lh
                break
        gap = max(6, b_size // 2)
        indent = int(b_size * 1.05)
        for b in bullets:
            lines = _wrap_text(d, "• " + str(b), f_b, text_w)
            for j, line in enumerate(lines):
                if y > H - 40:
                    break
                d.text((62 if j == 0 else 62 + indent, y), line, font=f_b, fill=theme["text"])
                y += line_h
            y += gap
            if y > H - 40:
                break
        paste_img(im, img, 730, 120, 490, 500)
        d.text((W - 60, H - 34), str(idx + 1), font=f_num, fill=theme["muted"])
        pages.append(im)
    out = BytesIO()
    pages[0].save(out, format="PDF", save_all=True, append_images=pages[1:], resolution=96.0)
    return out.getvalue()


async def make_presentation(topic: str, cfg: dict) -> tuple[bytes | None, str, dict | None, str, str]:
    """Делает презентацию. Возвращает (данные, имя файла, план, ошибка, формат)."""
    plan, err = await ai_presentation_plan(topic, cfg)
    if not plan:
        return None, "", None, err, ""
    fmt = str(cfg.get("format") or "pptx").lower()
    if fmt not in PRES_FORMATS:
        fmt = "pptx"
    slides = plan.get("slides") or []
    images: list = [None] * (len(slides) + 1)
    if cfg.get("images") and fmt != "txt":
        prompts = [plan.get("image_prompt") or plan.get("title") or topic]
        for sl in slides:
            prompts.append(sl.get("image_prompt") or sl.get("title") or topic)
        sem = asyncio.Semaphore(3)

        async def _fetch(i: int, p: str):
            async with sem:
                img = await _pres_download_image(p, seed=1000 + i)
            return i, img

        raw = await asyncio.gather(*[_fetch(i, p) for i, p in enumerate(prompts)],
                                   return_exceptions=True)
        for item in raw:
            if isinstance(item, tuple) and item[1] is not None:
                images[item[0]] = item[1]
    if fmt == "txt":
        data = _build_txt(plan, cfg)
    elif fmt == "pdf":
        data = _build_pdf(plan, cfg, images)
    else:
        try:
            data = _build_pptx(plan, cfg, images)
        except Exception as e:
            log.warning("pptx build failed, fallback to pdf: %s", e)
            data = _build_pdf(plan, cfg, images)
            fmt = "pdf"
    safe = re.sub(r"[^\wа-яёА-ЯЁ\-]+", "_", topic.strip())[:40].strip("_") or "presentation"
    return data, f"{safe}.{fmt}", plan, "", fmt


# Совместимость со старыми вызовами/тестами
async def gemini_ask(query: str) -> tuple[str | None, str]:
    return await ai_ask(query)


# ============================================================
# CALLBACKS
# ============================================================

@dp.callback_query(F.data.startswith("menu_"))
async def menu_callback(callback: CallbackQuery):
    action = callback.data.split("_", 1)[1]
    user_id = callback.from_user.id

    if action == "instruction":
        text = INSTRUCTION_TEXT
    elif action == "functions":
        text = FUNCTIONS_TEXT
    elif action == "support":
        text = (
            "🆘 *Поддержка*\n\n"
            "Проблемы, идеи и баги — пиши разработчику.\n"
            "Команда `.help` покажет все возможности бота."
        )
    elif action == "settings":
        settings = get_user_settings(user_id)
        antimute = get_antimute(callback.message.chat.id)
        text = (
            "⚙️ *Настройки*\n\n"
            f"🌸 Кавай: {'включён' if settings['kawaii'] else 'выключен'}\n"
            f"🛡 Антимут в этом чате: {'включён' if antimute else 'выключен'}\n\n"
            "Переключай кнопками ниже."
        )
        await callback.message.edit_text(
            text, parse_mode="Markdown", reply_markup=settings_keyboard(settings["kawaii"], antimute)
        )
        await callback.answer()
        return
    else:
        text = "❌ Неизвестный раздел"

    await callback.message.edit_text(text, parse_mode="Markdown")
    await callback.answer()


@dp.callback_query(F.data == "set_kawaii")
async def set_kawaii_callback(callback: CallbackQuery):
    user_id = callback.from_user.id
    settings = get_user_settings(user_id)
    new_val = not settings["kawaii"]
    set_kawaii(user_id, new_val)
    antimute = get_antimute(callback.message.chat.id)
    await callback.message.edit_text(
        "⚙️ *Настройки*\n\n"
        f"🌸 Кавай: {'включён' if new_val else 'выключен'}\n"
        f"🛡 Антимут в этом чате: {'включён' if antimute else 'выключен'}\n\n"
        "Переключай кнопками ниже.",
        parse_mode="Markdown",
        reply_markup=settings_keyboard(new_val, antimute),
    )
    await callback.answer(f"Кавай {'включён' if new_val else 'выключен'}")


@dp.callback_query(F.data == "set_antimute")
async def set_antimute_callback(callback: CallbackQuery):
    chat_id = callback.message.chat.id
    new_val = not get_antimute(chat_id)
    set_antimute(chat_id, new_val)
    settings = get_user_settings(callback.from_user.id)
    await callback.message.edit_text(
        "⚙️ *Настройки*\n\n"
        f"🌸 Кавай: {'включён' if settings['kawaii'] else 'выключен'}\n"
        f"🛡 Антимут в этом чате: {'включён' if new_val else 'выключен'}\n\n"
        "Переключай кнопками ниже.",
        parse_mode="Markdown",
        reply_markup=settings_keyboard(settings["kawaii"], new_val),
    )
    await callback.answer(f"Антимут {'включён' if new_val else 'выключен'}")


@dp.callback_query(F.data.startswith("rps_"))
async def rps_callback(callback: CallbackQuery):
    user_choice = callback.data.split("_")[1]
    choices = {"rock": "🗿 Камень", "paper": "📄 Бумага", "scissors": "✂️ Ножницы"}
    beats = {"rock": "scissors", "paper": "rock", "scissors": "paper"}

    user_emoji = choices[user_choice]
    bot_key = random.choice(list(choices.keys()))
    bot_emoji = choices[bot_key]

    if user_choice == bot_key:
        result = "ℹ️ Ничья!"
    elif beats[user_choice] == bot_key:
        result = "🎉 Ты победил!"
    else:
        result = "😈 Я победил!"

    await callback.message.edit_text(
        f"🎮 *Результат*\n\nТы: {user_emoji}\nЯ: {bot_emoji}\n\n{result}",
        parse_mode="Markdown",
    )
    await callback.answer()


def ttt_winner(field) -> str | None:
    lines = (
        [list(row) for row in field]
        + [[field[r][c] for r in range(3)] for c in range(3)]
        + [[field[i][i] for i in range(3)], [field[i][2 - i] for i in range(3)]]
    )
    for line in lines:
        if line[0] == line[1] == line[2] and line[0] != " ":
            return line[0]
    return None


def ttt_bot_move(field) -> bool:
    for i in range(3):
        for j in range(3):
            if field[i][j] == " ":
                field[i][j] = "O"
                return True
    return False


def ttt_full(field) -> bool:
    return all(field[r][c] != " " for r in range(3) for c in range(3))


@dp.callback_query(F.data.startswith("ttt_"))
async def ttt_callback(callback: CallbackQuery):
    user_id = callback.from_user.id
    game = get_game(user_id)
    if not game or not game.get("ttt"):
        await callback.answer("❌ Игра устарела", show_alert=True)
        return

    parts = callback.data.split("_")
    try:
        i, j = int(parts[1]), int(parts[2])
    except (IndexError, ValueError):
        await callback.answer("❌ Некорректный ход", show_alert=True)
        return

    if not (0 <= i < 3 and 0 <= j < 3):
        await callback.answer("❌ Некорректный ход", show_alert=True)
        return

    field = game["ttt"]
    if field[i][j] != " ":
        await callback.answer("❌ Клетка занята", show_alert=True)
        return

    field[i][j] = "X"

    if ttt_winner(field):
        await callback.message.edit_text("🏆 Ты победил! (X)")
        delete_game(user_id)
        await callback.answer()
        return

    if ttt_full(field):
        await callback.message.edit_text("🤝 Ничья!")
        delete_game(user_id)
        await callback.answer()
        return

    ttt_bot_move(field)

    if ttt_winner(field):
        await callback.message.edit_text("🤖 Бот победил! (O)")
        delete_game(user_id)
        await callback.answer()
        return

    if ttt_full(field):
        await callback.message.edit_text("🤝 Ничья!")
        delete_game(user_id)
        await callback.answer()
        return

    keyboard = []
    for x in range(3):
        row = []
        for y in range(3):
            if field[x][y] == " ":
                row.append(InlineKeyboardButton(text="⬜", callback_data=f"ttt_{x}_{y}"))
            else:
                row.append(InlineKeyboardButton(text=field[x][y], callback_data="ignore"))
        keyboard.append(row)

    save_game(user_id, {"ttt": field})
    await callback.message.edit_text(
        "🎮 *Крестики-нолики*\nТвой ход (X):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard),
        parse_mode="Markdown",
    )
    await callback.answer()


@dp.callback_query(F.data == "ignore")
async def ignore_callback(callback: CallbackQuery):
    await callback.answer()


# ============================================================
# BATTLE CALLBACKS
# ============================================================

@dp.callback_query(F.data.startswith("bat_"))
async def battle_callback(callback: CallbackQuery):
    user_id = callback.from_user.id
    action = callback.data.split("_")[1]
    state = get_battle(user_id)
    if not state:
        await callback.answer("❌ Битва не активна", show_alert=True)
        return

    hp_player = state["hp_player"]
    hp_bot = state["hp_bot"]

    # Ход игрока
    if action == "attack":
        dmg = random.randint(10, 25)
        hp_bot = max(0, hp_bot - dmg)
        player_msg = f"⚔️ Ты атаковал на {dmg} урона!"
    elif action == "defend":
        dmg = random.randint(2, 8)
        hp_player = max(0, hp_player - dmg)
        player_msg = f"🛡 Ты защитился! Урон по тебе: {dmg}"
    elif action == "heal":
        heal = random.randint(10, 20)
        hp_player = min(100, hp_player + heal)
        hp_bot = max(0, hp_bot - random.randint(0, 5))
        player_msg = f"💚 Ты лечишься на {heal} HP!"
    else:
        await callback.answer("❌ Неизвестное действие", show_alert=True)
        return

    # Ход бота
    if hp_bot > 0 and hp_player > 0:
        bot_action = random.choice(["attack", "defend", "heal"])
        if bot_action == "attack":
            bot_dmg = random.randint(8, 20)
            hp_player = max(0, hp_player - bot_dmg)
            bot_msg = f"🤖 Бот атакует на {bot_dmg}!"
        elif bot_action == "heal":
            bot_heal = random.randint(5, 15)
            hp_bot = min(100, hp_bot + bot_heal)
            bot_msg = f"🤖 Бот лечится на {bot_heal}!"
        else:
            bot_msg = "🤖 Бот защищается!"
    else:
        bot_msg = ""

    # Проверка конца игры
    if hp_bot <= 0:
        update_fun_stats(user_id, "games_won")
        update_fun_stats(user_id, "games_played")
        delete_battle(user_id)
        await callback.message.edit_text(
            f"🏆 *Ты победил!*\n\n{player_msg}\n\n"
            f"Твоё HP: {hp_player} | HP бота: 0\n\n"
            f"`.battle` — новая битва"
        )
        await callback.answer()
        return
    if hp_player <= 0:
        update_fun_stats(user_id, "games_played")
        delete_battle(user_id)
        await callback.message.edit_text(
            f"💀 *Ты проиграл!*\n\n{player_msg}\n\n"
            f"Твоё HP: 0 | HP бота: {hp_bot}\n\n"
            f"`.battle` — новая битва"
        )
        await callback.answer()
        return

    set_battle(user_id, hp_player, hp_bot)
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⚔️ Атака", callback_data="bat_attack"),
                InlineKeyboardButton(text="🛡 Защита", callback_data="bat_defend"),
                InlineKeyboardButton(text="💚 Лечить", callback_data="bat_heal"),
            ]
        ]
    )
    await callback.message.edit_text(
        f"⚔️ *Битва*\n\n"
        f"Твоё HP: {hp_player} | HP бота: {hp_bot}\n\n"
        f"{player_msg}\n{bot_msg}\n\n"
        f"Выбери действие:",
        reply_markup=keyboard,
        parse_mode="Markdown",
    )
    await callback.answer()


# ============================================================
# ERRORS
# ============================================================

@dp.errors()
async def error_handler(event: ErrorEvent):
    log.exception("Ошибка при обработке апдейта: %s", event.exception)
    update = event.update
    try:
        if isinstance(update, Message):
            await update.answer("❌ Произошла ошибка. Попробуй ещё раз.")
        elif isinstance(update, CallbackQuery):
            await update.answer("❌ Ошибка", show_alert=True)
    except Exception:
        pass


# ============================================================
# REMINDERS LOOP
# ============================================================

async def reminders_loop():
    await asyncio.sleep(5)
    while True:
        try:
            for r in get_due_reminders():
                conn_id = get_connection(r["user_id"])
                sender = Sender(r["chat_id"], conn_id)
                try:
                    await sender.send(f"⏰ *НАПОМИНАНИЕ:* {r['reminder_text']}")
                except Exception:
                    try:
                        await bot.send_message(
                            r["user_id"], f"⏰ Напоминание: {r['reminder_text']}"
                        )
                    except Exception:
                        pass
                delete_reminder(r["user_id"], r["reminder_id"])
        except Exception as e:
            log.warning("Ошибка в цикле напоминаний: %s", e)
        await asyncio.sleep(20)

async def fullai_loop():
    """FullAI: периодически проверяет, не пора ли написать первым."""
    await asyncio.sleep(60)
    while True:
        try:
            await fullai_tick()
        except Exception as e:
            log.warning("Ошибка в цикле fullai: %s", e)
        await asyncio.sleep(60)


async def schedule_loop():
    await asyncio.sleep(10)
    while True:
        try:
            now = datetime.now()
            today_str = now.date().isoformat()
            cur_time = now.strftime("%H:%M")
            for st in get_all_schedule_users():
                user_id = st["user_id"]
                conn_id = get_connection(user_id)
                chat_id = st["chat_id"] or user_id
                sender = Sender(chat_id, conn_id)
                if st["morning_time"] == cur_time and st["last_morning"] != today_str:
                    try:
                        if st["vacation"]:
                            await sender.send("🏖 *Каникулы* — уроков нет, отдыхай!")
                        else:
                            day = now.weekday()
                            text = format_schedule_for_day(user_id, day, "🌅 Расписание на сегодня")
                            if st["changes"] and st["changes_date"] == today_str:
                                text += f"\n\n⚠️ *Изменения:* {st['changes']}"
                            await sender.send(text)
                    except Exception:
                        try:
                            await bot.send_message(user_id, "🌅 Расписание на сегодня")
                        except Exception:
                            pass
                    save_schedule_settings(user_id, last_morning=today_str)
                if st["evening_time"] == cur_time and st["last_evening"] != today_str:
                    try:
                        if st["vacation"]:
                            await sender.send("🏖 *Каникулы* — завтра отдыхаем!")
                        else:
                            day = (now + timedelta(days=1)).weekday()
                            text = format_schedule_for_day(user_id, day, "🌙 Расписание на завтра")
                            if st["changes"] and st["changes_date"] == today_str:
                                text += f"\n\n⚠️ *Изменения:* {st['changes']}"
                            await sender.send(text)
                    except Exception:
                        try:
                            await bot.send_message(user_id, "🌙 Расписание на завтра")
                        except Exception:
                            pass
                    save_schedule_settings(user_id, last_evening=today_str)
        except Exception as e:
            log.warning("Ошибка в цикле расписания: %s", e)
        await asyncio.sleep(30)


# ============================================================
# MTPROTO WEB APP (вход по номеру и коду)
# ============================================================

async def mt_web_page(request):
    from aiohttp import web
    path = os.path.join(BASE_DIR, "mtproto_webapp.html")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return web.Response(text="Web App не найден", status=500)
    return web.Response(text=text, content_type="text/html", charset="utf-8",
                        headers={"Cache-Control": "no-store"})


async def mt_web_send_code(request):
    from aiohttp import web
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Плохой запрос"}, status=400)
    user_id = _web_auth_user_id(data)
    if not user_id:
        return web.json_response(
            {"ok": False, "error": "Открой страницу через кнопку в боте: напиши .login"},
            status=403,
        )
    api_id = (os.getenv("TG_API_ID") or os.getenv("TELEGRAM_API_ID") or "").strip()
    api_hash = (os.getenv("TG_API_HASH") or os.getenv("TELEGRAM_API_HASH") or "").strip()
    if not api_id or not api_hash:
        return web.json_response({"ok": False, "error": "Не заданы TG_API_ID / TG_API_HASH"})
    digits = "".join(c for c in str(data.get("phone") or "") if c.isdigit())
    if len(digits) < 10:
        return web.json_response({"ok": False, "error": "Введи номер в формате +79001234567"})
    phone = "+" + digits
    try:
        from pyrogram import Client
    except ImportError:
        return web.json_response({"ok": False, "error": "Pyrogram не установлен на сервере"})

    await _mt_web_cleanup()
    for sid, p in list(pending_web_login.items()):
        if p["user_id"] == user_id:
            pending_web_login.pop(sid, None)
            try:
                await p["app"].disconnect()
            except Exception:
                pass

    await sync_mtproto_time(force=False)
    app = Client(f"web_{user_id}_{int(time.time())}", api_id=int(api_id),
                 api_hash=api_hash, in_memory=True)
    try:
        await asyncio.wait_for(app.connect(), timeout=25)
        sent = await asyncio.wait_for(app.send_code(phone), timeout=25)
    except Exception as e:
        msg = str(e) or type(e).__name__
        log.info("WebApp send_code fail: %s", msg[:150])
        try:
            await app.disconnect()
        except Exception:
            pass
        low = msg.upper()
        if "FLOOD" in low:
            friendly = "Telegram просит подождать. Попробуй позже."
        elif "PHONE_NUMBER_INVALID" in low:
            friendly = "Неверный номер. Проверь формат +79001234567."
        else:
            friendly = f"Не удалось отправить код ({type(e).__name__}). Проверь номер и попробуй ещё раз."
        return web.json_response({"ok": False, "error": friendly})

    sid = secrets.token_urlsafe(18)
    pending_web_login[sid] = {
        "app": app, "user_id": user_id, "phone": phone,
        "hash": sent.phone_code_hash, "ts": time.time(),
    }
    return web.json_response({"ok": True, "sid": sid})


async def mt_web_verify(request):
    from aiohttp import web
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Плохой запрос"}, status=400)
    sid = str(data.get("sid") or "")
    code = "".join(c for c in str(data.get("code") or "") if c.isdigit())
    pend = pending_web_login.get(sid)
    if not pend or time.time() - pend["ts"] > MT_LOGIN_TTL:
        if pend:
            pending_web_login.pop(sid, None)
        return web.json_response({"ok": False, "error": "Время входа вышло. Начни заново: введи номер."})
    if not code:
        return web.json_response({"ok": False, "error": "Введи код из Telegram"})
    try:
        await asyncio.wait_for(
            pend["app"].sign_in(pend["phone"], pend["hash"], code), timeout=25
        )
    except Exception as e:
        msg = str(e) or type(e).__name__
        if "SessionPasswordNeeded" in type(e).__name__ or "SESSION_PASSWORD_NEEDED" in msg.upper():
            pend["ts"] = time.time()
            return web.json_response({"ok": False, "need_password": True,
                                      "error": "Включён пароль 2FA. Введи облачный пароль."})
        if "PHONE_CODE_EXPIRED" in msg.upper():
            try:
                sent2 = await asyncio.wait_for(
                    pend["app"].resend_code(pend["phone"], pend["hash"]), timeout=20
                )
                pend["hash"] = getattr(sent2, "phone_code_hash", pend["hash"])
                pend["ts"] = time.time()
                return web.json_response({
                    "ok": False,
                    "error": "Код истёк — отправил новый код в Telegram. Введи его.",
                })
            except Exception as e2:
                log.info("WebApp resend_code fail: %s", str(e2)[:150])
        log.info("WebApp sign_in fail: %s", msg[:150])
        if "PHONE_CODE_INVALID" in msg.upper():
            return web.json_response({"ok": False, "error": "Неверный код. Проверь и попробуй снова."})
        return web.json_response({"ok": False, "error": f"Код не принят: {msg[:150]}"})
    pending_web_login.pop(sid, None)
    saved = await _mt_web_finalize(pend)
    return web.json_response({"ok": True, "saved": saved})


async def mt_web_password(request):
    from aiohttp import web
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Плохой запрос"}, status=400)
    sid = str(data.get("sid") or "")
    pwd = str(data.get("password") or "")
    pend = pending_web_login.get(sid)
    if not pend or time.time() - pend["ts"] > MT_LOGIN_TTL:
        if pend:
            pending_web_login.pop(sid, None)
        return web.json_response({"ok": False, "error": "Время входа вышло. Начни заново: введи номер."})
    if not pwd:
        return web.json_response({"ok": False, "error": "Введи облачный пароль"})
    try:
        await asyncio.wait_for(pend["app"].check_password(pwd), timeout=25)
    except Exception as e:
        msg = str(e) or type(e).__name__
        log.info("WebApp check_password fail: %s", msg[:150])
        if "PASSWORD_HASH_INVALID" in msg.upper() or "PASSWORD" in msg.upper():
            return web.json_response({"ok": False, "error": "Неверный пароль. Попробуй снова."})
        return web.json_response({"ok": False, "error": f"Пароль не принят: {msg[:150]}"})
    pending_web_login.pop(sid, None)
    saved = await _mt_web_finalize(pend)
    return web.json_response({"ok": True, "saved": saved})


# ============================================================
# MAIN
# ============================================================

async def main():
    log.info("=" * 50)
    log.info("SAVEMOD BOT запускается")
    log.info("DB: %s", DB_PATH)
    log.info("Neon: %s", "подключён" if NEON_READY else "выключен (нет DATABASE_URL)")
    log.info(
        "AI-провайдеры с ключом: %s",
        ", ".join(p["name"] for p in OPENAI_COMPAT_PROVIDERS if p["keys"]) or "нет",
    )
    log.info("Gemini: %s", ", ".join(GEMINI_MODELS))
    log.info("=" * 50)

    me = await bot.get_me()
    log.info("Авторизация OK: @%s (%s)", me.username, me.full_name)

    # Синхронизация уже подключённых бизнес-аккаунтов
    await sync_business_connections()

    asyncio.create_task(reminders_loop())
    asyncio.create_task(schedule_loop())
    asyncio.create_task(fullai_loop())
    # --- Render: веб-сервер для health-check + автопингер ---
    port = int(os.getenv("PORT", "10000"))
    from aiohttp import web
    app = web.Application()
    async def _health(request):
        return web.Response(text="OK")
    app.router.add_get("/", _health)
    app.router.add_get("/health", _health)
    app.router.add_get("/mtproto", mt_web_page)
    app.router.add_post("/mtproto/api/send_code", mt_web_send_code)
    app.router.add_post("/mtproto/api/verify", mt_web_verify)
    app.router.add_post("/mtproto/api/password", mt_web_password)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    log.info("Web server started on port %s", port)

    async def _autopinger():
        await asyncio.sleep(30)
        url = os.getenv("RENDER_EXTERNAL_URL") or f"http://127.0.0.1:{port}/"
        while True:
            try:
                async with aiohttp.ClientSession() as sess:
                    await sess.get(url, timeout=aiohttp.ClientTimeout(total=10))
            except Exception as e:
                log.warning("autopinger failed: %s", e)
            await asyncio.sleep(600)

    asyncio.create_task(_autopinger())
    await dp.start_polling(
        bot,
        allowed_updates=[
            "message",
            "callback_query",
            "business_connection",
            "business_message",
            "edited_business_message",
            "deleted_business_messages",
        ],
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Остановлено пользователем")
    except Exception:
        log.exception("Критическая ошибка")
