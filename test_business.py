"""Тесты Business-режима и личного чата: маршрутизация, права, AFK, мут."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import savemod_bot as B


class FakeUser:
    def __init__(self, uid, name="Юзер", username="u"):
        self.id = uid
        self.first_name = name
        self.last_name = None
        self.username = username
        self.is_bot = False
        self.is_premium = False
        self.language_code = "ru"


class FakeChat:
    def __init__(self, cid):
        self.id = cid
        self.type = "private"
        self.first_name = "Peer"
        self.last_name = None
        self.username = "peer"


class FakeMsg:
    def __init__(self, text, uid, cid, conn_id="CONN_1", reply=None):
        self.text = text
        self.from_user = FakeUser(uid)
        self.chat = FakeChat(cid)
        self.message_id = 77
        self.business_connection_id = conn_id
        self.reply_to_message = reply


class FakeSent:
    message_id = 555


class Recorder:
    def __init__(self):
        self.sent = []
        self.deleted = []
        self.edited = []
        self.media = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))
        return FakeSent()

    async def edit_message_text(self, text, **kw):
        self.edited.append((text, kw))
        return True

    async def send_dice(self, chat_id, **kw):
        self.media.append(("dice", chat_id))
        return True

    async def send_animation(self, chat_id, url, **kw):
        self.media.append(("animation", chat_id))
        return True

    async def send_photo(self, chat_id, **kw):
        self.media.append(("photo", chat_id))
        return True

    async def delete_message(self, chat_id, message_id, **kw):
        self.deleted.append((chat_id, message_id))
        return True

    async def __call__(self, method, **kw):
        """Поддержка bot(DeleteBusinessMessages(...))."""
        name = type(method).__name__
        if name == "DeleteBusinessMessages":
            for mid in getattr(method, "message_ids", []):
                self.deleted.append((getattr(method, "business_connection_id", None), mid))
            return True
        return None


PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
    else:
        FAIL.append(f"{name} :: {detail}")


OWNER = 500
PEER = 600
CHAT = 700


async def biz(text, uid, reply=None, conn_id="CONN_1"):
    rec = Recorder()
    old = B.bot
    B.bot = rec
    try:
        await B.on_business_message(FakeMsg(text, uid, CHAT, conn_id, reply))
        return rec
    finally:
        B.bot = old


async def biz_private(text, uid, peer_id, reply=None):
    rec = Recorder()
    old = B.bot
    B.bot = rec
    try:
        await B.on_business_message(FakeMsg(text, uid, peer_id, "CONN_1", reply))
        return rec
    finally:
        B.bot = old


async def priv(text):
    rec = Recorder()
    old = B.bot
    B.bot = rec
    try:
        await B.private_dot_command(FakeMsg(text, OWNER, OWNER, None))
        return rec
    finally:
        B.bot = old


async def main():
    print("=" * 60)
    print("ТЕСТЫ Business-режима и личного чата")
    print("=" * 60)

    B.save_connection(OWNER, "CONN_1")

    # --- Владелец: команда обрабатывается ---
    rec = await biz(".help", OWNER)
    check("команда владельца обрабатывается", len(rec.sent) > 0, "нет ответа")
    check("владелец — business_connection_id передан",
          rec.sent and rec.sent[0][2].get("business_connection_id") == "CONN_1", str(rec.sent))

    # --- Чужой пользователь: команда НЕ обрабатывается ---
    rec = await biz(".help", PEER)
    check("чужая команда игнорируется", len(rec.sent) == 0, str(rec.sent))

    # --- Чужой текст: бот молчит (без AFK/антимута) ---
    rec = await biz("просто текст", PEER)
    check("чужой текст без реакции", len(rec.sent) == 0, str(rec.sent))

    # --- AFK владельца: собеседнику отвечаем ---
    B.set_afk(OWNER, "сплю")
    rec = await biz("ты тут?", PEER)
    check("AFK владельца -> ответ собеседнику",
          len(rec.sent) > 0 and "AFK" in rec.sent[0][1], str(rec.sent))
    check("AFK-ответ с business_connection_id",
          rec.sent and rec.sent[0][2].get("business_connection_id") == "CONN_1", str(rec.sent))
    B.remove_afk(OWNER)

    # --- Мут: сообщение замученного удаляется ---
    B.add_muted(PEER, CHAT, OWNER)
    rec = await biz("я замучен", PEER)
    check("мут удаляет сообщение", len(rec.deleted) == 1, str(rec.deleted))
    check("мут не отправляет ответ", len(rec.sent) == 0, str(rec.sent))
    B.remove_muted(PEER, CHAT)

    # --- .mute without reply in a private chat: target is the peer ---
    rec = await biz_private(".mute", OWNER, PEER)
    check("mute without reply in DM: confirmation", len(rec.sent) > 0, str(rec.sent))
    check("mute without reply in DM: peer muted", B.is_muted(PEER, PEER), "no mute row")
    rec = await biz_private("spam", PEER, PEER)
    check("mute without reply in DM: message deleted", len(rec.deleted) == 1, str(rec.deleted))
    rec = await biz_private(".unmute", OWNER, PEER)
    check("unmute without reply in DM: unmuted", not B.is_muted(PEER, PEER), "still muted")

    # --- Мут не применяется к владельцу ---
    B.add_muted(OWNER, CHAT, OWNER)
    rec = await biz(".help", OWNER)
    check("мут владельца не блокирует команды", len(rec.sent) > 0, str(rec.sent))
    B.remove_muted(OWNER, CHAT)

    # --- Антимут: сообщение дублируется ---
    B.set_antimute(CHAT, True)
    rec = await biz("дубль", PEER)
    check("антимут дублирует", len(rec.sent) == 2, f"{len(rec.sent)}")
    B.set_antimute(CHAT, False)

    # --- Команда владельца не дублируется антимутом ---
    B.set_antimute(CHAT, True)
    rec = await biz(".ping", OWNER)
    check("антимут не дублирует команды", len(rec.sent) <= 1, f"{len(rec.sent)}")
    B.set_antimute(CHAT, False)

    # --- Кавай-режим владельца ---
    B.set_kawaii(OWNER, True)
    rec = await biz("hello world!", OWNER)
    check("кавай переписывает сообщение",
          len(rec.sent) > 0 and "hewwo" in rec.sent[0][1], str(rec.sent))
    check("кавай удаляет оригинал", len(rec.deleted) == 1, str(rec.deleted))
    check("кавай отправлен без parse_mode",
          rec.sent and rec.sent[0][2].get("parse_mode") is None, str(rec.sent))
    B.set_kawaii(OWNER, False)

    # --- Кавай без прав на удаление: фоллбэк-ответом ---
    class NoRightsRecorder(Recorder):
        async def __call__(self, method, **kw):
            if type(method).__name__ == "DeleteBusinessMessages":
                return None  # имитация отказа: прав на удаление нет
            return await super().__call__(method, **kw)

    B.set_kawaii(OWNER, True)
    rec = NoRightsRecorder()
    old = B.bot
    B.bot = rec
    try:
        await B.on_business_message(FakeMsg("hello world!", OWNER, CHAT, "CONN_1", None))
    finally:
        B.bot = old
    B.set_kawaii(OWNER, False)
    check("кавай без прав: текст всё равно исправлен",
          rec.sent and "hewwo" in rec.sent[0][1], str(rec.sent))
    check("кавай без прав: отправлено ответом на оригинал",
          rec.sent and rec.sent[0][2].get("reply_to_message_id") == 77,
          str(rec.sent))

    # --- Неизвестное подключение: никто не является владельцем ---
    rec = await biz(".help", OWNER, conn_id="CONN_UNKNOWN")
    check("неизвестный conn_id -> команда не выполняется", len(rec.sent) == 0, str(rec.sent))

    # --- Личный чат: команда работает ---
    rec = await priv(".help")
    check("личный чат: команда работает", len(rec.sent) > 0, "нет ответа")
    check("личный чат: без business_connection_id",
          rec.sent and "business_connection_id" not in rec.sent[0][2], str(rec.sent))

    # --- Личный чат: не команда — игнор ---
    rec = await priv("просто текст")
    check("личный чат: обычный текст игнорируется", len(rec.sent) == 0, str(rec.sent))

    # --- get_owner_by_connection ---
    check("get_owner_by_connection находит владельца", B.get_owner_by_connection("CONN_1") == OWNER)
    check("get_owner_by_connection на неизвестном = None", B.get_owner_by_connection("NOPE") is None)
    check("get_owner_by_connection на None = None", B.get_owner_by_connection(None) is None)

    # --- get_connection ---
    check("get_connection возвращает conn_id", B.get_connection(OWNER) == "CONN_1")
    B.remove_connection(OWNER)
    check("после отключения connection = None", B.get_connection(OWNER) is None)
    B.save_connection(OWNER, "CONN_1")

    # --- Мгновенный автоответ (.instant) в ЛС ---
    # убеждаемся, что чатовый автоответчик не мешает
    B.set_autoresponder(CHAT, False)
    B.set_instant_reply(OWNER, True, response="Быстрый ответ!")
    rec = await biz("просто сообщение", PEER)
    check("instant отвечает сразу в ЛС",
          len(rec.sent) == 1 and rec.sent[0][1] == "Быстрый ответ!", str(rec.sent))
    check("instant отвечает от имени владельца (business_connection_id)",
          rec.sent and rec.sent[0][2].get("business_connection_id") == "CONN_1",
          str(rec.sent))

    # в группе — не отвечает
    rec2 = Recorder()
    gmsg = FakeMsg("привет группе", PEER, CHAT, "CONN_1")
    gmsg.chat.type = "group"
    old = B.bot
    B.bot = rec2
    try:
        await B.on_business_message(gmsg)
    finally:
        B.bot = old
    check("instant НЕ отвечает в группе", len(rec2.sent) == 0, str(rec2.sent))
    B.set_instant_reply(OWNER, False)

    # --- История: бот накапливает переписку ---
    check("история чата накапливается", len(B.get_history_messages(CHAT, 100)) > 0,
          str(len(B.get_history_messages(CHAT, 100))))

    # --- .history в бизнес-чате: статистика + AI-часть ---
    real_ai = B.ai_ask

    async def _fake_ai(q, **kw):
        return "🟢 Зелёные флаги:\n• [тест] Юзер: «привет» — тепло", ""

    B.ai_ask = _fake_ai
    try:
        rec = await biz(".history 50", OWNER)
        check(".history возвращает отчёт",
              any("История чата" in s[1] for s in rec.sent), str(rec.sent))
        check(".history упоминает инициативу",
              rec.sent and any("пишет первым" in s[1] or "пуста" in s[1]
                               or "Мало данных" in s[1] for s in rec.sent),
              str(rec.sent))
        check(".history: графики и локальный анализ",
              any("<pre>" in s[1] and "Флаг" in s[1] for s in rec.sent), str(rec.sent))
        check(".history: без старого ИИ-разбора флагов",
              not any("Флаги и разбор (ИИ)" in s[1] for s in rec.sent), str(rec.sent))

        rec_ai = await biz(".history ai 50", OWNER)
        all_ai = [t for _, t, _ in rec_ai.sent] + [t for t, _ in rec_ai.edited]
        check(".history ai: разбор от ИИ",
              any("Флаги и разбор (ИИ)" in t or "Зелёные флаги" in t for t in all_ai),
              str(all_ai))
    finally:
        B.ai_ask = real_ai
    rec = await biz(".history abc", OWNER)
    check(".history с мусором -> подсказка",
          rec.sent and "⚠️" in rec.sent[0][1], str(rec.sent))

    # --- .instant команды ---
    rec = await biz(".instant on Быстро!", OWNER)
    check(".instant on включает",
          rec.sent and "ВКЛЮЧЁН" in rec.sent[0][1], str(rec.sent))
    inst = B.get_instant_reply(OWNER)
    check(".instant сохранил текст", inst and inst["response"] == "Быстро!",
          str(dict(inst) if inst else None))
    rec = await biz(".instant off", OWNER)
    check(".instant off выключает",
          rec.sent and "выключен" in rec.sent[0][1], str(rec.sent))
    B.set_instant_reply(OWNER, False)

    # --- РЕГРЕССИЯ: реальное ЛС — chat.id == id собеседника.
    #     Старый фильтр «избранное» (from == chat) отбрасывал ВСЕ входящие
    #     сообщения собеседника: .auto/.instant не отвечали, .history не писал. ---
    LS = 610
    B.set_autoresponder(LS, True, response="автоответ ЛС")
    rec = Recorder()
    old = B.bot
    B.bot = rec
    try:
        await B.on_business_message(FakeMsg("привет", LS, LS, "CONN_1"))
    finally:
        B.bot = old
    check("ЛС: входящее собеседника обрабатывается (from==chat)",
          any("автоответ ЛС" in s[1] for s in rec.sent), str(rec.sent))
    check("ЛС: история пишется от собеседника",
          len(B.get_history_messages(LS, 100)) > 0, str(len(B.get_history_messages(LS, 100))))
    B.set_autoresponder(LS, False)

    # .auto on без текста: раньше молчал (пустой response) -> дефолтный ответ
    LS3 = 612
    B.set_autoresponder(LS3, True, response=None)
    rec = Recorder()
    old = B.bot
    B.bot = rec
    try:
        await B.on_business_message(FakeMsg("алло", LS3, LS3, "CONN_1"))
    finally:
        B.bot = old
    check(".auto без текста -> дефолтный ответ (не молчит)",
          any(B.DEFAULT_INSTANT_REPLY in s[1] for s in rec.sent), str(rec.sent))
    B.set_autoresponder(LS3, False)

    # .instant: мгновенный ответ в ЛС для сообщения from==chat
    LS2 = 611
    B.set_instant_reply(OWNER, True, "МГНОВЕННО_ЛС")
    rec = Recorder()
    old = B.bot
    B.bot = rec
    try:
        await B.on_business_message(FakeMsg("тест", LS2, LS2, "CONN_1"))
    finally:
        B.bot = old
    check(".instant отвечает в ЛС (from==chat)",
          any("МГНОВЕННО_ЛС" in s[1] for s in rec.sent), str(rec.sent))
    B.set_instant_reply(OWNER, False)

    # избранное владельца (from == chat == owner) — по-прежнему пропускается
    hist_before = len(B.get_history_messages(OWNER, 100))
    rec = Recorder()
    old = B.bot
    B.bot = rec
    try:
        await B.on_business_message(FakeMsg("сам себе", OWNER, OWNER, "CONN_1"))
    finally:
        B.bot = old
    check("избранное владельца пропускается (нет истории и ответов)",
          len(rec.sent) == 0 and len(B.get_history_messages(OWNER, 100)) == hist_before,
          str(rec.sent))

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
