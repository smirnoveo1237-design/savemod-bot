import asyncio
import sys
from datetime import datetime, timezone

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import savemod_bot as sb
from aiogram.types import Chat, Message, Update, User

sent = []
orig_send = sb.Sender.send
orig_dice = sb.Sender.dice
orig_photo = sb.Sender.photo
orig_edit = sb.Sender.edit


async def fake_send(self, text, **kw):
    sent.append(text)
    class M:
        message_id = 999
    return M()


async def fake_dice(self, emoji=None):
    sent.append(f"DICE:{emoji or '🎲'}")
    class M:
        message_id = 999
    return M()


async def fake_photo(self, photo, caption=None):
    sent.append(f"PHOTO:{caption}")
    class M:
        message_id = 999
    return M()


async def fake_edit(self, message_id, text, **kw):
    sent.append(text)
    class M:
        message_id = 999
    return M()


async def feed(text, uid=8502601092, chat_id=8502601092):
    msg = Message(
        message_id=1,
        date=datetime.now(timezone.utc),
        chat=Chat(id=chat_id, type="private"),
        from_user=User(id=uid, is_bot=False, first_name="Test"),
        text=text,
    )
    await sb.dp.feed_update(sb.bot, Update(update_id=1, message=msg))


async def main():
    print("=" * 55)
    print("  E2E: новые команды через диспетчер")
    print("=" * 55)

    sb.Sender.send = fake_send
    sb.Sender.dice = fake_dice
    sb.Sender.photo = fake_photo
    sb.Sender.edit = fake_edit

    tests = [
        ".funstats", ".random 1 100", ".roll 3", ".rate тест",
        ".8ball будет ли мир?", ".ship Аня Боря", ".hug", ".dance",
        ".flip", ".joke", ".quote", ".math", ".wordle", ".hangman",
        ".memory", ".battle", ".auto", ".auto set Привет!",
        ".auto on", ".auto off", ".deleted", ".horoscope лев",
        ".currency 100 usd", ".qr hello", ".timer 1", ".urban python",
        ".slap", ".wink", ".cry", ".clap", ".laugh",
    ]

    ok = 0
    fail = 0
    for t in tests:
        sent.clear()
        try:
            await feed(t)
            resp = sent[0][:60] if sent else "(нет ответа)"
            print(f"  ✅ {t} -> {resp}")
            ok += 1
        except Exception as e:
            import traceback
            print(f"  ❌ {t} -> {type(e).__name__}: {e}")
            for line in traceback.format_exc().splitlines()[-3:]:
                print(f"        {line}")
            fail += 1

    # Cleanup test data
    with sb.db() as c:
        c.execute("DELETE FROM fun_stats WHERE user_id = 8502601092")
        c.execute("DELETE FROM autoresponder WHERE chat_id = 8502601092")
        c.execute("DELETE FROM wordle_state WHERE user_id = 8502601092")
        c.execute("DELETE FROM hangman_state WHERE user_id = 8502601092")
        c.execute("DELETE FROM memory_state WHERE user_id = 8502601092")
        c.execute("DELETE FROM battle_state WHERE user_id = 8502601092")
        c.execute("DELETE FROM games WHERE user_id = 8502601092")

    sb.Sender.send = orig_send
    sb.Sender.dice = orig_dice
    sb.Sender.photo = orig_photo
    sb.Sender.edit = orig_edit

    print()
    print(f"Пройдено: {ok}")
    print(f"Провалено: {fail}")
    if fail == 0:
        print("E2E ПРОЙДЕН")
    else:
        print("E2E ПРОВАЛЕН")
        sys.exit(1)


asyncio.run(main())
