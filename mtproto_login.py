# -*- coding: utf-8 -*-
"""Локальный вход в Telegram (MTProto) для .history.

Код вводится в КОНСОЛИ, а не в чате: Telegram блокирует вход,
если код отправлен в чат (защита от передачи кода третьим лицам).

Запуск:
    python mtproto_login.py
    python mtproto_login.py +79001234567

После входа сессия сохраняется в sessions/local_login.session —
бот находит её автоматически. Затем в боте: .history 3000
"""
import asyncio
import os
import sys

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))
SESSION_PATH = os.path.join(BASE_DIR, "sessions", "local_login")


async def _save_to_neon(app) -> None:
    """Дублирует сессию в Neon (DATABASE_URL), чтобы она не терялась."""
    try:
        import neondb
        if not neondb.enabled():
            print("ℹ️ DATABASE_URL не задан — сессия только в файле.")
            return
        session_string = await app.export_session_string()
        neondb.init_schema()
        if neondb.save_mtproto_session("local_login", session_string, None):
            print("💾 Сессия сохранена в базе данных (Neon) — бот подхватит её сам.")
        else:
            print("⚠️ Не удалось сохранить сессию в базу данных.")
    except Exception as e:
        print(f"⚠️ База данных недоступна: {type(e).__name__}: {e}")


async def main() -> int:
    api_id = (os.getenv("TG_API_ID") or os.getenv("TELEGRAM_API_ID") or "").strip()
    api_hash = (os.getenv("TG_API_HASH") or os.getenv("TELEGRAM_API_HASH") or "").strip()
    if not api_id or not api_hash:
        print("❌ В .env нет TG_API_ID / TG_API_HASH.")
        print("   Получи их: https://my.telegram.org -> API development tools")
        print("   Или в боте: .mtproto <api_id> <api_hash>")
        return 1

    from pyrogram import Client
    from pyrogram.errors import SessionPasswordNeeded

    import savemod_bot as B  # переиспользуем синхронизацию времени

    print("⏱ Синхронизирую время с сервером Telegram...")
    await B.sync_mtproto_time(force=True)

    os.makedirs(os.path.dirname(SESSION_PATH), exist_ok=True)
    app = Client(SESSION_PATH, api_id=int(api_id), api_hash=api_hash)

    try:
        await app.connect()
    except Exception as e:
        print(f"❌ Не удалось подключиться: {type(e).__name__}: {e}")
        return 1

    try:
        uid = None
        try:
            uid = await app.storage.user_id()
        except Exception:
            pass
        if uid:
            me = await app.get_me()
            print(f"✅ Вход уже выполнен: {me.first_name} (@{me.username or 'no username'})")
            print(f"💾 Сессия: {SESSION_PATH}.session")
            await _save_to_neon(app)
            return 0

        phone = sys.argv[1].strip() if len(sys.argv) > 1 else input("📱 Номер (+79001234567): ").strip()
        if not phone:
            print("❌ Пустой номер.")
            return 1
        if not phone.startswith("+"):
            phone = "+" + "".join(c for c in phone if c.isdigit())

        try:
            sent = await app.send_code(phone)
        except Exception as e:
            print(f"❌ Не удалось отправить код: {type(e).__name__}: {e}")
            print("   Проверь номер и лимиты (FloodWait).")
            return 1

        print("📨 Код отправлен в Telegram (сообщение от Telegram, НЕ SMS).")
        code = input("🔑 Код: ").strip()
        try:
            await app.sign_in(phone, sent.phone_code_hash, code)
        except SessionPasswordNeeded:
            pwd = input("🔒 Пароль 2FA: ").strip()
            await app.check_password(pwd)
        except Exception as e:
            print(f"❌ Код не принят: {type(e).__name__}: {e}")
            print("   Запусти скрипт заново и введи свежий код.")
            return 1

        me = await app.get_me()
        print(f"✅ Вход выполнен: {me.first_name} (@{me.username or 'no username'})")
        print(f"💾 Сессия: {SESSION_PATH}.session")
        await _save_to_neon(app)
        print("👉 Теперь в боте: .history 3000")
        return 0
    finally:
        try:
            await app.disconnect()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
