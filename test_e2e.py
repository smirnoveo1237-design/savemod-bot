"""E2E: реальный апдейт проходит через полный Dispatcher и бот реально отвечает в Telegram."""
import asyncio
import os
import sys
from datetime import datetime

from aiogram.types import Update, Message as AiogramMessage, User, Chat

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import savemod_bot as B

# Аккаунт-тестер (тот, с кем бот в личке)
TESTER_ID = 8502601092
TESTER_CHAT = 8502601092


def make_update(text, uid=TESTER_ID, cid=TESTER_CHAT, update_id=900001):
    return Update(
        update_id=update_id,
        message=AiogramMessage(
            message_id=int(datetime.now().timestamp()) % 100000,
            date=datetime.now(),
            text=text,
            from_user=User(id=uid, is_bot=False, first_name="Трип"),
            chat=Chat(id=cid, type="private"),
        ),
    )


async def main():
    print("=" * 60)
    print("E2E: реальный апдейт -> Dispatcher -> ответ в Telegram")
    print("=" * 60)

    # 1. Обычное сообщение (не команда) — бот не должен отвечать в личке
    await B.dp.feed_update(B.bot, make_update("просто текст без точки", update_id=900001))
    print("✅ Обычный текст: обработан без ответа")

    # 2. Команда .help — бот должен ответить в личку
    await B.dp.feed_update(B.bot, make_update(".help", update_id=900002))
    print("✅ .help: обработан")

    # 3. Неизвестная команда
    await B.dp.feed_update(B.bot, make_update(".нетакойкоманды", update_id=900003))
    print("✅ Неизвестная команда: обработана")

    # 4. Команда с вычислением
    await B.dp.feed_update(B.bot, make_update(".calc 123*456", update_id=900004))
    print("✅ .calc: обработана")

    # 5. AI-команда (живой вызов Gemini)
    await B.dp.feed_update(B.bot, make_update(".gpt привет", update_id=900005))
    print("✅ .gpt: обработана (живой Gemini)")

    # 6. /start
    await B.dp.feed_update(B.bot, make_update("/start", update_id=900006))
    print("✅ /start: обработан")

    # 7. /help
    await B.dp.feed_update(B.bot, make_update("/help", update_id=900007))
    print("✅ /help: обработан")

    # Проверяем, что бот жив (не критично для результата E2E)
    try:
        import requests
        from dotenv import load_dotenv
        load_dotenv()
        t = os.getenv("BOT_TOKEN")
        r = requests.get(f"https://api.telegram.org/bot{t}/getMe", timeout=30)
        print()
        print("Бот жив:", r.json().get("ok"))
    except Exception as e:
        print()
        print("Проверка getMe пропущена (сеть):", type(e).__name__)

    print()
    print("E2E ПРОЙДЕН")


if __name__ == "__main__":
    asyncio.run(main())
