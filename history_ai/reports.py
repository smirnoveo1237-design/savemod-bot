"""Форматирование отчётов `.history` (плоский текст, безопасный для Telegram)."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from .core import _fmt_ts, _quote

SEP = "━━━━━━━━━━━━━━━━━━"


def split_text(text: str, limit: int = 3800) -> list[str]:
    """Режет длинный текст по строкам на куски <= limit."""
    chunks: list[str] = []
    buf = ""
    for line in (text or "").split("\n"):
        while len(line) > limit:
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(line[:limit])
            line = line[limit:]
        cand = (buf + "\n" + line) if buf else line
        if len(cand) > limit and buf:
            chunks.append(buf)
            buf = line
        else:
            buf = cand
    if buf:
        chunks.append(buf)
    return [c for c in chunks if c.strip()]


def _lvl(item: dict) -> str:
    lv = item.get("level") or "OBSERVATION"
    conf = item.get("confidence")
    return f"{lv}" + (f", уверенность {conf:.1f}" if isinstance(conf, (int, float)) else "")


def header(ds, source: str = "db", meta: dict | None = None) -> str:
    st = ds.stats()
    first, last = ds.date_range()
    lines = ["📊 HISTORY — FULL ANALYSIS"]
    if first and last:
        lines.append(f"📅 {first:%d.%m.%Y %H:%M} → {last:%d.%m.%Y %H:%M} · {st['days']} дн.")
    else:
        lines.append("📅 период не определён")
    parts = ", ".join(f"{p['label']} — {p['count']}" for p in st["participants"].values())
    lines.append(f"👥 {parts or '—'}")
    lines.append(f"💬 Сообщений: {st['total']}")
    lines.append(f"📋 Источник: {'MTProto — реальная история' if source == 'mtproto' else 'сообщения, собранные ботом'}")
    if ds.owner_id:
        lines.append("   «Ты» = владелец аккаунта; остальные — по именам.")
    return "\n".join(lines)


def format_emotions(sem: dict) -> str:
    events = (sem or {}).get("events") or []
    lines = ["❤️ ЭМОЦИОНАЛЬНЫЙ АНАЛИЗ"]
    if not events:
        err = ((sem or {}).get("errors") or [""])[0]
        lines.append("Наблюдения ИИ отсутствуют" + (f" (причина: {err})" if err else "."))
        return "\n".join(lines)
    by_cat: dict[str, list[dict]] = defaultdict(list)
    for e in events:
        by_cat[e.get("category") or "другое"].append(e)
    # Тёплые и настороженные категории отдельно
    warm = ["теплота", "забота", "поддержка", "благодарность", "нежность", "радость",
            "примирение", "интерес к собеседнику", "эмоциональная открытость"]
    order = warm + [c for c in by_cat if c not in warm]
    shown = 0
    for cat in order:
        items = by_cat.get(cat)
        if not items:
            continue
        lines.append(f"\n• {cat.capitalize()} — {len(items)}:")
        for e in items[:3]:
            quote = f" «{e['quote']}»" if e.get("quote") else ""
            ref = f"[id={e['message_id']}] {e.get('sender')} {e.get('date')}:"
            lines.append(f"  {ref}{quote} — {e.get('explanation')} ({_lvl(e)})")
            shown += 1
            if shown >= 24:
                break
        if shown >= 24:
            break
    lines.append(f"\nПокрытие выборки: {(sem or {}).get('coverage', '—')}. "
                 "Это классификация ИИ, а не установленные факты о чувствах.")
    return "\n".join(lines)


def format_reciprocity(res: dict) -> str:
    lines = ["⚖️ ВЗАИМНОСТЬ (наблюдаемые показатели)"]
    local = (res or {}).get("local") or {}
    rows = local.get("participants") or []
    if rows:
        lines.append("Количественно (программно):")
        for r in rows:
            lines.append(
                f"  {r['label']}: начинает диалоги — {r['starts_conversations']}, "
                f"вопросов — {r['questions']}, спрашивает о собеседнике — {r['asks_about_other']}, "
                f"поддержка — {r['support']}, благодарность — {r['gratitude']}, "
                f"завершает диалоги — {r['ends_conversations']}, "
                f"возвращается после паузы — {r['returns_after_pause']}, "
                f"вопросов без ответа — {r['unanswered_questions']}"
            )
    explanations = (res or {}).get("explanations") or []
    if explanations:
        lines.append("\nИнтерпретация ИИ:")
        for ex in explanations[:4]:
            lines.append(f"  {ex.get('label')}: {ex.get('text')}")
    obs = (res or {}).get("observations") or []
    for o in obs[:4]:
        lines.append(f"  • {o}")
    if (res or {}).get("error"):
        lines.append(f"⚠️ ИИ недоступен: {res['error']}")
    if (res or {}).get("caveats"):
        lines.append(f"Оговорка: {res['caveats']}")
    lines.append("Количество сообщений и скорость ответа не являются мерой чувств.")
    return "\n".join(lines)


def format_dynamics(res: dict) -> str:
    lines = ["📈 ДИНАМИКА ОБЩЕНИЯ"]
    periods = (res or {}).get("periods") or []
    unit = (res or {}).get("unit", "week")
    unit_ru = {"day": "по дням", "week": "по неделям", "month": "по месяцам"}.get(unit, unit)
    if periods:
        lines.append(f"Периоды ({unit_ru}):")
        for p in periods[-10:]:
            parts = ", ".join(f"{x['label']} {x['count']}" for x in p["participants"])
            lines.append(f"  {p['start']}…{p['end']}: {p['total']} сообщ."
                         + (f" ({parts})" if parts else ""))
    local = (res or {}).get("local_changes") or []
    if local:
        lines.append("\nИзменения (FACT/OBSERVATION):")
        for c in local[:10]:
            lines.append(f"  {c.get('from')} → {c.get('to')}: {c.get('aspect')}: {c.get('text')} [{c.get('level')}]")
    changes = (res or {}).get("changes") or []
    if changes:
        lines.append("\nВыводы ИИ:")
        for c in changes[:10]:
            ev = (" ids=" + ",".join(str(i) for i in c["evidence_ids"])) if c.get("evidence_ids") else ""
            lines.append(f"  {c.get('from')} → {c.get('to')} · {c.get('aspect')}: "
                         f"{c.get('description')}{ev} ({_lvl(c)})")
    if (res or {}).get("errors"):
        lines.append(f"⚠️ Часть периодов не проанализирована ИИ: {res['errors'][0]}")
    if (res or {}).get("note"):
        lines.append(res["note"])
    return "\n".join(lines)


def format_patterns(res: dict) -> str:
    lines = ["🔍 ЗАКОНОМЕРНОСТИ"]
    pats = (res or {}).get("patterns") or []
    if pats:
        for p in pats[:8]:
            ex = (" примеры id=" + ",".join(str(i) for i in p["example_ids"])) if p.get("example_ids") else ""
            lines.append(f"• {p['description']} — случаев: {p['occurrences']}; "
                         f"даты: {', '.join(p.get('dates') or []) or '—'}{ex}; "
                         f"участники: {', '.join(p.get('participants') or []) or '—'}; "
                         f"уверенность {p.get('confidence')}; альтернативы: {p.get('alternatives')}")
    else:
        lines.append("ИИ-закономерности не найдены" +
                     (f" (причина: {res.get('error')})" if (res or {}).get("error") else "."))
    local = (res or {}).get("local_repeated") or []
    if local:
        lines.append("\nПовторяющиеся фразы (точный подсчёт):")
        for r in local[:6]:
            lines.append(f"  «{r['phrase']}» — {r['count']} раз; даты: {', '.join(r['dates'][:4])}; "
                         f"авторы: {', '.join(r['labels'])}; id: {', '.join(str(i) for i in r['message_ids'][:3])}")
    return "\n".join(lines)


def format_events(res: dict) -> str:
    lines = ["🧩 ВАЖНЫЕ СОБЫТИЯ (хронология)"]
    evs = (res or {}).get("events") or []
    if not evs:
        lines.append("Событий не найдено" + (f" (причина: {res.get('error')})" if (res or {}).get("error") else "."))
    for e in evs[:14]:
        quote = f" «{e['quote']}»" if e.get("quote") else ""
        ctx = (" контекст id=" + ",".join(str(i) for i in e["context_ids"])) if e.get("context_ids") else ""
        lines.append(f"• [id={e['message_id']}] {e.get('date')} {e.get('sender')} · {e.get('type')}: "
                     f"{e.get('explanation')}{quote} ({_lvl(e)}){ctx}")
    if evs:
        lines.append("\nОригинальный контекст: `.history context <id>`")
    return "\n".join(lines)


def format_profiles(res: dict) -> str:
    lines = ["👤 ПРОФИЛИ УЧАСТНИКОВ (поведение в этой переписке)"]
    for p in (res or {}).get("profiles") or []:
        lines.append(f"\n▫️ {p.get('label')}:")
        f = p.get("facts") or {}
        if f:
            lines.append(f"  Факты: сообщений {f.get('messages')} ({f.get('share_pct')}%), "
                         f"ср. длина {f.get('avg_len')}, вопросов {f.get('questions')}, "
                         f"начинает диалоги {f.get('initiations')}, "
                         f"медиана ответа {int(f.get('median_response_sec') or 0)} с, "
                         f"тёплых сигналов {f.get('warm_hits')}, поддержки {f.get('support_hits')}, "
                         f"шуток/смеха {f.get('humor_hits')}, эмодзи {f.get('emoji')}.")
        if p.get("style"):
            lines.append(f"  Стиль: {p['style']}")
        for k, title in (("humor", "Юмор"), ("questions", "Вопросы"),
                         ("expressiveness", "Эмоциональная выразительность"),
                         ("gratitude", "Благодарности"), ("addresses", "Обращения"),
                         ("initiative", "Инициатива"), ("detailed_answers", "Подробные ответы"),
                         ("conversation_support", "Поддержание разговора"),
                         ("topics", "Темы")):
            if p.get(k):
                lines.append(f"  {title}: {p[k]}")
        for o in p.get("observations") or []:
            lines.append(f"  • {o}")
        if not p.get("style") and p.get("observed_style"):
            lines.append(f"  Наблюдаемый стиль: {p['observed_style']}")
    src = (res or {}).get("source")
    if (res or {}).get("error"):
        lines.append(f"\n⚠️ ИИ недоступен ({res['error']}) — показаны только факты и наблюдаемый стиль.")
    lines.append("\nЭто описание поведения в переписке, а не диагноз и не оценка личности.")
    return "\n".join(lines)


def format_pauses(res: dict) -> str:
    lines = ["⏸ АНАЛИЗ ПАУЗ"]
    local = (res or {}).get("local") or {}
    s = local.get("summary") or {}
    if s:
        lines.append(f"Всего пауз: {s.get('count')}; средняя: {int(s.get('mean') or 0)} с; "
                     f"медиана: {int(s.get('median') or 0)} с; самая длинная: {int(s.get('max') or 0)} с.")
        lines.append(f"Паузы-ответы: средняя {int(s.get('response_mean') or 0)} с, "
                     f"медиана {int(s.get('response_median') or 0)} с.")
    parts = local.get("participants") or []
    if parts:
        lines.append("По участникам:")
        for p in parts:
            lines.append(f"  {p['label']}: медиана ответа {int(p.get('median_response') or 0)} с "
                         f"({p.get('response_count')} отв.), возвратов после паузы — "
                         f"{p.get('returns_after_pause')}, завершает диалоги — {p.get('ends_conversations')}, "
                         f"вопросов без ответа — {p.get('unanswered_questions')}")
    longest = local.get("longest") or []
    if longest:
        lines.append("Самые длинные паузы:")
        for l in longest[:5]:
            lines.append(f"  {l['from_ts']} → {l['to_ts']}: {int(l['gap_seconds'])} с "
                         f"({l['from']} → {l['to']}); id {l['from_id']} → {l['to_id']}")
    obs = (res or {}).get("observations") or []
    if obs:
        lines.append("\nИнтерпретация ИИ:")
        for o in obs[:6]:
            ids = (" id=" + ",".join(str(i) for i in o["evidence_ids"])) if o.get("evidence_ids") else ""
            lines.append(f"  • {o['text']}{ids} ({_lvl(o)})")
    if (res or {}).get("error"):
        lines.append(f"⚠️ ИИ недоступен: {res['error']}")
    lines.append("Отсутствие ответа не обязательно означает игнорирование.")
    return "\n".join(lines)


def format_conflicts(res: dict) -> str:
    lines = ["⚠️ КОНФЛИКТНЫЕ ЭПИЗОДЫ"]
    eps = (res or {}).get("episodes") or []
    if not eps:
        lines.append("Подтверждённых конфликтных эпизодов не найдено" +
                     (f" (причина: {res.get('error')})" if (res or {}).get("error") else "."))
    for i, e in enumerate(eps[:6], 1):
        lines.append(f"\nЭпизод {i}: id {e['start_id']}…{e['end_id']} ({e['start_date']} — {e['end_date']})")
        lines.append(f"  Описание: {e['description']}")
        lines.append(f"  Причина: {e['cause']}")
        lines.append(f"  Реакции: {e['reactions']}")
        lines.append(f"  Развитие: {e['development']}")
        lines.append(f"  Завершение: {e['ending']}")
        lines.append(f"  Примирение: {e['reconciliation']} · Повторяемость: {e['repeat']} · ({_lvl(e)})")
        lines.append(f"  Контекст: `.history context {e['trigger_id']}`")
    return "\n".join(lines)


def format_style(res: dict) -> str:
    lines = ["🎭 САРКАЗМ И НЕОДНОЗНАЧНОСТЬ"]
    items = (res or {}).get("items") or []
    if not items:
        lines.append("Примеров не найдено" + (f" (причина: {res['errors'][0]})" if (res or {}).get("errors") else "."))
    for it in items[:12]:
        quote = f" «{it['quote']}»" if it.get("quote") else ""
        lines.append(f"• [id={it['message_id']}] {it.get('date')} {it.get('sender')} · {it.get('kind')}:"
                     f"{quote} — {it.get('explanation')} ({_lvl(it)})")
    if items:
        lines.append("\nДружеский подкол или шутка — не доказательство конфликта.")
    return "\n".join(lines)


def format_memory(res: dict) -> str:
    lines = ["🧠 КОНТЕКСТНАЯ ПАМЯТЬ (summary периодов)"]
    for s in (res or {}).get("summaries") or []:
        lines.append(f"\n▫️ {s.get('period')} ({s.get('start')} — {s.get('end')}):")
        if s.get("topics"):
            lines.append("  Темы: " + ", ".join(s["topics"][:6]))
        for e in (s.get("events") or [])[:4]:
            lines.append(f"  Событие [id={e.get('id')}]: {e.get('text')}")
        if s.get("repeated_addresses"):
            lines.append("  Обращения: " + ", ".join(s["repeated_addresses"]))
        if s.get("open_topics"):
            lines.append("  Незавершённые темы: " + ", ".join(s["open_topics"]))
        if s.get("style_changes"):
            lines.append("  Изменения: " + s["style_changes"])
        if s.get("previous_context"):
            lines.append("  Контекст: " + s["previous_context"])
    if (res or {}).get("errors"):
        lines.append(f"\n⚠️ Не все периоды: {res['errors'][0]}")
    return "\n".join(lines)


def format_unique(res: dict) -> str:
    lines = ["💎 УНИКАЛЬНЫЕ ФАКТЫ"]
    local = (res or {}).get("facts") or []
    for f in local[:8]:
        mid = f" [id={f['message_id']}]" if f.get("message_id") else ""
        quote = f" «{f['quote']}»" if f.get("quote") else ""
        lines.append(f"• {f['fact']}{mid}{quote}")
    ai = (res or {}).get("ai_facts") or []
    if ai:
        lines.append("\nНаблюдения ИИ:")
        for a in ai[:6]:
            ids = (" id=" + ",".join(str(i) for i in a["message_ids"])) if a.get("message_ids") else ""
            lines.append(f"• {a['text']}{ids} ({_lvl(a)})")
    if (res or {}).get("error"):
        lines.append(f"⚠️ ИИ-наблюдения недоступны: {res['error']}")
    return "\n".join(lines)


def format_verdict(v: dict) -> str:
    lines = ["🤖 AI VERDICT"]
    if not v:
        lines.append("Вердикт недоступен.")
        return "\n".join(lines)
    if v.get("source") != "ai":
        lines.append("⚠️ ИИ недоступен — ниже локальная сводка (без интерпретации ИИ).")
        if v.get("error"):
            lines.append(f"Причина: {v['error']}")
        lines.append("")
    sections = [
        ("overall", "1. Общая картина общения"),
        ("participants", "2. Особенности каждого участника"),
        ("initiative", "3. Распределение инициативы"),
        ("reciprocity", "4. Взаимность общения"),
        ("emotional_dynamics", "5. Эмоциональная динамика"),
        ("changes", "6. Изменения за весь период"),
        ("patterns", "7. Основные закономерности"),
        ("events", "8. Важные события"),
        ("conflicts", "9. Конфликтные эпизоды"),
        ("care_support", "10. Проявления внимания и поддержки"),
        ("interesting", "11. Самые интересные наблюдения"),
        ("limitations", "12. Ограничения анализа"),
        ("conclusion", "13. Главный итог"),
    ]
    for key, title in sections:
        vals = v.get(key) or []
        if isinstance(vals, str):
            vals = [vals]
        lines.append(f"\n{title}:")
        for x in vals[:4]:
            lines.append(f"  {x}")
    if v.get("evidence_ids"):
        lines.append("\nПодтверждения (ID): " + ", ".join(str(i) for i in v["evidence_ids"]))
    if v.get("source") == "ai":
        lines.append(f"Уверенность вердикта: {v.get('confidence', '—')}. "
                     "Сгенерировано ИИ; проверяйте по исходным сообщениям.")
    return "\n".join(lines)


def format_full(base_header: str, stats_html: str, parts: dict) -> str:
    """Сборка полного текстового отчёта (для export и полного .history)."""
    out = [base_header, "", SEP, "📈 СТАТИСТИКА", stats_html, SEP]
    out.append(format_emotions(parts.get("semantic") or {}))
    out.append(SEP)
    out.append(format_reciprocity(parts.get("reciprocity") or {}))
    if parts.get("dynamics"):
        out.append(SEP)
        out.append(format_dynamics(parts["dynamics"]))
    out.append(SEP)
    out.append(format_events(parts.get("events") or {}))
    out.append(SEP)
    out.append(format_patterns(parts.get("patterns") or {}))
    if parts.get("conflicts"):
        out.append(SEP)
        out.append(format_conflicts(parts["conflicts"]))
    if parts.get("style"):
        out.append(SEP)
        out.append(format_style(parts["style"]))
    if parts.get("pauses"):
        out.append(SEP)
        out.append(format_pauses(parts["pauses"]))
    out.append(SEP)
    out.append(format_profiles(parts.get("profiles") or {}))
    out.append(SEP)
    out.append(format_verdict(parts.get("verdict") or {}))
    out.append(SEP)
    out.append(format_unique(parts.get("unique") or {}))
    return "\n".join(out)


def format_topics(ds) -> str:
    st = ds.stats()
    lines = ["🧠 АНАЛИЗ ТЕМ"]
    words = st.get("words") or {}
    bigrams = st.get("bigrams") or {}
    if not words:
        lines.append("Недостаточно текста для анализа тем.")
        return "\n".join(lines)
    lines.append("Частые слова (без стоп-слов): " +
                 ", ".join(f"{w} ({n})" for w, n in list(words.items())[:15]))
    if bigrams:
        lines.append("Частые пары слов: " +
                     ", ".join(f"{w} ({n})" for w, n in list(bigrams.items())[:10]))
    periods = ds.periods("week")
    if len(periods) >= 2:
        lines.append("\nТемы по неделям (точный подсчёт по периодам):")
        for p in periods[-6:]:
            sub = [m for m in p["messages"]]
            sub_words: dict[str, int] = {}
            for m in sub:
                for w in set((m.get("text") or "").lower().split()):
                    w2 = "".join(ch for ch in w if ch.isalnum())
                    if len(w2) >= 4 and w2 not in ("который", "только", "можно", "очень", "просто", "вообще"):
                        sub_words[w2] = sub_words.get(w2, 0) + 1
            top = sorted(sub_words.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
            lines.append(f"  {p['key']}: " + (", ".join(f"{w}({n})" for w, n in top) or "—"))
    lines.append("\nТемы посчитаны по словам; смысловые темы смотрите в `.history patterns` и `.history ai`.")
    return "\n".join(lines)


def format_words(ds) -> str:
    st = ds.stats()
    lines = ["🔤 СЛОВА И ВЫРАЖЕНИЯ"]
    lines.append(f"Сообщений: {st['total']}; со словами без стоп-слов: {len(st.get('words') or {})} уникальных.")
    if st.get("words"):
        lines.append("Топ слов: " + ", ".join(f"{w} ({n})" for w, n in list(st["words"].items())[:15]))
    if st.get("emojis"):
        lines.append("Топ эмодзи: " + " ".join(f"{e}({n})" for e, n in list(st["emojis"].items())[:10]))
    reps = ds.repeated_phrases(ds.msgs, min_count=2)
    if reps:
        lines.append("\nПовторяющиеся выражения (>=2 раз):")
        for r in reps[:10]:
            lines.append(f"  «{r['phrase']}» — {r['count']} раз; {', '.join(sorted(set(r['labels'])))}; "
                         f"id: {', '.join(str(i) for i in r['message_ids'][:4])}")
    else:
        lines.append("\nПовторяющихся выражений (2+ слов, 2+ раза) не найдено.")
    lines.append("\nДля интерпретации запустите `.history patterns` (ИИ) или `.history ai`.")
    return "\n".join(lines)
