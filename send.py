import asyncio
import os
import random
import sqlite3
import sys
from datetime import datetime

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from dotenv import load_dotenv
from pyrogram import Client, errors

# --- Кодировка вывода (иначе падает на Windows cp1251) ---
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "autosender.db")
SESSIONS_DIR = os.path.join(BASE_DIR, "sessions")
os.makedirs(SESSIONS_DIR, exist_ok=True)

BOT_TOKEN = os.getenv("SENDER_BOT_TOKEN") or os.getenv("BOT_TOKEN")
OWNER_IDS = {
    int(x.strip())
    for x in os.getenv("ADMIN_IDS", os.getenv("ADMIN_ID", "")).split(",")
    if x.strip().lstrip("-").isdigit()
}
TARGET_CHAT_ID = int(os.getenv("TARGET_CHAT_ID", "0") or 0)

if not BOT_TOKEN:
    raise SystemExit("SENDER_BOT_TOKEN (или BOT_TOKEN) не задан в .env")
if not OWNER_IDS:
    raise SystemExit("ADMIN_IDS не задан в .env")
if not TARGET_CHAT_ID:
    raise SystemExit("TARGET_CHAT_ID не задан в .env")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())


class AuthStates(StatesGroup):
    waiting_phone = State()
    waiting_code = State()
    waiting_password = State()


class SetupStates(StatesGroup):
    waiting_for_interval = State()
    waiting_for_message = State()


# ============================================================
# DB
# ============================================================

def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS user_sessions (
                user_id       INTEGER PRIMARY KEY,
                session_string TEXT,
                phone         TEXT,
                created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS config (
                user_id          INTEGER PRIMARY KEY,
                chat_id          INTEGER,
                interval_minutes INTEGER,
                message          TEXT,
                random_enabled   INTEGER DEFAULT 0,
                random_position  TEXT DEFAULT 'start',
                enabled          INTEGER DEFAULT 1,
                created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )


init_db()


def save_session_string(user_id: int, session_string: str):
    with db() as c:
        c.execute(
            "REPLACE INTO user_sessions (user_id, session_string) VALUES (?, ?)",
            (user_id, session_string),
        )


def get_session_string(user_id: int):
    with db() as c:
        row = c.execute(
            "SELECT session_string FROM user_sessions WHERE user_id = ?", (user_id,)
        ).fetchone()
        return row["session_string"] if row else None


def delete_session_string(user_id: int):
    with db() as c:
        c.execute("DELETE FROM user_sessions WHERE user_id = ?", (user_id,))


def has_session(user_id: int) -> bool:
    return get_session_string(user_id) is not None


def save_config(
    user_id: int,
    chat_id: int,
    interval: int,
    message: str,
    random_enabled: int = 0,
    random_pos: str = "start",
):
    with db() as c:
        c.execute(
            "REPLACE INTO config (user_id, chat_id, interval_minutes, message, "
            "random_enabled, random_position, enabled) VALUES (?, ?, ?, ?, ?, ?, 1)",
            (user_id, chat_id, interval, message, random_enabled, random_pos),
        )


def get_config(user_id: int):
    with db() as c:
        return c.execute(
            "SELECT chat_id, interval_minutes, message, random_enabled, random_position "
            "FROM config WHERE user_id = ? AND enabled = 1",
            (user_id,),
        ).fetchone()


def delete_config(user_id: int):
    with db() as c:
        c.execute("DELETE FROM config WHERE user_id = ?", (user_id,))


# ============================================================
# PYROGRAM
# ============================================================

active_clients: dict[int, Client] = {}


def get_client(user_id: int) -> Client:
    if user_id in active_clients:
        return active_clients[user_id]
    session_path = os.path.join(SESSIONS_DIR, str(user_id))
    session_string = get_session_string(user_id)
    client = (
        Client(session_path, session_string=session_string)
        if session_string
        else Client(session_path)
    )
    active_clients[user_id] = client
    return client


PHRASES_START = [
    "Привет всем! 👋", "Здравствуйте! 🌟", "Всем привет! 🔥",
    "Добрый день! ☀️", "Всем салют! 🎉",
]
PHRASES_END = [
    "Как дела? 😊", "Что нового? 👀", "Всем удачи! 💪",
    "Хорошего дня! ☀️", "До связи! 📱",
]


def build_message(message: str, random_enabled: int, random_pos: str) -> str:
    msg = message
    if random_enabled:
        if random_pos == "start":
            msg = f"{random.choice(PHRASES_START)}\n\n{msg}"
        else:
            msg = f"{msg}\n\n{random.choice(PHRASES_END)}"
    if msg.startswith("[TIME]"):
        msg = f"🕐 {datetime.now().strftime('%H:%M:%S')}"
    elif msg.startswith("[DATE]"):
        msg = f"📅 {datetime.now().strftime('%d.%m.%Y')}"
    return msg


async def auto_sender(user_id, chat_id, interval, message, random_enabled=0, random_pos="start"):
    task_id = f"task_{user_id}"
    active_tasks[user_id] = task_id
    client = get_client(user_id)

    try:
        if not client.is_connected:
            await client.start()
    except Exception as e:
        print(f"[!] Клиент {user_id} не запустился: {e}")
        active_tasks.pop(user_id, None)
        return

    while active_tasks.get(user_id) == task_id:
        try:
            text = build_message(message, random_enabled, random_pos)
            await client.send_message(
                chat_id=chat_id,
                text=f"🤖 *Автосообщение*\n\n{text}\n\n⏱ {datetime.now().strftime('%H:%M:%S')}",
                parse_mode="Markdown",
            )
            print(f"[+] Отправлено в {chat_id}")
        except errors.FloodWait as e:
            print(f"[~] FloodWait: {e.value}s")
            await asyncio.sleep(e.value)
        except Exception as e:
            print(f"[!] Ошибка отправки: {e}")

        await asyncio.sleep(interval * 60 + random.randint(30, 60))


active_tasks: dict[int, str] = {}


# ============================================================
# KEYBOARDS
# ============================================================

def main_menu(user_id: int, random_enabled: bool = False, random_pos: str = "start"):
    pos = "в начало" if random_pos == "start" else "в конец"
    rnd = "Вкл" if random_enabled else "Выкл"
    sess = "Подключён" if has_session(user_id) else "Не подключён"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"🔑 Аккаунт: {sess}", callback_data="auth")],
            [InlineKeyboardButton(text="⚙️ Настроить автоотправку", callback_data="setup")],
            [InlineKeyboardButton(text=f"🎲 Рандом: {rnd}", callback_data="toggle_random")],
            [InlineKeyboardButton(text=f"📍 Позиция: {pos}", callback_data="toggle_position")],
            [InlineKeyboardButton(text="⏸ Остановить", callback_data="stop")],
            [InlineKeyboardButton(text="📊 Статус", callback_data="status")],
            [InlineKeyboardButton(text="🗑 Удалить настройки", callback_data="delete")],
            [InlineKeyboardButton(text="🔄 Тестовое сообщение", callback_data="test")],
        ]
    )


def confirm_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Да, начать", callback_data="confirm_start"),
                InlineKeyboardButton(text="❌ Отмена", callback_data="cancel"),
            ]
        ]
    )


def auth_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 Переподключить", callback_data="auth_reconnect"),
                InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_auth"),
            ]
        ]
    )


def is_owner(user_id: int) -> bool:
    return user_id in OWNER_IDS


# ============================================================
# HANDLERS
# ============================================================

@dp.message(Command("start"))
async def cmd_start(message: Message):
    if message.chat.type != "private":
        return
    user_id = message.from_user.id
    if not is_owner(user_id):
        await message.answer("❌ Нет доступа")
        return

    cfg = get_config(user_id)
    if cfg:
        chat_id, interval, msg, rnd, pos = cfg
        status = f"Активен\n📨 Чат: `{chat_id}`\n⏱ Каждые {interval} мин"
    else:
        rnd, pos = 0, "start"
        status = "Не активен"

    await message.answer(
        "🤖 *AutoSender Bot*\n\n"
        f"📊 Статус: {status}\n"
        f"🎲 Рандом: {'Вкл' if rnd else 'Выкл'}\n"
        f"📍 Позиция: {'в начало' if pos == 'start' else 'в конец'}\n\n"
        f"🔑 Аккаунт: {'Подключён' if has_session(user_id) else 'Не подключён'}\n\n"
        "📝 Настройка — кнопками ниже",
        reply_markup=main_menu(user_id, bool(rnd), pos),
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "auth")
async def cb_auth(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    user_id = callback.from_user.id
    if not is_owner(user_id):
        return
    if has_session(user_id):
        await callback.message.edit_text(
            "🔑 Аккаунт уже подключён. Переподключить?", reply_markup=auth_keyboard()
        )
        return
    await callback.message.edit_text(
        "📱 *Шаг 1: Введи номер телефона*\n\nФормат: `+79001234567`", parse_mode="Markdown"
    )
    await state.set_state(AuthStates.waiting_phone)


@dp.message(AuthStates.waiting_phone)
async def process_phone(message: Message, state: FSMContext):
    user_id = message.from_user.id
    if not is_owner(user_id):
        return
    phone = message.text.strip()
    if not phone.startswith("+"):
        await message.answer("❌ Формат: `+79001234567`", parse_mode="Markdown")
        return
    await state.update_data(phone=phone)
    client = get_client(user_id)
    try:
        await client.connect()
        await client.send_code(phone)
        await client.disconnect()
        await message.answer("📱 *Шаг 2: Введи код подтверждения*", parse_mode="Markdown")
        await state.set_state(AuthStates.waiting_code)
    except Exception as e:
        await message.answer(f"❌ {e}")
        await state.clear()


@dp.message(AuthStates.waiting_code)
async def process_code(message: Message, state: FSMContext):
    user_id = message.from_user.id
    if not is_owner(user_id):
        return
    data = await state.get_data()
    phone = data.get("phone")
    code = message.text.strip()
    client = get_client(user_id)
    try:
        await client.connect()
        await client.sign_in(phone, code)
        save_session_string(user_id, client.export_session_string())
        await client.disconnect()
        await message.answer("✅ Аккаунт подключён!", reply_markup=main_menu(user_id))
        await state.clear()
    except errors.SessionPasswordNeeded:
        await message.answer("🔐 Введи пароль двухфакторной аутентификации:")
        await state.set_state(AuthStates.waiting_password)
    except Exception as e:
        await message.answer(f"❌ {e}")


@dp.message(AuthStates.waiting_password)
async def process_password(message: Message, state: FSMContext):
    user_id = message.from_user.id
    if not is_owner(user_id):
        return
    client = get_client(user_id)
    try:
        await client.check_password(message.text.strip())
        save_session_string(user_id, client.export_session_string())
        await client.disconnect()
        await message.answer("✅ Аккаунт подключён!", reply_markup=main_menu(user_id))
        await state.clear()
    except Exception as e:
        await message.answer(f"❌ {e}")


@dp.callback_query(F.data == "auth_reconnect")
async def cb_auth_reconnect(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    user_id = callback.from_user.id
    if not is_owner(user_id):
        return
    delete_session_string(user_id)
    active_clients.pop(user_id, None)
    await callback.message.edit_text("📱 Введи номер телефона:")
    await state.set_state(AuthStates.waiting_phone)


@dp.callback_query(F.data == "cancel_auth")
async def cb_cancel_auth(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    user_id = callback.from_user.id
    await state.clear()
    await callback.message.edit_text("❌ Отменено", reply_markup=main_menu(user_id))


@dp.callback_query(F.data == "setup")
async def cb_setup(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    user_id = callback.from_user.id
    if not is_owner(user_id):
        return
    if not has_session(user_id):
        await callback.message.edit_text("❌ Сначала подключи аккаунт")
        return
    await state.update_data(chat_id=TARGET_CHAT_ID)
    await callback.message.edit_text(
        "⏱ *Шаг 1/2: Интервал в минутах*\n\nПример: `5` — каждые 5 минут (+30–60 сек рандом)",
        parse_mode="Markdown",
    )
    await state.set_state(SetupStates.waiting_for_interval)


@dp.message(SetupStates.waiting_for_interval)
async def process_interval(message: Message, state: FSMContext):
    user_id = message.from_user.id
    if not is_owner(user_id):
        return
    try:
        interval = int(message.text.strip())
        if not 1 <= interval <= 1440:
            raise ValueError
    except ValueError:
        await message.answer("❌ От 1 до 1440 минут")
        return
    await state.update_data(interval=interval)
    await message.answer(
        "📝 *Шаг 2/2: Текст сообщения*\n\n💡 Теги: `[TIME]` — время, `[DATE]` — дата",
        parse_mode="Markdown",
    )
    await state.set_state(SetupStates.waiting_for_message)


@dp.message(SetupStates.waiting_for_message)
async def process_message(message: Message, state: FSMContext):
    user_id = message.from_user.id
    if not is_owner(user_id):
        return
    msg_text = message.text.strip()
    if not msg_text:
        await message.answer("❌ Пусто")
        return
    await state.update_data(message=msg_text)
    data = await state.get_data()
    await message.answer(
        f"📋 *Проверь:*\n\n📨 Чат: `{data['chat_id']}`\n⏱ Интервал: {data['interval']} мин\n📝 {msg_text[:100]}",
        reply_markup=confirm_keyboard(),
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "confirm_start")
async def cb_confirm_start(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    user_id = callback.from_user.id
    if not is_owner(user_id):
        return
    if not has_session(user_id):
        await callback.message.edit_text("❌ Подключи аккаунт")
        await state.clear()
        return
    data = await state.get_data()
    chat_id = data.get("chat_id") or TARGET_CHAT_ID
    interval = data.get("interval")
    message_text = data.get("message")
    if not interval or not message_text:
        await callback.message.edit_text("❌ Нет данных, начни заново")
        await state.clear()
        return

    cfg = get_config(user_id)
    rnd = cfg[3] if cfg else 0
    pos = cfg[4] if cfg else "start"
    save_config(user_id, chat_id, interval, message_text, rnd, pos)
    active_tasks.pop(user_id, None)
    asyncio.create_task(auto_sender(user_id, chat_id, interval, message_text, rnd, pos))

    await callback.message.edit_text(
        f"✅ *Автоотправка запущена!*\n\n📨 Чат: `{chat_id}`\n⏱ Каждые {interval} мин",
        reply_markup=main_menu(user_id, bool(rnd), pos),
        parse_mode="Markdown",
    )
    await state.clear()


@dp.callback_query(F.data == "toggle_random")
async def cb_toggle_random(callback: CallbackQuery):
    await callback.answer()
    user_id = callback.from_user.id
    if not is_owner(user_id):
        return
    cfg = get_config(user_id)
    if not cfg:
        await callback.message.edit_text("❌ Сначала настрой автоотправку")
        return
    chat_id, interval, message_text, rnd, pos = cfg
    new_rnd = 0 if rnd else 1
    save_config(user_id, chat_id, interval, message_text, new_rnd, pos)
    await callback.message.edit_text(
        f"🎲 Рандом: {'Вкл' if new_rnd else 'Выкл'}", reply_markup=main_menu(user_id, bool(new_rnd), pos)
    )


@dp.callback_query(F.data == "toggle_position")
async def cb_toggle_position(callback: CallbackQuery):
    await callback.answer()
    user_id = callback.from_user.id
    if not is_owner(user_id):
        return
    cfg = get_config(user_id)
    if not cfg:
        await callback.message.edit_text("❌ Сначала настрой автоотправку")
        return
    chat_id, interval, message_text, rnd, pos = cfg
    new_pos = "end" if pos == "start" else "start"
    save_config(user_id, chat_id, interval, message_text, rnd, new_pos)
    await callback.message.edit_text(
        f"📍 Позиция: {'в начало' if new_pos == 'start' else 'в конец'}",
        reply_markup=main_menu(user_id, bool(rnd), new_pos),
    )


@dp.callback_query(F.data == "stop")
async def cb_stop(callback: CallbackQuery):
    await callback.answer()
    user_id = callback.from_user.id
    if not is_owner(user_id):
        return
    active_tasks.pop(user_id, None)
    await callback.message.edit_text("⏸ Остановлено", reply_markup=main_menu(user_id))


@dp.callback_query(F.data == "status")
async def cb_status(callback: CallbackQuery):
    await callback.answer()
    user_id = callback.from_user.id
    if not is_owner(user_id):
        return
    cfg = get_config(user_id)
    if cfg:
        chat_id, interval, message_text, rnd, pos = cfg
        text = (
            "📊 *Статус*\n\n"
            f"🟢 {'Активен' if user_id in active_tasks else 'Настроен, но не запущен'}\n"
            f"📨 Чат: `{chat_id}`\n⏱ {interval} мин\n📝 {message_text[:50]}\n"
            f"🎲 {'Вкл' if rnd else 'Выкл'}\n📍 {'начало' if pos == 'start' else 'конец'}\n\n"
            f"🔑 Аккаунт: {'🟢' if has_session(user_id) else '🔴'}"
        )
    else:
        text = f"🔴 Не настроен\n\n🔑 Аккаунт: {'🟢' if has_session(user_id) else '🔴'}"
    await callback.message.edit_text(text, reply_markup=main_menu(user_id), parse_mode="Markdown")


@dp.callback_query(F.data == "delete")
async def cb_delete(callback: CallbackQuery):
    await callback.answer()
    user_id = callback.from_user.id
    if not is_owner(user_id):
        return
    active_tasks.pop(user_id, None)
    delete_config(user_id)
    await callback.message.edit_text("🗑 Настройки удалены", reply_markup=main_menu(user_id))


@dp.callback_query(F.data == "cancel")
async def cb_cancel(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    user_id = callback.from_user.id
    if not is_owner(user_id):
        return
    await state.clear()
    await callback.message.edit_text("❌ Отменено", reply_markup=main_menu(user_id))


@dp.callback_query(F.data == "test")
async def cb_test(callback: CallbackQuery):
    await callback.answer()
    user_id = callback.from_user.id
    if not is_owner(user_id):
        return
    cfg = get_config(user_id)
    if not cfg:
        await callback.message.edit_text("❌ Сначала настрой автоотправку")
        return
    if not has_session(user_id):
        await callback.message.edit_text("❌ Подключи аккаунт")
        return
    chat_id, interval, message_text, rnd, pos = cfg
    client = get_client(user_id)
    try:
        if not client.is_connected:
            await client.start()
        text = build_message(message_text, rnd, pos)
        await client.send_message(
            chat_id=chat_id,
            text=f"🧪 *Тест*\n\n{text}\n\n⏱ {datetime.now().strftime('%H:%M:%S')}",
            parse_mode="Markdown",
        )
        await callback.message.edit_text("✅ Тестовое отправлено!", reply_markup=main_menu(user_id))
    except Exception as e:
        await callback.message.edit_text(f"❌ {e}")


# ============================================================
# MAIN
# ============================================================

async def main():
    print("=" * 50)
    print("🤖 AUTOSENDER BOT")
    print(f"📁 DB: {DB_PATH}")
    print(f"📁 Sessions: {SESSIONS_DIR}")
    print(f"👥 Админы: {sorted(OWNER_IDS)}")
    print(f"🎯 Чат: {TARGET_CHAT_ID}")
    print("=" * 50)
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Остановлено")
