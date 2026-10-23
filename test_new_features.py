import asyncio
import json
import sys
import types

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import savemod_bot as sb

passed = 0
failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✅ {name}")
    else:
        failed += 1
        print(f"  ❌ {name} {extra}")


async def main():
    print("=" * 50)
    print("  Тесты новых функций")
    print("=" * 50)

    with sb.db() as c:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    for t in ["autoresponder", "deleted_messages", "fun_stats", "wordle_state", "hangman_state", "memory_state", "battle_state"]:
        check(f"Таблица {t}", t in tables)

    # autoresponder
    sb.set_autoresponder(-99999, True, response="Привет!", pattern="привет")
    a = sb.get_autoresponder(-99999)
    check("Autoresponder сохранение", a and a["is_active"] and a["response"] == "Привет!", str(dict(a) if a else None))
    sb.set_autoresponder(-99999, False)
    a = sb.get_autoresponder(-99999)
    check("Autoresponder off", a and not a["is_active"])
    sb.set_autoresponder(-99999, False, response="Новый ответ")
    a = sb.get_autoresponder(-99999)
    check("Autoresponder set response", a["response"] == "Новый ответ")
    with sb.db() as c:
        c.execute("DELETE FROM autoresponder WHERE chat_id = -99999")

    # deleted messages
    sb.save_deleted_message(-99999, 123, "Test", "Удалённое сообщение")
    msgs = sb.get_deleted_messages(-99999)
    check("Deleted messages save", len(msgs) == 1 and msgs[0]["text"] == "Удалённое сообщение")
    sb.clear_deleted_messages(-99999)
    check("Deleted messages clear", len(sb.get_deleted_messages(-99999)) == 0)

    # fun stats
    with sb.db() as c:
        c.execute("DELETE FROM fun_stats WHERE user_id = 99999")
    sb.update_fun_stats(99999, "games_won")
    fs = sb.get_fun_stats(99999)
    check("Fun stats increment", fs["games_won"] == 1, str(fs))

    # wordle
    sb.set_wordle(99999, "привет")
    w = sb.get_wordle(99999)
    check("Wordle set", w and w["word"] == "привет")
    sb.update_wordle(99999, 2, ["кот", "мир"])
    w = sb.get_wordle(99999)
    check("Wordle update", w and w["attempts"] == 2 and len(json.loads(w["history"])) == 2)
    sb.delete_wordle(99999)
    check("Wordle delete", sb.get_wordle(99999) is None)

    # hangman
    sb.set_hangman(99999, "телефон")
    h = sb.get_hangman(99999)
    check("Hangman set", h and h["word"] == "телефон")
    sb.update_hangman(99999, ["а", "б"], 2)
    h = sb.get_hangman(99999)
    check("Hangman update", h and h["wrong"] == 2)
    sb.delete_hangman(99999)
    check("Hangman delete", sb.get_hangman(99999) is None)

    # memory
    cards = ["🍎", "🍌"] * 8
    sb.set_memory(99999, cards)
    m = sb.get_memory(99999)
    check("Memory set", m and len(json.loads(m["cards"])) == 16)
    sb.update_memory(99999, [0], [1, 2])
    m = sb.get_memory(99999)
    check("Memory update", m and len(json.loads(m["matched"])) == 2)
    sb.delete_memory(99999)
    check("Memory delete", sb.get_memory(99999) is None)

    # battle
    sb.set_battle(99999)
    b = sb.get_battle(99999)
    check("Battle set", b and b["hp_player"] == 100 and b["hp_bot"] == 100)
    sb.delete_battle(99999)
    check("Battle delete", sb.get_battle(99999) is None)

    # message cache
    check("message_cache exists", isinstance(sb.message_cache, dict))
    sb.message_cache[1] = {"chat_id": 1, "user_id": 1, "user_name": "x", "text": "y"}
    check("message_cache works", sb.message_cache.get(1) is not None)
    del sb.message_cache[1]

    # sync function
    check("sync_business_connections exists", callable(sb.sync_business_connections))

    # new commands registered in help
    for cmd in [".math", ".wordle", ".hangman", ".memory", ".battle", ".joke", ".quote", ".8ball", ".rate", ".ship", ".horoscope", ".currency", ".qr", ".timer", ".auto", ".deleted", ".urban", ".random", ".roll", ".funstats", ".history", ".instant"]:
        check(f"HELP содержит {cmd}", cmd in sb.HELP_TEXT)

    # reaction commands in help
    for cmd in [".hug", ".slap", ".pat", ".wink", ".dance", ".cry", ".kiss"]:
        check(f"HELP содержит {cmd}", cmd in sb.HELP_TEXT)

    # --- история чата (.history) ---
    with sb.db() as c:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    check("Таблица chat_history", "chat_history" in tables)
    check("Таблица instant_reply", "instant_reply" in tables)

    with sb.db() as c:
        c.execute("DELETE FROM chat_history WHERE chat_id = -88888")
    sb.save_history_message(-88888, 111, 111, "Владелец", "привет как дела")
    sb.save_history_message(-88888, 111, 222, "Собеседник",
                            "привет! всё хорошо, а у тебя как работа?")
    sb.save_history_message(-88888, 111, 111, "Владелец",
                            "работаю над проектом, всё круто")
    hist = sb.get_history_messages(-88888, 100)
    check("history save/get", len(hist) == 3 and hist[0]["sender_id"] == 111, str(len(hist)))
    check("history limit", len(sb.get_history_messages(-88888, 2)) == 2)
    check("get_last_chat", sb.get_last_chat(111) == -88888, str(sb.get_last_chat(111)))

    report = sb.build_history_stats(hist, owner_id=111)
    check("stats: всего сообщений", "3 сообщения" in report, report[:300])
    check("stats: доли активности", "(67%)" in report and "(33%)" in report, report)
    check("stats: кто пишет первым", "Кто пишет первым" in report, report)
    check("stats: инициатор — владелец", "Кто пишет первым: Ты — 1 из 1 диалога" in report, report)
    check("stats: заинтересованность", "заинтересован" in report, report)
    check("stats: шкала вовлечённости", "█" in report, report)
    check("stats: скорость ответа", "Скорость ответа" in report, report)
    check("stats: пустая история", "пуста" in sb.build_history_stats([]))
    with sb.db() as c:
        c.execute("DELETE FROM chat_history WHERE chat_id = -88888")

    # --- точность статистики .history ---
    def _mk(sid, name, text, ts):
        return {"sender_id": sid, "sender_name": name, "text": text, "created_at": ts}

    msgs = [
        _mk(111, "Владелец", "привет", "2026-10-20 10:00:00"),
        _mk(222, "Аня", "привет!", "2026-10-20 10:00:30"),
        _mk(222, "Аня", "как дела?", "2026-10-20 10:00:40"),
        _mk(111, "Владелец", "хорошо", "2026-10-20 10:01:40"),
        _mk(222, "Аня", "супер", "2026-10-20 10:02:00"),
    ]
    rep = sb.build_history_stats(msgs, owner_id=111)
    check("точность: доли по факту", "(40%)" in rep and "(60%)" in rep, rep)
    check("точность: период и темп",
          "20.10 10:00 → 20.10 10:02" in rep and "~5 сообщ./день" in rep, rep)
    check("точность: медиана ответа Ты", "~1 мин (1 отв.)" in rep, rep)
    check("точность: медиана ответа Аня", "~25 сек (2 отв.)" in rep, rep)
    check("точность: один диалог", "1 из 1 диалога" in rep, rep)
    check("точность: источник db честно", "MTProto не подключён" in rep, rep)
    check("точность: пик-окно 08:00–12:00", "08:00–12:00" in rep, rep)
    check("точность: вопросы", "20% (1 из 5)" in rep, rep)
    check("точность: слова с частотами", "привет (2)" in rep, rep)
    check("точность: предупреждение о малой выборке",
          "Мало данных (5 сообщ.)" in rep, rep)
    check("графики: <pre>-блоки", "<pre>" in rep and "Тепловая карта" in rep, rep)
    check("графики: дни недели", "По дням недели" in rep, rep)
    check("графики: окна суток", "По времени суток" in rep, rep)
    check("доп: пишут подряд", "Пишут подряд" in rep, rep)
    check("доп: рекорд дня", "Рекорд дня" in rep, rep)
    check("доп: длина сообщений", "Коротких (<15)" in rep, rep)

    rep_mt = sb.build_history_stats(
        msgs, 111, source="mtproto",
        meta={"session": "local_login", "requested": 5, "received": 5},
    )
    check("точность: источник mtproto",
          "MTProto — реальная история" in rep_mt and "local_login" in rep_mt, rep_mt)

    rep_anon = sb.build_history_stats([_mk(0, "", "текст", "2026-10-20 10:00:00")])
    check("точность: аноним", "Аноним" in rep_anon, rep_anon)

    rep_dup = sb.build_history_stats([
        _mk(111, "Аня", "а", "2026-10-20 10:00:00"),
        _mk(222, "Аня", "б", "2026-10-20 10:00:05"),
    ])
    check("точность: одинаковые имена различаются", "(…222)" in rep_dup, rep_dup)

    rep_none_ts = sb.build_history_stats([_mk(111, "Владелец", "текст", "")])
    check("точность: без времени не падает", "История чата — 1 сообщение" in rep_none_ts,
          rep_none_ts)

    # --- green/red flags ---
    flags_msgs = [
        _mk(111, "Владелец", "люблю тебя, ты лучшая 😊", "2026-10-20 10:00:00"),
        _mk(222, "Аня", "ок", "2026-10-20 10:01:00"),
        _mk(222, "Аня", "спасибо, ты такой милый, скучаю", "2026-10-20 10:05:00"),
        _mk(111, "Владелец", "отстань", "2026-10-20 10:06:00"),
    ]
    repf = sb.build_history_stats(flags_msgs, owner_id=111)
    check("флаги: секция", "Флаги в переписке" in repf, repf)
    check("флаги: тёплые моменты",
          "Тёплые моменты" in repf and "люблю тебя" in repf, repf)
    check("флаги: холодный ответ на тёплое",
          "в ответ на" in repf and "«ок»" in repf, repf)
    check("флаги: резкий ответ", "отстань" in repf, repf)

    rep_nf = sb.build_history_stats(msgs, owner_id=111, include_flags=False)
    check("ии-режим: статистика без локальных флагов",
          "Флаги в переписке" not in rep_nf and "История чата" in rep_nf, rep_nf)
    fl = sb.history_flags_report(flags_msgs, owner_id=111)
    check("локальные флаги: отдельный блок",
          "Тёплые моменты" in fl and "Холодные моменты" in fl, fl)

    repf_plain = sb.build_history_stats([
        _mk(111, "A", "текст", "2026-10-20 10:00:00"),
        _mk(222, "B", "ещё текст", "2026-10-20 10:00:10"),
    ])
    check("флаги: ровное общение", "Флагов не найдено" in repf_plain, repf_plain)

    repf_luchshe = sb.build_history_stats([
        _mk(111, "A", "Я лучше", "2026-10-20 10:00:00"),
        _mk(222, "B", "нет", "2026-10-20 10:00:05"),
    ])
    check("флаги: «лучше» не считается тёплым",
          "Флагов не найдено" in repf_luchshe, repf_luchshe)

    # --- удалённые сообщения: история + пометка + статистика ---
    with sb.db() as c:
        c.execute("DELETE FROM chat_history WHERE chat_id = -66661")
        c.execute("DELETE FROM deleted_messages WHERE chat_id = -66661")
    sb.save_history_message(-66661, 111, 222, "Аня", "секретик", message_id=777)
    sb.save_history_message(-66661, 111, 222, "Аня", "секретик", message_id=777)
    check("дедуп по message_id", len(sb.get_history_messages(-66661, 10)) == 1,
          str(len(sb.get_history_messages(-66661, 10))))
    await sb.on_deleted_business_messages(
        types.SimpleNamespace(chat=types.SimpleNamespace(id=-66661), message_ids=[777])
    )
    dl = sb.get_deleted_messages(-66661)
    check("удалённые: сохранены из истории",
          len(dl) == 1 and dl[0]["text"] == "секретик", str(dl))
    hdel = sb.get_history_messages(-66661, 10)
    check("удалённые: помечены в истории",
          len(hdel) == 1 and int(hdel[0]["deleted"]) == 1, str(hdel))
    check("удалённые: id для MTProto", 777 in sb.get_deleted_ids(-66661),
          str(sb.get_deleted_ids(-66661)))
    rep_del = sb.build_history_stats(hdel, owner_id=111)
    check("удалённые: в статистике", "Удалено: 1" in rep_del, rep_del)
    sb.clear_deleted_messages(-66661)
    with sb.db() as c:
        c.execute("DELETE FROM chat_history WHERE chat_id = -66661")

    # --- фильтр служебных сообщений бота ---
    with sb.db() as c:
        c.execute("DELETE FROM chat_history WHERE chat_id = -77777")
    sb.save_history_message(-77777, 111, 111, "Владелец", "📊 История чата — 100 сообщений")
    sb.save_history_message(-77777, 111, 111, "Владелец", "обычное сообщение")
    filt = sb.get_history_messages(-77777, 100)
    check("фильтр: отчёт бота не сохраняется",
          len(filt) == 1 and filt[-1]["text"] == "обычное сообщение", str(filt))
    with sb.db() as c:
        c.execute("DELETE FROM chat_history WHERE chat_id = -77777")

    # --- умная цитата вокруг найденного слова ---
    long_text = ("очень длинный текст без смысла " * 5) + "спасибо тебе огромное"
    repq = sb.build_history_stats([_mk(111, "A", long_text, "2026-10-20 10:00:00")])
    check("цитата: окно вокруг слова", "спасибо" in repq and "…" in repq, repq)

    # --- ИИ-транскрипт ---
    tr = sb._prepare_ai_transcript(msgs, 111, cap=3)
    check("ИИ-транскрипт: формат и подпись Ты",
          any("Ты:" in l for l in tr) and tr[0].startswith("["), str(tr))
    check("ИИ-транскрипт: ограничение выборки", len(tr) <= 3, str(len(tr)))

    # --- ИИ-анализ переписки ---
    class _FakeSender:
        def __init__(self):
            self.sent = []
            self.edited = []

        async def send(self, text, **kw):
            self.sent.append(text)
            return types.SimpleNamespace(message_id=1)

        async def edit(self, mid, text, **kw):
            self.edited.append(text)

    real_ai = sb.ai_ask

    async def _fake_ai_ok(q, **kw):
        return "🟢 Зелёные флаги:\n• [20.10 10:00] Ты: «люблю тебя» — тепло", ""

    sb.ai_ask = _fake_ai_ok
    fs = _FakeSender()
    await sb._history_ai(fs, msgs, 111, "db", 100)
    out_ai = fs.edited + fs.sent
    check("ИИ: ответ отправлен", any("Зелёные флаги" in t for t in out_ai), str(out_ai))
    check("ИИ: дисклеймер", any("может ошибаться" in t for t in out_ai), str(out_ai))

    async def _fake_ai_fail(q, **kw):
        return None, "нет провайдеров"

    sb.ai_ask = _fake_ai_fail
    fs2 = _FakeSender()
    await sb._history_ai(fs2, msgs, 111, "db", 100)
    out_fail = fs2.edited + fs2.sent
    check("ИИ: ошибка провайдеров",
          any("ИИ недоступен" in t for t in out_fail), str(out_fail))
    async def _fake_en_then_ru(q, **kw):
        if "ИСКЛЮЧИТЕЛЬНО" in q:
            return "🟢 Зелёные флаги: всё хорошо", ""
        return "Green flags: all good", ""

    sb.ai_ask = _fake_en_then_ru
    fs3 = _FakeSender()
    await sb._history_ai(fs3, msgs, 111, "db", 100)
    out3 = fs3.edited + fs3.sent
    check("ИИ: повтор на русском", any("Зелёные флаги" in t for t in out3), str(out3))

    async def _fake_en_only(q, **kw):
        return "Green flags: all good", ""

    sb.ai_ask = _fake_en_only
    fs4 = _FakeSender()
    await sb._history_ai(fs4, msgs, 111, "db", 100)
    out4 = fs4.edited + fs4.sent
    check("ИИ: английский -> локальный анализ",
          any("не по-русски" in t for t in out4), str(out4))

    sb.ai_ask = real_ai

    # --- мгновенный автоответ (.instant) ---
    check("instant get пусто", sb.get_instant_reply(99999) is None)
    sb.set_instant_reply(99999, True, response="Ответ {name}!")
    inst = sb.get_instant_reply(99999)
    check("instant set", inst and inst["is_active"] and inst["response"] == "Ответ {name}!",
          str(dict(inst) if inst else None))
    sb.set_instant_reply(99999, False)
    inst = sb.get_instant_reply(99999)
    check("instant off", inst and not inst["is_active"])
    with sb.db() as c:
        c.execute("DELETE FROM instant_reply WHERE user_id = 99999")

    check("fetch_history_pyrogram есть", callable(sb.fetch_history_pyrogram))

    print()
    print(f"Пройдено: {passed}")
    print(f"Провалено: {failed}")
    if failed == 0:
        print("ВСЕ ТЕСТЫ ПРОШЛИ")
    else:
        print("ЕСТЬ ПРОВАЛЫ")
        sys.exit(1)


asyncio.run(main())
