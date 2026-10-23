"""Оффлайн-тесты: проверяют все команды бота без обращения к Telegram."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import savemod_bot as B


class FakeUser:
    def __init__(self, uid=111, name="Тест", username="tester", is_bot=False, premium=False):
        self.id = uid
        self.first_name = name
        self.last_name = None
        self.username = username
        self.is_bot = is_bot
        self.is_premium = premium
        self.language_code = "ru"


class FakeChat:
    def __init__(self, cid=111, ctype="private"):
        self.id = cid
        self.type = ctype
        self.first_name = "Peer"
        self.last_name = None
        self.username = "peer"


class FakePhoto:
    def __init__(self):
        self.file_id = "FAKE"


class FakeReply:
    def __init__(self, text=None, from_user=None, photo=None, document=None, caption=None):
        self.text = text
        self.caption = caption
        self.from_user = from_user or FakeUser(222, "Цель")
        self.photo = photo
        self.document = document
        self.message_id = 1


class FakeMsg:
    def __init__(self, text="", reply=None, uid=111, cid=111, ctype="private"):
        self.text = text
        self.reply_to_message = reply
        self.from_user = FakeUser(uid)
        self.chat = FakeChat(cid, ctype)
        self.message_id = 99
        self.business_connection_id = None


class FakeSent:
    def __init__(self):
        self.message_id = 555


class Recorder:
    """Перехватывает отправку вместо реального API."""

    def __init__(self):
        self.sent = []
        self.edited = []
        self.media = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))
        return FakeSent()

    async def edit_message_text(self, text, **kw):
        self.edited.append((text, kw))
        return True

    async def send_dice(self, chat_id, **kw):
        self.media.append(("dice", chat_id, kw))
        return True

    async def send_animation(self, chat_id, url, **kw):
        self.media.append(("animation", chat_id, kw))
        return True

    async def send_photo(self, chat_id, **kw):
        self.media.append(("photo", chat_id, kw))
        return True

    async def delete_message(self, chat_id, message_id, **kw):
        self.media.append(("delete", chat_id, message_id))
        return True


PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
    else:
        FAIL.append(f"{name} :: {detail}")


async def run_cmd(text, reply=None, uid=111, cid=111, ctype="private"):
    rec = Recorder()
    old = B.bot
    B.bot = rec
    try:
        msg = FakeMsg(text, reply, uid, cid, ctype)
        await B.process_command(msg, uid, B.Sender(cid))
        return rec
    finally:
        B.bot = old


async def main():
    print("=" * 60)
    print("ТЕСТЫ savemod_bot")
    print("=" * 60)

    # --- базовые команды ---
    for cmd in [".help", ".menu", ".ping", ".time", ".id", ".profile", ".info", ".stats",
                ".instruction", ".functions"]:
        rec = await run_cmd(cmd)
        check(f"{cmd} отвечает", len(rec.sent) > 0, "нет отправки")

    # --- gpt без аргументов ---
    rec = await run_cmd(".gpt")
    check(".gpt без аргументов -> предупреждение",
          rec.sent and "⚠️" in rec.sent[0][1], str(rec.sent))

    # --- calc ---
    rec = await run_cmd(".calc 2+2*2")
    check(".calc считает", rec.sent and "6" in rec.sent[0][1], str(rec.sent))
    rec = await run_cmd(".calc 2**10")
    check(".calc степень", rec.sent and "1024" in rec.sent[0][1], str(rec.sent))
    rec = await run_cmd(".calc __import__('os').system('ls')")
    check(".calc блокирует код", rec.sent and "❌" in rec.sent[0][1], str(rec.sent))

    # --- note ---
    rec = await run_cmd(".note купить хлеб")
    check(".note сохраняет", rec.sent and "✅" in rec.sent[0][1], str(rec.sent))
    rec = await run_cmd(".note")
    check(".note список", rec.sent and "ЗАМЕТКИ" in rec.sent[0][1], str(rec.sent))

    # --- remind ---
    rec = await run_cmd(".remind позвонить маме 5")
    check(".remind сохраняет", rec.sent and "✅" in rec.sent[0][1], str(rec.sent))
    rec = await run_cmd(".remind")
    check(".remind список", rec.sent and "НАПОМИНАНИЯ" in rec.sent[0][1], str(rec.sent))
    rec = await run_cmd(".remind плохое abc")
    check(".remind отвергает мусор", rec.sent and "❌" in rec.sent[0][1], str(rec.sent))

    # --- форматирование (нужен reply) ---
    reply = FakeReply(text="Привет мир")
    for cmd, expect in [(".bold", "*"), (".italic", "_"), (".monospace", "`"),
                        (".underline", "__"), (".upper", "ПРИВЕТ"), (".lower", "привет"),
                        (".reverse", "рим"), (".mirror", "ɒ"), (".zalgo", "П"),
                        (".len", "10")]:
        rec = await run_cmd(cmd, reply)
        check(f"{cmd} форматирует", len(rec.sent) > 0, "нет ответа")

    rec = await run_cmd(".uwu", FakeReply(text="hello world!"))
    check(".uwu форматирует текст", len(rec.sent) > 0 and "hewwo" in rec.sent[0][1], str(rec.sent))
    check(".uwu без parse_mode (безопасный markdown)",
          rec.sent and rec.sent[0][2].get("parse_mode") is None, str(rec.sent))

    rec = await run_cmd(".kawaii on", uid=654)
    check(".kawaii on включает", len(rec.sent) > 0 and "включён" in rec.sent[0][1], str(rec.sent))
    rec = await run_cmd(".kawaii off", uid=654)
    check(".kawaii off выключает", len(rec.sent) > 0 and "выключен" in rec.sent[0][1], str(rec.sent))

    # --- kawaii: переписка сообщений ---
    rec = await run_cmd(".kawaii", FakeReply(text="hello world!"), uid=654)
    check(".kawaii на ответе переписывает сразу",
          rec.sent and "hewwo" in rec.sent[0][1], str(rec.sent))
    check(".kawaii на ответе не переключает режим",
          B.get_user_settings(654)["kawaii"] is False,
          str(B.get_user_settings(654)))
    rec = await run_cmd(".kawaii hello world", uid=654)
    check(".kawaii с текстом переписывает",
          rec.sent and "hewwo" in rec.sent[0][1], str(rec.sent))

    # --- DM: автоматическая перезапись при включённом режиме ---
    B.set_kawaii(654, True)
    rec = Recorder()
    old = B.bot
    B.bot = rec
    try:
        await B.private_kawaii_rewrite(FakeMsg("hello world!", None, 654, 654))
    finally:
        B.bot = old
    B.set_kawaii(654, False)
    check("DM кавай переписывает сообщение",
          rec.sent and "hewwo" in rec.sent[0][1], str(rec.sent))

    # --- DM: кавай выключен -> сообщение игнорируется ---
    rec = Recorder()
    old = B.bot
    B.bot = rec
    try:
        await B.private_kawaii_rewrite(FakeMsg("hello world!", None, 654, 654))
    finally:
        B.bot = old
    check("DM без кавая молчит", len(rec.sent) == 0, str(rec.sent))

    # --- DM: команды не переписываются каваем ---
    B.set_kawaii(654, True)
    rec = Recorder()
    old = B.bot
    B.bot = rec
    try:
        await B.private_kawaii_rewrite(FakeMsg(".help", None, 654, 654))
    finally:
        B.bot = old
    B.set_kawaii(654, False)
    check("DM: команды пропускаются", len(rec.sent) == 0, str(rec.sent))

    # --- .history в личке без истории -> подсказка ---
    rec = await run_cmd(".history", uid=654)
    check(".history без истории -> подсказка",
          rec.sent and "Истории пока нет" in rec.sent[0][1], str(rec.sent))
    rec = await run_cmd(".history abc", uid=654)
    check(".history с мусором -> ⚠️",
          rec.sent and "⚠️" in rec.sent[0][1], str(rec.sent))

    # --- .instant команды ---
    rec = await run_cmd(".instant on", uid=654)
    check(".instant on включает",
          rec.sent and "ВКЛЮЧЁН" in rec.sent[0][1], str(rec.sent))
    inst = B.get_instant_reply(654)
    check(".instant сохранился", inst and inst["is_active"] and inst["response"],
          str(dict(inst) if inst else None))
    rec = await run_cmd(".instant set Привет, {name}!", uid=654)
    check(".instant set меняет текст",
          rec.sent and "Ответ задан" in rec.sent[0][1], str(rec.sent))
    inst = B.get_instant_reply(654)
    check(".instant текст сохранён", inst and inst["response"] == "Привет, {name}!",
          str(dict(inst) if inst else None))
    rec = await run_cmd(".instant off", uid=654)
    check(".instant off выключает",
          rec.sent and "выключен" in rec.sent[0][1], str(rec.sent))
    inst = B.get_instant_reply(654)
    check(".instant off сохранился", inst and not inst["is_active"], str(dict(inst) if inst else None))
    rec = await run_cmd(".instant", uid=654)
    check(".instant статус", rec.sent and "выключен" in rec.sent[0][1], str(rec.sent))
    with B.db() as c:
        c.execute("DELETE FROM instant_reply WHERE user_id = 654")

    rec = await run_cmd(".bold")
    check("форматирование без reply -> ошибка", rec.sent and "❌" in rec.sent[0][1], str(rec.sent))

    # --- игры ---
    for cmd in [".flip", ".coin", ".dice", ".dart", ".basket", ".football", ".bowling",
                ".fortune", ".love", ".rps", ".roulette", ".slot", ".ttt"]:
        rec = await run_cmd(cmd)
        check(f"{cmd} работает", len(rec.sent) > 0 or len(rec.media) > 0, "нет ответа")

    rec = await run_cmd(".guess 5")
    check(".guess отвечает", len(rec.sent) > 0, "нет ответа")
    rec = await run_cmd(".guess 99")
    check(".guess валидирует диапазон", rec.sent and "❌" in rec.sent[0][1], str(rec.sent))

    # --- развлечения ---
    rec = await run_cmd(".choose да|нет")
    check(".choose работает", len(rec.sent) > 0, "нет ответа")
    rec = await run_cmd(".choose да")
    check(".choose требует |", rec.sent and "⚠️" in rec.sent[0][1], str(rec.sent))
    rec = await run_cmd(".spam тест")
    check(".spam отправляет 5", len(rec.sent) == 5, f"{len(rec.sent)}")
    rec = await run_cmd(".spam тест 3")
    check(".spam с количеством", len(rec.sent) == 3, f"{len(rec.sent)}")
    rec = await run_cmd(".typing привет")
    check(".typing работает", len(rec.sent) >= 1, "нет ответа")
    rec = await run_cmd(".trol привет мир")
    check(".trol работает", len(rec.sent) >= 2, f"{len(rec.sent)}")
    rec = await run_cmd(".compliment")
    check(".compliment работает", len(rec.sent) > 0, "нет ответа")
    rec = await run_cmd(".nk")
    check(".nk работает", len(rec.sent) > 0, "нет ответа")
    rec = await run_cmd(".gifts")
    check(".gifts работает", len(rec.sent) > 0, "нет ответа")
    rec = await run_cmd(".short", FakeReply(text="один два три четыре пять шесть семь восемь"))
    check(".short работает", len(rec.sent) > 0, "нет ответа")
    rec = await run_cmd(".reply", FakeReply(text="ответ"))
    check(".reply работает", len(rec.sent) > 0, "нет ответа")
    rec = await run_cmd(".meme")
    check(".meme шлёт анимацию", len(rec.media) == 1, str(rec.media))

    # --- утилиты ---
    rec = await run_cmd(".check", FakeReply(document=type("D", (), {"file_name": "a.txt", "file_size": 100, "mime_type": "text/plain"})()))
    check(".check работает", len(rec.sent) > 0, "нет ответа")
    rec = await run_cmd(".sw", FakeReply(text="привет"))
    check(".sw работает", len(rec.sent) > 0, "нет ответа")

    # --- защита ---
    rec = await run_cmd(".mute", FakeReply(from_user=FakeUser(222, "Цель")))
    check(".mute работает", len(rec.sent) > 0, "нет ответа")
    rec = await run_cmd(".mute")
    check(".mute без reply -> ошибка", rec.sent and "❌" in rec.sent[0][1], str(rec.sent))
    rec = await run_cmd(".unmute", FakeReply(from_user=FakeUser(222, "Цель")))
    check(".unmute работает", len(rec.sent) > 0, "нет ответа")

    # --- .mute/.unmute in a private chat without reply: target is the peer ---
    rec = await run_cmd(".mute", None, uid=111, cid=222)
    check(".mute in DM without reply works", len(rec.sent) > 0, str(rec.sent))
    check(".mute in DM mutes the peer", B.is_muted(222, 222), "no mute row")
    rec = await run_cmd(".unmute", None, uid=111, cid=222)
    check(".unmute in DM without reply unmutes", not B.is_muted(222, 222), "still muted")
    rec = await run_cmd(".mute", None, uid=111, cid=333, ctype="group")
    check(".mute in group without reply asks for reply",
          rec.sent and chr(0x274C) in rec.sent[0][1], str(rec.sent))
    rec = await run_cmd(".mute", FakeReply(from_user=FakeUser(111, "Me")), uid=111, cid=111)
    check(".mute self is blocked", rec.sent and chr(0x274C) in rec.sent[0][1], str(rec.sent))
    rec = await run_cmd(".id", None, uid=111, cid=222)
    check(".id in DM without reply -> peer id", rec.sent and "222" in rec.sent[0][1], str(rec.sent))

    # --- MTProto time offset compensation ---
    import time as _tm
    try:
        import pyrogram.session.internals.msg_id as _mid
        B.apply_mt_time_offset(120)
        got = _mid.MsgId() // (2 ** 32)
        exp = int(_tm.time() - 120)
        check("MTProto: offset is applied to msg_id", abs(got - exp) <= 2, "%s vs %s" % (got, exp))
        B.apply_mt_time_offset(0)
        got2 = _mid.MsgId() // (2 ** 32)
        exp2 = int(_tm.time())
        check("MTProto: offset resets", abs(got2 - exp2) <= 2, "%s vs %s" % (got2, exp2))
    except Exception as e:
        check("MTProto: pyrogram msg_id available", False, repr(e))
    rec = await run_cmd(".afk спать")
    check(".afk включает", len(rec.sent) > 0, "нет ответа")
    rec = await run_cmd(".afk")
    check(".afk выключает", len(rec.sent) > 0, "нет ответа")
    rec = await run_cmd(".antimute")
    check(".antimute работает", len(rec.sent) > 0, "нет ответа")

    # --- неизвестная команда ---
    rec = await run_cmd(".командакоторойнет")
    check("неизвестная команда -> подсказка",
          rec.sent and "Неизвестная" in rec.sent[0][1], str(rec.sent))

    # --- TTT: полный цикл игры ---
    rec = await run_cmd(".ttt", uid=555, cid=555)
    check(".ttt создаёт игру", len(rec.sent) > 0, "нет ответа")
    game = B.get_game(555)
    check(".ttt сохраняет поле в БД", game and "ttt" in game, str(game))

    # проверка логики победы
    win_row = [["X", "X", "X"], ["O", " ", " "], ["O", " ", " "]]
    check("ttt_winner находит победителя", B.ttt_winner(win_row) == "X", str(B.ttt_winner(win_row)))
    check("ttt_winner на ничьей = None", B.ttt_winner([["X", "O", "X"], ["X", "O", "O"], ["O", "X", " "]]) is None)
    check("ttt_winner по диагонали", B.ttt_winner([["X", "O", "O"], ["O", "X", " "], ["O", " ", "X"]]) == "X")
    check("ttt_bot_move ставит O", B.ttt_bot_move([["X", "X", "X"], [" ", " ", " "], [" ", " ", " "]]) is True)

    # --- safe_eval ---
    check("safe_eval 2+2", B.safe_eval("2+2") == 4)
    check("safe_eval 2**8", B.safe_eval("2**8") == 256)
    try:
        B.safe_eval("__import__('os').system('echo pwned')")
        check("safe_eval блокирует импорт", False, "выполнилось!")
    except Exception:
        check("safe_eval блокирует импорт", True)

    # --- Sender: работа с business_connection_id ---
    rec = Recorder()
    old = B.bot
    B.bot = rec
    try:
        s = B.Sender(123, "BCONN_XYZ")
        await s.send("тест")
        check("Sender передаёт business_connection_id",
              rec.sent[0][2].get("business_connection_id") == "BCONN_XYZ", str(rec.sent))
        s2 = B.Sender(123)
        await s2.send("тест2")
        check("Sender без business id не ломается",
              "business_connection_id" not in rec.sent[1][2], str(rec.sent))
    finally:
        B.bot = old

    # --- format_text ---
    check("format_text bold", B.format_text("x", "bold") == "*x*")
    check("format_text leet", B.format_text("test", "leet") == "7357")
    check("format_text kawaii", "💕" in B.format_text("hi!", "kawaii"))
    check("format_text kawaii меняет русский текст",
          B.format_text("кот спит", "kawaii") != "кот спит"
          and "котик" in B.format_text("кот спит", "kawaii"))
    check("format_text kawaii не ломает URL",
          "http://a.ru" in B.format_text("смотри http://a.ru", "kawaii"))

    # --- БД: настройки ---
    B.set_kawaii(777, True)
    check("настройка кавай сохраняется", B.get_user_settings(777)["kawaii"] is True)
    B.set_antimute(888, True)
    check("настройка антимута сохраняется", B.get_antimute(888) is True)
    B.set_antimute(888, False)
    check("антимут выключается", B.get_antimute(888) is False)

    # --- БД: мут ---
    B.add_muted(999, 111, 111)
    check("мут сохраняется", B.is_muted(999, 111) is True)
    B.remove_muted(999, 111)
    check("размут работает", B.is_muted(999, 111) is False)

    # --- MTProto login (.login/.code) с моком pyrogram ---
    import pyrogram as _pyrogram

    class _FakeStorage:
        def __init__(self):
            self.uid = None

        async def user_id(self):
            return self.uid

    class _FakeSentCode:
        phone_code_hash = "FAKE_CODE_HASH"

    class _FakePyroClient:
        def __init__(self, name, api_id=None, api_hash=None, **kw):
            self.name = name
            self.storage = _FakeStorage()
            self.phone = None

        async def connect(self):
            return True

        async def disconnect(self):
            return True

        async def send_code(self, phone):
            self.phone = phone
            if phone.endswith("0000"):
                raise Exception("BadRequest: PHONE_NUMBER_INVALID")
            return _FakeSentCode()

        async def sign_in(self, phone, phone_code_hash, code):
            if code == "00000":
                raise Exception("PhoneCodeInvalid")
            if code == "99999":
                raise Exception(
                    "Telegram says: [400 PHONE_CODE_EXPIRED] - The confirmation code has expired"
                )
            self.storage.uid = 42
            return True

        async def resend_code(self, phone, phone_code_hash):
            self.resent = True
            return _FakeSentCode()

    real_sync = B.sync_mtproto_time

    async def _fake_sync(force=False, timeout=8):
        return True

    B.sync_mtproto_time = _fake_sync
    real_client = getattr(_pyrogram, "Client", None)
    _pyrogram.Client = _FakePyroClient
    B.pending_mtproto_login.clear()
    saved_id = os.environ.pop("TG_API_ID", None)
    saved_hash = os.environ.pop("TG_API_HASH", None)
    try:
        rec = await run_cmd(".login +79991231234")
        check(".login без ключей -> подсказка про .mtproto",
              rec.sent and "mtproto" in rec.sent[0][1].lower(), str(rec.sent))

        os.environ["TG_API_ID"] = "12345678"
        os.environ["TG_API_HASH"] = "0123456789abcdef0123456789abcdef"

        rec = await run_cmd(".login")
        check(".login без номера -> подсказка формата",
              rec.sent and "login +" in rec.sent[0][1], str(rec.sent))

        rec = await run_cmd(".login +79991234567")
        check(".login отправляет код",
              rec.sent and "Код отправлен" in rec.sent[0][1], str(rec.sent))
        check(".login сохраняет состояние",
              111 in B.pending_mtproto_login, str(list(B.pending_mtproto_login)))

        rec = await run_cmd(".code 00000")
        check(".code неверный код -> ошибка, состояние живо",
              rec.sent and "не принят" in rec.sent[0][1]
              and 111 in B.pending_mtproto_login, str(rec.sent))

        rec = await run_cmd(".code 99999")
        check(".code истёкший код -> авто-переотправка",
              rec.sent and "новый" in rec.sent[0][1].lower()
              and 111 in B.pending_mtproto_login, str(rec.sent))

        rec = await run_cmd(".code 12345")
        check(".code верный код -> вход выполнен",
              rec.sent and "Вход выполнен" in rec.sent[0][1], str(rec.sent))
        check(".code очищает состояние", 111 not in B.pending_mtproto_login)

        rec = await run_cmd(".code 12345")
        check(".code без состояния -> начни заново",
              rec.sent and "заново" in rec.sent[0][1], str(rec.sent))

        rec = await run_cmd(".login +79991230000")
        check(".login неверный номер -> ошибка",
              rec.sent and "Не удалось отправить" in rec.sent[0][1], str(rec.sent))
    finally:
        B.sync_mtproto_time = real_sync
        if real_client is not None:
            _pyrogram.Client = real_client
        if saved_id is not None:
            os.environ["TG_API_ID"] = saved_id
        if saved_hash is not None:
            os.environ["TG_API_HASH"] = saved_hash
        B.pending_mtproto_login.clear()

    print()
    print(f"Пройдено: {len(PASS)}")
    print(f"Провалено: {len(FAIL)}")
    if FAIL:
        print()
        print("ПРОВАЛЫ:")
        for f in FAIL:
            print("  -", f)
        sys.exit(1)
    print()
    print("ВСЕ ТЕСТЫ ПРОШЛИ")


if __name__ == "__main__":
    asyncio.run(main())
