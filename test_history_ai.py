# -*- coding: utf-8 -*-
"""Оффлайн-тесты AI-системы анализа переписок (.history)."""

import asyncio
import json
import os
import sys
import tempfile

import history_ai
from history_ai.core import HistoryDataset
from history_ai.provider import AIClient, extract_json
from history_ai.analyzer import HistoryAnalyzer, AnalysisCancelled, verify_per_message
from history_ai.store import AnalysisStore
from history_ai.system import HistoryCommandHandler, cancel_user

PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name} {detail}")


def _m(mid, uid, name, text, ts, deleted=0):
    return {"message_id": mid, "sender_id": uid, "sender_name": name,
            "text": text, "created_at": ts, "deleted": deleted}


MSGS = [
    _m(1, 111, "Ты", "Привет, как дела? 😊", "2026-10-01 10:00:00"),
    _m(2, 222, "Аня", "Привет! Всё хорошо, спасибо ❤️", "2026-10-01 10:02:00"),
    _m(3, 111, "Ты", "Я скучал, солнышко", "2026-10-01 10:03:00"),
    _m(4, 222, "Аня", "Ты зайка 😘", "2026-10-01 12:30:00"),
    _m(5, 222, "Аня", "Как прошёл день?", "2026-10-02 09:00:00"),
    _m(6, 111, "Ты", "Отлично, спасибо! А у тебя?", "2026-10-02 09:05:00"),
    _m(7, 222, "Аня", "Тоже хорошо) спасибо", "2026-10-02 09:10:00"),
    _m(8, 111, "Ты", "Ты меня бесишь иногда 😂", "2026-10-03 18:00:00"),
    _m(9, 222, "Аня", "Извини, я не хотела", "2026-10-03 18:05:00"),
    _m(10, 111, "Ты", "Да ладно, мир 🤗", "2026-10-03 18:06:00"),
    _m(11, 222, "Аня", "Ты зайка 😘", "2026-10-08 11:00:00"),
    _m(12, 111, "Ты", "Ты зайка 😘", "2026-10-09 15:00:00"),
    _m(13, 222, "Аня", "спасибо", "2026-10-09 15:01:00"),
    _m(14, 222, "Аня", "", "2026-10-09 15:02:00"),  # без текста
    _m(15, 111, "Ты", "Ок", "2026-10-10 10:00:00", deleted=1),
    _m(16, 222, "Аня", "Ок", "2026-10-10 20:00:00"),
    # дубликат id=16
    _m(16, 222, "Аня", "Ок", "2026-10-10 20:00:00"),
    # переслано без имени / аноним
    _m(17, 333, "", "Привет из пересланного", "2026-10-15 12:00:00"),
    _m(18, 111, "Ты", "Как дела? " * 30, "2026-10-22 12:00:00"),
    _m(19, 222, "Аня", "Спасибо за поддержку, ты лучший!", "2026-10-22 12:05:00"),
    _m(20, 222, "Аня", "давай ещё расскажи", "2026-10-29 12:00:00"),
]


class FakeAI:
    def __init__(self):
        self.calls = 0
        self.prompts = []

    async def __call__(self, prompt, **kwargs):
        self.calls += 1
        self.prompts.append(prompt)
        p = prompt
        if "ПРЕДЫДУЩИЙ ОТВЕТ БЫЛ НЕВАЛИДЕН" in p:
            pass
        if "семантический анализ сообщений" in p:
            return json.dumps({"events": [
                {"message_id": 2, "category": "благодарность", "quote": "спасибо",
                 "explanation": "явная благодарность", "confidence": 0.9, "level": "FACT"},
                {"message_id": 999999, "category": "теплота", "quote": "нет",
                 "explanation": "выдуманное", "confidence": 0.9},
                {"message_id": 3, "category": "теплота", "quote": "выдуманная цитата",
                 "explanation": "тёплое обращение", "confidence": 0.8},
                {"message_id": 8, "category": "юмор", "quote": "😂",
                 "explanation": "скорее шутка", "confidence": 0.6, "level": "INTERPRETATION"},
            ]}, ensure_ascii=False)
        if "сравнить два соседних периода" in p:
            return json.dumps({"changes": [
                {"aspect": "активность", "description": "стало больше тёплых сообщений",
                 "evidence_ids": [2, 99999], "confidence": 0.7, "level": "OBSERVATION"},
            ]}, ensure_ascii=False)
        if "ПОВТОРЯЮЩИЕСЯ сценарии" in p:
            return json.dumps({"patterns": [
                {"description": "солнышко и зайка как обращения", "occurrences": 3,
                 "dates": ["01.10", "08.10"], "example_ids": [3, 4, 11],
                 "participants": ["Ты", "Аня"], "confidence": 0.8,
                 "alternatives": "могло быть совпадением", "level": "OBSERVATION"},
                {"description": "единичный случай", "occurrences": 1,
                 "example_ids": [8], "confidence": 0.9},
                {"description": "выдуманные id", "occurrences": 2,
                 "example_ids": [777777], "confidence": 0.9},
            ]}, ensure_ascii=False)
        if "найти важные события" in p:
            return json.dumps({"events": [
                {"type": "первые ласковые обращения", "message_id": 3,
                 "context_ids": [2, 4], "description": "впервые назвал солнышком",
                 "quote": "солнышко", "confidence": 0.7, "level": "OBSERVATION"},
                {"type": "конфликт", "message_id": 777777, "description": "выдумка",
                 "confidence": 0.9},
                {"type": "неизвестный тип", "message_id": 2, "description": "мимо",
                 "confidence": 0.5},
            ]}, ensure_ascii=False)
        if "наблюдаемые особенности общения каждого участника" in p:
            return json.dumps({"profiles": [
                {"label": "Аня", "style": "короткие тёплые сообщения",
                 "humor": "редко", "questions": "спрашивает о делах", "confidence": 0.7,
                 "observations": ["часто благодарит"]},
                {"label": "Несуществующий", "style": "нет"},
            ]}, ensure_ascii=False)
        if "распределение наблюдаемой инициативы" in p:
            return json.dumps({"explanations": [
                {"label": "Ты", "text": "чаще начинает диалоги по подсчёту"},
            ], "observations": ["Аня чаще спрашивает о делах"], "caveats": "малая выборка",
                "confidence": 0.6}, ensure_ascii=False)
        if "найти конфликтные эпизоды" in p:
            return json.dumps({"episodes": [
                {"start_id": 8, "end_id": 10, "trigger_id": 8,
                 "cause": "резкая фраза «бесишь», но рядом смех", "reactions": "извинение",
                 "development": "быстрое завершение", "ending": "мир",
                 "reconciliation": "да", "repeat": "неясно", "description": "короткий эпизод",
                 "confidence": 0.6, "level": "OBSERVATION"},
                {"start_id": 888888, "end_id": 10, "description": "выдумка"},
            ]}, ensure_ascii=False)
        if "классифицировать сарказм" in p:
            return json.dumps({"items": [
                {"message_id": 8, "kind": "дружеский подкол", "quote": "бесишь",
                 "explanation": "смех рядом указывает на шутку", "confidence": 0.7,
                 "level": "INTERPRETATION"},
                {"message_id": 7, "kind": "агрессия", "quote": "хорошо", "explanation": "нет"},
            ]}, ensure_ascii=False)
        if "проинтерпретировать паузы" in p:
            return json.dumps({"observations": [
                {"text": "После пауз чаще возвращается Аня", "evidence_ids": [4, 11],
                 "confidence": 0.6, "level": "OBSERVATION"},
                {"text": "выдуманная ссылка", "evidence_ids": [555555], "confidence": 0.5},
            ], "caveats": "скорость не равна интересу"}, ensure_ascii=False)
        if "краткое структурированное summary" in p:
            return json.dumps({"topics": ["дела", "тёплые обращения"],
                               "events": [{"id": 3, "text": "первое ласковое обращение"},
                                          {"id": 666666, "text": "выдумка"}],
                               "repeated_addresses": ["зайка"],
                               "previous_context": "нет", "open_topics": ["дела"],
                               "style_changes": "стало теплее",
                               "related_event_ids": [3, 666666]}, ensure_ascii=False)
        if "необычные/уникальные особенности" in p:
            return json.dumps({"observations": [
                {"text": "Фраза «ты зайка» повторяется", "message_ids": [4, 11, 12],
                 "confidence": 0.8},
                {"text": "выдумка", "message_ids": [444444]},
            ]}, ensure_ascii=False)
        if "единый итоговый отчёт" in p:
            keys = ["overall", "participants", "initiative", "reciprocity",
                    "emotional_dynamics", "changes", "patterns", "events",
                    "conflicts", "care_support", "interesting", "limitations",
                    "conclusion"]
            out = {k: f"Раздел {k}: наблюдение (OBSERVATION)." for k in keys}
            out["evidence_ids"] = [3, 8, 999999]
            out["confidence"] = 0.7
            return json.dumps(out, ensure_ascii=False)
        if "ответить на вопрос пользователя" in p:
            return json.dumps({"answer": "Чаще инициативу проявляет «Ты» [id=1].",
                               "cited_ids": [1, 999999], "confidence": 0.7,
                               "limitations": "малая выборка"}, ensure_ascii=False)
        return json.dumps({"events": [], "changes": [], "patterns": [],
                           "items": [], "observations": [], "episodes": [],
                           "profiles": [], "explanations": []}, ensure_ascii=False)


class FakeSender:
    def __init__(self):
        self.sent = []
        self.edited = []
        self.deleted = []
        self.docs = []
        self.chat_id = 111

    async def send(self, text, **kw):
        self.sent.append((text, kw))
        return type("Msg", (), {"message_id": len(self.sent)})()

    async def edit(self, mid, text, **kw):
        self.edited.append((text, kw))

    async def delete(self, mid):
        self.deleted.append(mid)

    async def document(self, data, filename, caption=None):
        self.docs.append((filename, caption, len(data)))


async def run_tests():
    tmp = tempfile.mkdtemp(prefix="hai_test_")
    db_path = os.path.join(tmp, "test.db")
    store = AnalysisStore(db_path)

    print("== core ==")
    ds = HistoryDataset(MSGS, 111)
    check("дубликат убран", len(ds.msgs) == 20, str(len(ds.msgs)))
    check("без текста сохранено", any(not m["text"] for m in ds.msgs))
    check("удалённое помечено", ds.by_id[15]["deleted"] is True)
    check("эмодзи распознаны", ds.by_id[1]["has_emoji"])
    check("пустое имя -> Собеседник", ds.by_id[17]["label"] == "Собеседник", ds.by_id[17]["label"])
    st = ds.stats()
    check("статистика total", st["total"] == 20, str(st["total"]))
    check("участников 3", len(st["participants"]) == 3, str(list(st["participants"])))
    check("паузы считаются", st["pauses"]["count"] > 0)
    rec = ds.reciprocity()
    check("взаимность считает вопросы", any(r["questions"] > 0 for r in rec["participants"]))
    check("взаимность: без 'любит'", "люб" not in json.dumps(rec, ensure_ascii=False).lower())
    p_week = ds.periods("week")
    p_month = ds.periods("month")
    p_day = ds.periods("day")
    check("периоды week", len(p_week) >= 3, str(len(p_week)))
    check("периоды month", len(p_month) == 1, str(len(p_month)))
    check("периоды day", len(p_day) == 9, str(len(p_day)))
    check("repeated phrases", any("зайка" in r["phrase"] for r in ds.repeated_phrases()))
    signals = ds.local_signals()
    check("локальные сигналы", any(s["message_id"] == 3 for s in signals))
    facts = ds.unique_facts_local()
    check("уникальные факты локально", len(facts) >= 3, str(len(facts)))
    ret = ds.retrieve_for_question("Как изменился стиль в октябре?")
    check("retrieval находит сообщения", len(ret["messages"]) > 0)
    check("пустой датасет", HistoryDataset([]).stats()["total"] == 0)

    print("== provider ==")
    check("extract_json code fence", extract_json('```json\n{"a": 1}\n```') == {"a": 1})
    check("extract_json text around", extract_json('ответ: {"ok": true} конец') == {"ok": True})
    check("extract_json мусор", extract_json("не json") is None)
    attempts = {"n": 0}

    async def bad_then_good(prompt, **kw):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return "не json", ""
        return '{"x": 1}', ""

    c = AIClient(bad_then_good, attempts=1)
    obj, err = await c.json("q", lambda o: (isinstance(o, dict) and "x" in o, "нет x"), extra_retries=1)
    check("json retry после невалидного", obj == {"x": 1} and attempts["n"] == 2, f"{obj} {err} {attempts}")
    c2 = AIClient(bad_then_good, attempts=1)
    obj2, err2 = await c2.json("q", lambda o: (False, "схема не проходит"), extra_retries=0)
    check("json не подставляет выдумку", obj2 is None and "схема" in err2, err2)

    # provider unavailable
    c3 = AIClient(bad_then_good, available_check=lambda: False)
    obj3, err3 = await c3.text("q")
    check("недоступный провайдер -> ошибка", obj3 is None and "не настроен" in err3, err3)

    print("== verification ==")
    verified = verify_per_message(ds, [
        {"message_id": 2, "category": "благодарность", "quote": "спасибо",
         "explanation": "ок", "confidence": 0.9},
        {"message_id": 999999, "category": "теплота", "explanation": "нет"},
        {"message_id": 3, "category": "теплота", "quote": "выдумка", "explanation": "тёплое"},
        {"message_id": 8, "category": "бред", "explanation": "нет категории"},
    ], allowed_field="category",
        allowed_values=["теплота", "благодарность", "юмор"],
        default_level="OBSERVATION")
    check("выдуманный ID отброшен", all(v["message_id"] != 999999 for v in verified))
    check("недопустимая категория отброшена", all(v["category"] != "бред" for v in verified))
    check("выдуманная цитата удалена", any(v["message_id"] == 3 and v["quote"] == "" for v in verified))
    check("реальная цитата и дата из сообщения",
          any(v["message_id"] == 2 and v["quote"] == "спасибо" and v["date"].startswith("01.10") for v in verified))

    print("== analyzer modules ==")
    fake = FakeAI()
    client = AIClient(fake, attempts=1, provider_label="fake")
    a = HistoryAnalyzer(ds, client, store, chat_id=111)

    sem = await a.semantic()
    evs = sem["events"]
    check("semantic: выдуманный ID отброшен", all(e["message_id"] != 999999 for e in evs))
    check("semantic: реальные события есть", any(e["message_id"] == 2 and e["category"] == "благодарность" for e in evs), str(evs))
    check("semantic: неверная категория отброшена", all(e["category"] in history_ai.analyzer.CATEGORIES for e in evs))

    dyn = await a.dynamics("week")
    check("dynamics: изменения с реальными ID",
          dyn["changes"] and dyn["changes"][0]["evidence_ids"] == [2], str(dyn["changes"]))
    check("dynamics: локальные изменения", len(dyn["local_changes"]) >= 0)

    pat = await a.patterns()
    check("patterns: единичный случай отброшен", all(p["occurrences"] >= 2 for p in pat["patterns"]))
    check("patterns: выдуманные id отброшены", all(all(i in ds.by_id for i in p["example_ids"]) for p in pat["patterns"]))
    check("patterns: локальные повторы", any("зайка" in r["phrase"] for r in pat["local_repeated"]))

    ev = await a.events()
    check("events: реальное событие", any(e["message_id"] == 3 for e in ev["events"]), str(ev["events"]))
    check("events: выдуманное отброшено", all(e["message_id"] in ds.by_id for e in ev["events"]))

    prof = await a.profiles()
    check("profiles: ИИ + локальные факты", prof["source"] == "ai+local" and any(p.get("style") for p in prof["profiles"]))
    check("profiles: неизвестный участник отброшен", all(p["label"] != "Несуществующий" for p in prof["profiles"]))

    rec2 = await a.reciprocity()
    check("reciprocity: объяснения ИИ", rec2["explanations"] and "люб" not in str(rec2).lower())

    conf = await a.conflicts()
    check("conflicts: валидный эпизод", len(conf["episodes"]) == 1, str(conf["episodes"]))
    check("conflicts: выдуманный ID отброшен", conf["episodes"][0]["start_id"] == 8)

    sty = await a.style_ambiguity()
    check("style: валидный тип", len(sty["items"]) == 1 and sty["items"][0]["kind"] == "дружеский подкол",
          str(sty["items"]))

    pau = await a.pauses()
    check("pauses: только реальные ID", all(all(i in ds.by_id for i in o["evidence_ids"]) for o in pau["observations"]))

    mem = await a.memory("week", max_periods=8)
    check("memory: summary сохранены", len(mem["summaries"]) >= 3 and store.get_summary(111, mem["summaries"][0]["period"]) is not None)
    check("memory: выдуманное событие отброшено",
          all(all(e["id"] in ds.by_id for e in s["events"]) for s in mem["summaries"]))

    uniq = await a.unique_facts()
    check("unique: локальные факты", len(uniq["facts"]) >= 3)
    check("unique: выдуманные ID отброшены",
          all(all(i in ds.by_id for i in f["message_ids"]) for f in uniq["ai_facts"]))

    verdict = await a.verdict({"semantic": sem, "dynamics": dyn, "patterns": pat,
                               "events": ev, "profiles": prof, "reciprocity": rec2,
                               "conflicts": conf, "style": sty, "pauses": pau,
                               "memory": mem, "unique": uniq,
                               "reciprocity_local": rec})
    check("verdict: источник ai", verdict.get("source") == "ai")
    check("verdict: 13 разделов", all(k in verdict for k in [
        "overall", "participants", "initiative", "reciprocity", "emotional_dynamics",
        "changes", "patterns", "events", "conflicts", "care_support",
        "interesting", "limitations", "conclusion"]))
    check("verdict: выдуманные evidence отброшены",
          verdict["evidence_ids"] == [3, 8], str(verdict["evidence_ids"]))

    ask = await a.ask("Кто чаще проявляет инициативу?")
    check("ask: ответ и цитаты", ask.get("answer") and ask["cited_ids"] == [1], str(ask.get("cited_ids")))
    check("ask: есть релевантные сообщения", len(ask["messages"]) > 0)

    # Запрещённые формулировки о чувствах
    async def feelings_ai(prompt, **kw):
        p = prompt
        if "единый итоговый отчёт" in p:
            keys = ["overall", "participants", "initiative", "reciprocity",
                    "emotional_dynamics", "changes", "patterns", "events",
                    "conflicts", "care_support", "interesting", "limitations",
                    "conclusion"]
            out = {k: "ок" for k in keys}
            out["conclusion"] = "Он любит тебя"
            return json.dumps(out, ensure_ascii=False), ""
        if "ответить на вопрос" in p:
            return json.dumps({"answer": "Он любит тебя"}, ensure_ascii=False), ""
        return json.dumps({"observations": []}), ""
    f2 = FakeAI()
    c_feel = AIClient(feelings_ai, attempts=1, provider_label="fake2")
    store2 = AnalysisStore(os.path.join(tmp, "t2.db"))
    a_feel = HistoryAnalyzer(ds, c_feel, store2, chat_id=222)
    v_feel = await a_feel.verdict({})
    check("verdict: запрет выводов о чувствах -> локальный fallback",
          v_feel.get("source") == "local", str(v_feel.get("source")))
    ask_feel = await a_feel.ask("Ты меня любишь?")
    check("ask: запрет выводов о чувствах -> отказ", ask_feel.get("answer") is None, str(ask_feel.get("answer")))

    # Кэш: повторный запуск не вызывает ИИ заново
    calls_before = fake.calls
    a2 = HistoryAnalyzer(ds, client, store, chat_id=111)
    sem_cached = await a2.semantic()
    check("кэш semantic: нет новых вызовов", fake.calls == calls_before and a2.used_cache >= 1,
          f"calls {calls_before}->{fake.calls}, cache={a2.used_cache}")
    check("кэш semantic: тот же результат", len(sem_cached["events"]) == len(evs))

    # Отмена
    cancel_ev = asyncio.Event()
    cancel_ev.set()
    a_cancel = HistoryAnalyzer(ds, client, store, chat_id=111, cancel_event=cancel_ev)
    try:
        await a_cancel.patterns()
        cancelled = False
    except AnalysisCancelled:
        cancelled = True
    check("отмена анализа", cancelled)

    print("== system commands ==")
    sender = FakeSender()
    fake2 = FakeAI()
    cl = AIClient(fake2, attempts=1, provider_label="fake3")
    st3 = AnalysisStore(os.path.join(tmp, "t3.db"))
    h = HistoryCommandHandler(sender, 111, 111, cl, st3)
    expect_modes = ["verdict", "psycho", "love", "dynamics", "patterns", "pauses",
                    "warm", "cold", "conflicts", "events", "topics", "words",
                    "compare", "day", "week", "month"]
    for mode in expect_modes:
        sender.sent.clear(); sender.edited.clear(); sender.deleted.clear()
        text = await h.handle(mode, [], MSGS)
        check(f"mode {mode}: отчёт отправлен", bool(text) and len(sender.sent) + len(sender.edited) > 0)
    sender.sent.clear()
    rep = await h.handle("ask", ["Кто", "чаще", "пишет", "первым?"], MSGS)
    check("mode ask: ответ", "Ответ ИИ" in rep and "[id=1]" in rep, rep[:120])
    sender.sent.clear()
    rep = await h.handle("context", ["2"], MSGS)
    check("mode context: показывает контекст", "id=2" in rep and "id=1" in rep and "id=3" in rep, rep[:150])
    sender.sent.clear(); sender.docs.clear()
    # export после отчётов
    rep = await h.handle("export", [], MSGS)
    check("mode export: документ отправлен", len(sender.docs) == 1 and sender.docs[0][0].endswith(".txt"),
          str(sender.docs))
    sender.sent.clear()
    rep = await h.handle("ai", [], MSGS)
    check("mode ai: глубокий отчёт (память/паузы)", "AI VERDICT" in rep and "ПРОФИЛИ" in rep and "ПАУЗ" in rep,
          rep[:120])
    sender.sent.clear()
    rep = await h.handle("full", [], MSGS)
    check("mode full: статистика + AI", "AI VERDICT" in rep, rep[:120])
    sender.sent.clear()
    rep = await h.handle("context", ["999999"], MSGS)
    check("mode context: нет ID", "не найдено" in " ".join(s[0] for s in sender.sent) or "не найдено" in rep)
    # Пустая история
    sender.sent.clear()
    rep = await h.handle("verdict", [], [])
    check("пустая история -> сообщение", any("пуста" in s[0] for s in sender.sent))
    # Нет AI-провайдера: не выдумывает
    sender.sent.clear()
    cl_no = AIClient(fake2, attempts=1, available_check=lambda: False, provider_label="none")
    h_no = HistoryCommandHandler(sender, 111, 111, cl_no, st3)
    rep = await h_no.handle("verdict", [], MSGS)
    check("нет провайдера: честный локальный вердикт", "ИИ недоступен" in rep and "локальная сводка" in rep, rep[:200])
    sender.sent.clear()
    rep = await h_no.handle("ask", ["Почему?"], MSGS)
    check("нет провайдера ask: не выдумывает", "Ответ не сформирован" in rep and "ИИ недоступен" in rep, rep[:200])
    # stop
    sender.sent.clear()
    await h_no.handle("stop", [], MSGS)
    check("stop без анализа", any("Активного анализа нет" in s[0] for s in sender.sent))
    # help
    sender.sent.clear()
    await h_no.handle("help", [], MSGS)
    check("help перечисляет режимы", any(".history verdict" in s[0] for s in sender.sent))

    print(f"\nИТОГО: {PASS} passed, {FAIL} failed")
    return FAIL == 0


if __name__ == "__main__":
    ok = asyncio.run(run_tests())
    sys.exit(0 if ok else 1)
