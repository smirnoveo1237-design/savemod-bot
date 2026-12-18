"""Оркестратор команд `.history` с AI-режимами.

Обработчик получает уже загруженные сообщения и отправляет результат через
`Sender` бота (send/edit/document). Долгий анализ не блокирует event loop:
все вызовы ИИ асинхронные, с лимитом параллельности, таймаутами и отменой.
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import time
from datetime import timedelta

from .analyzer import AnalysisCancelled, HistoryAnalyzer
from .core import HistoryDataset, _compact_stats, _fmt_ts, _quote
from . import reports
from .reports import SEP, split_text

log = logging.getLogger("savemod.history_ai")

MODES = {
    "ai", "verdict", "psycho", "love", "dynamics", "patterns", "pauses",
    "warm", "cold", "conflicts", "events", "topics", "words", "compare",
    "day", "week", "month", "ask", "export", "context", "stop", "cancel",
    "help", "clear",
}
UNIT_WORDS = {
    "day": "day", "день": "day", "дни": "day",
    "week": "week", "неделя": "week", "недели": "week",
    "month": "month", "месяц": "month", "месяцы": "month",
}

# Активные запуски: owner_id -> set[asyncio.Event]
_ACTIVE_RUNS: dict[int, set] = {}


def cancel_user(owner_id: int) -> int:
    runs = _ACTIVE_RUNS.get(owner_id) or set()
    for ev in list(runs):
        ev.set()
    return len(runs)


def _register(owner_id: int, ev) -> None:
    _ACTIVE_RUNS.setdefault(owner_id, set()).add(ev)


def _unregister(owner_id: int, ev) -> None:
    runs = _ACTIVE_RUNS.get(owner_id)
    if runs:
        runs.discard(ev)
        if not runs:
            _ACTIVE_RUNS.pop(owner_id, None)


def _strip_html(text: str) -> str:
    t = re.sub(r"<br\s*/?>", "\n", text or "")
    t = re.sub(r"</pre>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    return html.unescape(t)


class HistoryAnalyzerRun:
    """Один запуск пайплайна: ленивые модули + кэш результатов."""

    def __init__(self, analyzer: HistoryAnalyzer):
        self.a = analyzer
        self.ds = analyzer.ds
        self._cache: dict[str, object] = {}

    async def get(self, name: str):
        if name in self._cache:
            return self._cache[name]
        fn = getattr(self, f"_mod_{name}")
        val = await fn()
        self._cache[name] = val
        return val

    async def _mod_semantic(self):
        return await self.a.semantic()

    async def _mod_reciprocity(self):
        return await self.a.reciprocity()

    async def _mod_dynamics(self):
        return await self.a.dynamics("week")

    async def _mod_patterns(self):
        return await self.a.patterns()

    async def _mod_events(self):
        return await self.a.events()

    async def _mod_profiles(self):
        return await self.a.profiles()

    async def _mod_conflicts(self):
        return await self.a.conflicts()

    async def _mod_style(self):
        return await self.a.style_ambiguity()

    async def _mod_pauses(self):
        return await self.a.pauses()

    async def _mod_memory(self):
        return await self.a.memory("week", max_periods=8)

    async def _mod_unique(self):
        return await self.a.unique_facts()

    async def all_modules(self, names: list[str] | None = None) -> dict:
        names = names or ["semantic", "dynamics", "patterns", "events", "profiles",
                          "reciprocity", "conflicts", "style", "pauses", "memory", "unique"]
        out: dict = {}
        results = await asyncio.gather(*[self.get(n) for n in names],
                                      return_exceptions=True)
        for n, r in zip(names, results):
            if isinstance(r, AnalysisCancelled):
                raise r
            if isinstance(r, Exception):
                out[n] = {"error": f"{type(r).__name__}: {str(r)[:160]}"}
            else:
                out[n] = r
        out["reciprocity_local"] = self.ds.reciprocity()
        return out

    async def verdict(self) -> dict:
        if "verdict" in self._cache:
            return self._cache["verdict"]
        mods = await self.all_modules()
        v = await self.a.verdict(mods)
        self._cache["verdict"] = v
        return v


class HistoryCommandHandler:
    """Выполняет AI-режимы `.history` после загрузки сообщений."""

    def __init__(self, sender, owner_id: int, chat_id: int, client, store,
                 stats_text_fn=None):
        self.sender = sender
        self.owner_id = owner_id
        self.chat_id = chat_id
        self.client = client
        self.store = store
        self.stats_text_fn = stats_text_fn
        self._status = None
        self._last_progress_at = 0.0
        self._last_progress_text = ""

    # --- отправка -----------------------------------------------------------
    async def _send_plain(self, text: str):
        for chunk in split_text(text, 3800):
            await self.sender.send(chunk, parse_mode=None)
            await asyncio.sleep(0.12)

    async def _progress_factory(self):
        async def _progress(text: str):
            now = time.monotonic()
            if text == self._last_progress_text and now - self._last_progress_at < 3:
                return
            if now - self._last_progress_at < 1.2 and self._status is not None:
                return
            self._last_progress_at = now
            self._last_progress_text = text
            if self._status is None:
                try:
                    self._status = await self.sender.send(f"🧠 {text}", parse_mode=None)
                except Exception:
                    self._status = None
            else:
                try:
                    await self.sender.edit(self._status.message_id, f"🧠 {text}", parse_mode=None)
                except Exception:
                    pass
        return _progress

    async def _finish_status(self, final_text: str | None = None):
        if self._status is None:
            return
        try:
            if final_text:
                await self.sender.edit(self._status.message_id, final_text, parse_mode=None)
            else:
                await self.sender.delete(self._status.message_id)
        except Exception:
            pass
        self._status = None

    # --- главный вход -------------------------------------------------------
    async def handle(self, mode: str, rest: list[str], msgs: list[dict],
                     source: str = "db", meta: dict | None = None) -> str:
        """Обрабатывает AI-режим. Возвращает сохранённый текст отчёта (или '')."""
        if mode in ("stop", "cancel"):
            n = cancel_user(self.owner_id)
            await self._send_plain(
                "⏹ Останавливаю текущий анализ…" if n else "ℹ️ Активного анализа нет."
            )
            return ""
        if mode == "help":
            await self._send_plain(self.help_text())
            return ""
        if mode == "clear":
            n = self.store.clear_chat_cache(self.chat_id)
            await self._send_plain(f"🧹 Кэш анализа очищен: {n} записей. Следующий запуск пересчитает всё заново.")
            return ""

        ds = HistoryDataset(msgs, self.owner_id, source=source, meta=meta or {})
        if not ds.msgs:
            await self._send_plain(
                "📭 История пуста.\n\n"
                "• Напиши `.history` после переписки — бот накапливает сообщения.\n"
                "• Для старой переписки: `.mtproto <api_id> <api_hash>`."
            )
            return ""

        if mode == "context":
            view = self._context_view(ds, rest)
            await self._send_plain(view)
            return view

        # Ограничение: один активный анализ на пользователя
        if _ACTIVE_RUNS.get(self.owner_id):
            await self._send_plain(
                "⏳ У тебя уже идёт анализ. Дождись окончания или напиши `.history stop`."
            )
            return ""

        cancel_ev = asyncio.Event()
        _register(self.owner_id, cancel_ev)
        try:
            # Общий лимит времени на AI-часть запуска (защита от зависших провайдеров)
            budget = {"ai": 480, "full": 300, "verdict": 360}.get(mode, 240)
            self.client.start_budget(budget)
            progress = await self._progress_factory()
            analyzer = HistoryAnalyzer(ds, self.client, self.store, self.chat_id,
                                       cancel_event=cancel_ev, progress=progress)
            report = await self._dispatch(mode, rest, analyzer, ds, source, meta or {})
            report = report or ""
            if report:
                self.store.save_report(self.chat_id, self.owner_id, mode, report)
            await self._finish_status()
            return report
        except AnalysisCancelled:
            await self._finish_status("⏹ Анализ остановлен.")
            return ""
        except Exception as exc:  # noqa: BLE001
            log.exception("history_ai mode=%s fail", mode)
            await self._finish_status(f"❌ Ошибка анализа: {type(exc).__name__}: {str(exc)[:200]}")
            return ""
        finally:
            _unregister(self.owner_id, cancel_ev)

    # --- маршрутизация ------------------------------------------------------
    async def _dispatch(self, mode: str, rest: list[str], a: HistoryAnalyzer,
                        ds: HistoryDataset, source: str, meta: dict) -> str:
        run = HistoryAnalyzerRun(a)
        hdr = reports.header(ds, source, meta)

        if mode == "export":
            return await self._export(ds, source, meta)
        if mode == "ask":
            question = " ".join(rest).strip()
            if not question:
                await self._send_plain("⚠️ `.history ask <вопрос>` — например `.history ask Кто чаще пишет первым?`")
                return ""
            return await self._ask(question, a, ds, hdr)
        if mode in ("day", "week", "month"):
            return await self._period_report(mode, a, ds, source, meta)
        if mode == "compare":
            unit = "week"
            for w in rest:
                if w.lower() in UNIT_WORDS:
                    unit = UNIT_WORDS[w.lower()]
            return await self._compare(unit, a, ds, hdr)
        if mode == "warm":
            sem = await run.get("semantic")
            return await self._send_warm(sem, ds, hdr)
        if mode == "cold":
            sem = await run.get("semantic")
            conf = await run.get("conflicts")
            style = await run.get("style")
            return await self._send_cold(sem, conf, style, ds, hdr)
        if mode == "verdict":
            v = await run.verdict()
            text = hdr + "\n\n" + SEP + "\n" + reports.format_verdict(v)
            await self._send_plain(text)
            return text
        if mode == "ai":
            return await self._full_report(a, ds, source, meta, deep=True)
        if mode == "full":
            return await self._full_report(a, ds, source, meta, deep=False)
        if mode == "psycho":
            prof = await run.get("profiles")
            style = await run.get("style")
            rec = await run.get("reciprocity")
            text = (hdr + "\n\n" + SEP + "\n" + reports.format_profiles(prof)
                    + "\n\n" + SEP + "\n" + reports.format_style(style)
                    + "\n\n" + SEP + "\n" + self._reciprocity_brief(rec))
            await self._send_plain(text)
            return text
        if mode == "love":
            rec = await run.get("reciprocity")
            sem = await run.get("semantic")
            warm_events = [e for e in (sem.get("events") or [])
                           if e.get("category") in ("теплота", "забота", "поддержка",
                                                    "благодарность", "нежность",
                                                    "интерес к собеседнику",
                                                    "эмоциональная открытость")]
            text = hdr + "\n\n" + SEP + "\n" + reports.format_reciprocity(rec)
            if warm_events:
                text += ("\n\n" + SEP + "\n❤️ ПРОЯВЛЕНИЯ ВНИМАНИЯ И ТЕПЛА (из семантического анализа)\n"
                         + self._events_lines(warm_events[:10]))
            await self._send_plain(text)
            return text
        if mode == "dynamics":
            unit = "week"
            for w in rest:
                if w.lower() in UNIT_WORDS:
                    unit = UNIT_WORDS[w.lower()]
            dyn = await a.dynamics(unit)
            text = hdr + "\n\n" + SEP + "\n" + reports.format_dynamics(dyn)
            await self._send_plain(text)
            return text
        if mode == "patterns":
            pat = await run.get("patterns")
            text = hdr + "\n\n" + SEP + "\n" + reports.format_patterns(pat)
            await self._send_plain(text)
            return text
        if mode == "pauses":
            p = await run.get("pauses")
            text = hdr + "\n\n" + SEP + "\n" + reports.format_pauses(p)
            await self._send_plain(text)
            return text
        if mode == "conflicts":
            c = await run.get("conflicts")
            text = hdr + "\n\n" + SEP + "\n" + reports.format_conflicts(c)
            await self._send_plain(text)
            return text
        if mode == "events":
            e = await run.get("events")
            text = hdr + "\n\n" + SEP + "\n" + reports.format_events(e)
            await self._send_plain(text)
            return text
        if mode == "topics":
            mem = await run.get("memory")
            text = hdr + "\n\n" + SEP + "\n" + reports.format_topics(ds)
            topics = []
            for s in (mem.get("summaries") or []):
                for t in s.get("topics") or []:
                    if t not in topics:
                        topics.append(t)
            if topics:
                text += "\n\nТемы по периодам (из контекстной памяти ИИ): " + ", ".join(topics[:20])
            await self._send_plain(text)
            return text
        if mode == "words":
            text = hdr + "\n\n" + SEP + "\n" + reports.format_words(ds)
            await self._send_plain(text)
            return text
        # неизвестный режим
        await self._send_plain(self.help_text())
        return ""

    # --- отчётные сборки ----------------------------------------------------
    def _events_lines(self, events: list[dict]) -> str:
        lines = []
        for e in events:
            q = f" «{e['quote']}»" if e.get("quote") else ""
            lines.append(f"• [id={e['message_id']}] {e.get('date')} {e.get('sender')} · "
                         f"{e.get('category')}:{q} — {e.get('explanation')} "
                         f"({e.get('level')}, уверенность {e.get('confidence')})")
        return "\n".join(lines)

    def _reciprocity_brief(self, rec: dict) -> str:
        rows = ((rec or {}).get("local") or {}).get("participants") or []
        lines = ["⚖️ ПОКАЗАТЕЛИ ВЗАИМНОСТИ (программно)"]
        for r in rows:
            lines.append(
                f"  {r['label']}: начинает {r['starts_conversations']}, вопросы {r['questions']}, "
                f"о собеседнике {r['asks_about_other']}, поддержка {r['support']}, "
                f"благодарность {r['gratitude']}, завершает {r['ends_conversations']}"
            )
        lines.append("Это наблюдаемые показатели, а не мера чувств.")
        return "\n".join(lines)

    async def _send_warm(self, sem: dict, ds: HistoryDataset, hdr: str) -> str:
        warm_cats = {"теплота", "забота", "поддержка", "благодарность", "нежность",
                     "радость", "примирение", "интерес к собеседнику",
                     "эмоциональная открытость"}
        events = [e for e in (sem.get("events") or []) if e.get("category") in warm_cats]
        text = hdr + "\n\n" + SEP + "\n❤️ ТЁПЛЫЕ МОМЕНТЫ"
        if events:
            text += "\n" + self._events_lines(events[:16])
            text += "\n\nКлассификация ИИ; проверяйте оригинальные сообщения по ID."
        else:
            err = (sem.get("errors") or [""])[0]
            text += "\nИИ не выделил тёплых моментов" + (f" (причина: {err})" if err else ".") 
            local = ds.local_signals(ds.msgs, limit=20)
            warm_local = [s for s in local if any(t in ("теплота", "поддержка", "благодарность",
                                                        "примирение", "ласковое обращение")
                                                 for t in s["tags"])]
            if warm_local:
                text += "\n\nЛокальные тёплые сигналы (по словарю, без ИИ):"
                for s in warm_local[:10]:
                    text += f"\n• [id={s['message_id']}] {s['date']} {s['sender']}: «{s['quote']}» — {', '.join(s['tags'])}"
        await self._send_plain(text)
        return text

    async def _send_cold(self, sem: dict, conf: dict, style: dict, ds: HistoryDataset,
                         hdr: str) -> str:
        cold_cats = {"раздражение", "недовольство", "разочарование", "сарказм",
                     "ирония", "неоднозначность"}
        events = [e for e in (sem.get("events") or []) if e.get("category") in cold_cats]
        episodes = (conf or {}).get("episodes") or []
        style_items = (style or {}).get("items") or []
        text = hdr + "\n\n" + SEP + "\n🧊 ХОЛОДНЫЕ И НЕОДНОЗНАЧНЫЕ МОМЕНТЫ"
        if events:
            text += "\n\nНаблюдения ИИ (неоднозначные/негативные):\n" + self._events_lines(events[:12])
        if episodes:
            text += "\n\nКонфликтные эпизоды:\n" + reports.format_conflicts({"episodes": episodes[:4]}).split("\n", 1)[1]
        if style_items:
            text += ("\n\nСарказм/ирония/подколы (НЕ обязательно конфликт):\n"
                     + reports.format_style({"items": style_items[:10]}).split("\n", 1)[1])
        if not (events or episodes or style_items):
            errs = [x for x in ((sem.get("errors") or [""])[0], (conf or {}).get("error") or "",
                                ((style or {}).get("errors") or [""])[0]) if x]
            text += "\nНичего явного не найдено" + (f" (ИИ: {errs[0]})" if errs else ".")
            local = ds.local_signals(ds.msgs, limit=30)
            cold_local = [s for s in local if any("конфликт" in t for t in s["tags"])]
            if cold_local:
                text += "\n\nЛокальные сигнальные сообщения (по словарю):"
                for s in cold_local[:8]:
                    text += f"\n• [id={s['message_id']}] {s['date']} {s['sender']}: «{s['quote']}»"
        await self._send_plain(text)
        return text

    async def _full_report(self, a: HistoryAnalyzer, ds: HistoryDataset,
                           source: str, meta: dict, deep: bool,
                           send: bool = True) -> str:
        run = HistoryAnalyzerRun(a)
        names = ["semantic", "reciprocity", "dynamics", "events", "patterns",
                 "profiles", "conflicts", "style", "pauses", "unique"]
        if deep:
            names.append("memory")
        mods = await run.all_modules(names)
        v = await a.verdict(mods)
        parts = dict(mods)
        parts["verdict"] = v
        hdr = reports.header(ds, source, meta)
        stats_text = ""
        if self.stats_text_fn:
            stats_text = _strip_html(self.stats_text_fn(ds))
        base = reports.format_full(hdr, stats_text, parts)
        # В Telegram отправляем без громоздкого дублирования: только AI-часть
        ai_sections = [
            reports.format_emotions(parts.get("semantic") or {}),
            reports.format_reciprocity(parts.get("reciprocity") or {}),
            reports.format_dynamics(parts.get("dynamics") or {}),
            reports.format_events(parts.get("events") or {}),
            reports.format_patterns(parts.get("patterns") or {}),
            reports.format_conflicts(parts.get("conflicts") or {}),
            reports.format_style(parts.get("style") or {}),
            reports.format_profiles(parts.get("profiles") or {}),
            reports.format_verdict(v),
            reports.format_unique(parts.get("unique") or {}),
        ]
        if deep and (parts.get("memory") or {}).get("summaries"):
            ai_sections.insert(-2, reports.format_memory(parts["memory"]))
        if deep and (parts.get("pauses") or {}).get("local"):
            ai_sections.insert(-2, reports.format_pauses(parts["pauses"]))
        text = "\n\n".join([SEP] + [s + "\n\n" + SEP for s in ai_sections])
        if send:
            await self._send_plain(text)
        return base

    async def _ask(self, question: str, a: HistoryAnalyzer, ds: HistoryDataset, hdr: str) -> str:
        res = await a.ask(question, ds.msgs)
        if not res.get("answer"):
            err = res.get("error") or "нет ответа"
            lines = [hdr, "", f"❓ Вопрос: {question}", "",
                     f"❌ ИИ недоступен или не дал ответа: {err}",
                     "Ответ не сформирован, чтобы не выдумывать факты."]
            msgs = res.get("messages") or []
            if msgs:
                lines.append("\nНайденные релевантные сообщения (оригиналы):")
                for m in msgs[:8]:
                    lines.append(f"• [id={m['message_id']}] {m['date']} {m['sender']}: «{m['quote']}»")
            text = "\n".join(lines)
            await self._send_plain(text)
            return text
        lines = [hdr, "", f"❓ Вопрос: {question}", "",
                 "💬 Ответ ИИ (по оригинальным сообщениям):", res["answer"]]
        if res.get("cited_ids"):
            lines.append("\nПодтверждения (ID): " + ", ".join(str(i) for i in res["cited_ids"]))
        msgs = {m["message_id"]: m for m in (res.get("messages") or []) if m.get("message_id") is not None}
        cited_msgs = [msgs[i] for i in res.get("cited_ids", []) if i in msgs]
        if cited_msgs:
            lines.append("\nОригинальные сообщения-подтверждения:")
            for m in cited_msgs[:8]:
                lines.append(f"• [id={m['message_id']}] {m['date']} {m['sender']}: «{m['quote']}»")
        lines.append(f"\nИзучено релевантных сообщений: {res.get('relevant_count', 0)}; "
                     f"в контексте ИИ: {len(res.get('messages') or [])}."
                     + (" Поиск по ключевым словам не нашёл совпадений — использована равномерная выборка."
                        if res.get("fallback_retrieval") else ""))
        if res.get("limitations"):
            lines.append("Ограничения: " + res["limitations"])
        lines.append(f"Уверенность: {res.get('confidence', '—')}. "
                     "Ответ ИИ — интерпретация; проверяйте по ID сообщений.")
        text = "\n".join(lines)
        await self._send_plain(text)
        return text

    async def _compare(self, unit: str, a: HistoryAnalyzer, ds: HistoryDataset, hdr: str) -> str:
        periods = ds.periods(unit)
        if len(periods) < 2:
            msg = ("⚠️ Для сравнения нужно минимум 2 периода с сообщениями. "
                   "Мало данных: попробуйте `.history compare day` или больший период истории.")
            await self._send_plain(hdr + "\n\n" + msg)
            return ""
        pa, pb = periods[-2], periods[-1]
        sub = HistoryDataset(pa["messages"] + pb["messages"], ds.owner_id)
        a2 = HistoryAnalyzer(sub, a.client, a.store, a.chat_id,
                             cancel_event=a.cancel_event, progress=a.progress_cb)
        dyn = await a2.dynamics(unit, max_pairs=1)
        text = (hdr + f"\n🔄 Сравнение периодов: {pa['key']} ({pa['start']}—{pa['end']}) "
                f"против {pb['key']} ({pb['start']}—{pb['end']})\n\n"
                + SEP + "\n" + reports.format_dynamics(dyn))
        await self._send_plain(text)
        return text

    async def _period_report(self, mode: str, a: HistoryAnalyzer, ds: HistoryDataset,
                             source: str, meta: dict) -> str:
        times = ds.ts()
        if not times:
            await self._send_plain("⚠️ Нет сообщений с датами — анализ периода невозможен.")
            return ""
        last = max(times)
        days = {"day": 1, "week": 7, "month": 30}[mode]
        start = last - timedelta(days=days)
        sub_msgs = [m for m in ds.msgs if m.get("ts") and m["ts"] >= start]
        if not sub_msgs:
            sub_msgs = [m for m in ds.msgs if m.get("ts") and m["ts"].date() == last.date()]
        sub_ds = HistoryDataset(sub_msgs, ds.owner_id, source=source, meta=meta)
        title = {"day": "анализ дня", "week": "анализ недели", "month": "анализ месяца"}[mode]
        await self._send_plain(
            f"🗓 {title.capitalize()}: последние {days} дн. до {last:%d.%m.%Y %H:%M} "
            f"· сообщений: {len(sub_ds)}"
        )
        if not sub_ds.msgs:
            return ""
        a2 = HistoryAnalyzer(sub_ds, a.client, a.store, self.chat_id,
                             cancel_event=a.cancel_event, progress=a.progress_cb)
        run = HistoryAnalyzerRun(a2)
        names = ["semantic", "reciprocity", "events", "patterns", "profiles", "unique"]
        mods = await run.all_modules(names)
        v = await a2.verdict(mods)
        parts = dict(mods)
        parts["verdict"] = v
        hdr = reports.header(sub_ds, source, meta)
        text = hdr + "\n\n" + SEP + "\n" + "\n\n".join([
            reports.format_emotions(parts.get("semantic") or {}),
            reports.format_reciprocity(parts.get("reciprocity") or {}),
            reports.format_events(parts.get("events") or {}),
            reports.format_patterns(parts.get("patterns") or {}),
            reports.format_profiles(parts.get("profiles") or {}),
            reports.format_verdict(v),
            reports.format_unique(parts.get("unique") or {}),
        ])
        await self._send_plain(text)
        return text

    async def _export(self, ds: HistoryDataset, source: str, meta: dict) -> str:
        last = self.store.last_report(self.chat_id)
        if last and last.get("text"):
            text, kind = last["text"], last.get("kind") or "report"
        else:
            # Собираем полный отчёт заново (используя кэш)
            cancel_ev = asyncio.Event()
            progress = await self._progress_factory()
            a = HistoryAnalyzer(ds, self.client, self.store, self.chat_id,
                                cancel_event=cancel_ev, progress=progress)
            text = await self._full_report(a, ds, source, meta, deep=False, send=False)
            kind = "full"
        ts = time.strftime("%Y-%m-%d_%H-%M")
        filename = f"history_{self.chat_id}_{ts}.txt"
        data = text.encode("utf-8")
        base_dir = os.path.dirname(os.path.abspath(self.store.db_path))
        exp_dir = os.path.join(base_dir, "exports")
        try:
            os.makedirs(exp_dir, exist_ok=True)
            with open(os.path.join(exp_dir, filename), "w", encoding="utf-8") as f:
                f.write(text)
        except Exception as exc:  # noqa: BLE001
            log.debug("export file save: %s", exc)
        try:
            await self.sender.document(data, filename,
                                       caption=f"📄 Экспорт отчёта .history ({kind}), {len(data)} байт")
        except Exception as exc:  # noqa: BLE001
            await self._send_plain(f"⚠️ Не удалось отправить файл ({exc}); отправляю текстом.")
            await self._send_plain(text)
        return text

    def _context_view(self, ds: HistoryDataset, rest: list[str]) -> str:
        if not rest:
            return "⚠️ `.history context <message_id>` — показать оригинальный контекст сообщения."
        try:
            mid = int(re.sub(r"\D", "", rest[0]))
        except Exception:
            return "⚠️ Нужен числовой ID сообщения: `.history context 123`."
        msgs = ds.msgs
        idx = next((i for i, m in enumerate(msgs) if m.get("message_id") == mid), None)
        if idx is None:
            return f"❌ Сообщение с id={mid} не найдено в загруженной истории."
        lo, hi = max(0, idx - 4), min(len(msgs), idx + 5)
        lines = [f"🔎 Контекст сообщения id={mid} (до и после):"]
        for i in range(lo, hi):
            m = msgs[i]
            mark = "➡️" if i == idx else "   "
            del_mark = " (удалено)" if m.get("deleted") else ""
            text = _quote(m.get("text") or "", 220) or "(без текста)"
            lines.append(f"{mark} [id={m.get('message_id')}] {_fmt_ts(m.get('ts'), True)} "
                         f"{m.get('label')}{del_mark}: {text}")
        return "\n".join(lines)

    @staticmethod
    def help_text() -> str:
        return (
            "📊 *Команды .history*\n\n"
            "• `.history [50-30000|all]` — статистика + AI-отчёт\n"
            "• `.history ai` — глубокий интеллектуальный анализ\n"
            "• `.history verdict` — итоговый AI-вердикт\n"
            "• `.history psycho` — стиль и особенности общения\n"
            "• `.history love` — взаимность и внимание (без выводов о чувствах)\n"
            "• `.history dynamics [day|week|month]` — динамика по периодам\n"
            "• `.history patterns` — закономерности\n"
            "• `.history pauses` — паузы и скорость ответов\n"
            "• `.history warm` — тёплые моменты\n"
            "• `.history cold` — неоднозначные и конфликтные моменты\n"
            "• `.history conflicts` — разбор конфликтных эпизодов\n"
            "• `.history events` — важные события\n"
            "• `.history topics` — темы\n"
            "• `.history words` — слова и повторяющиеся выражения\n"
            "• `.history compare [day|week|month]` — сравнить два периода\n"
            "• `.history day` / `.history week` / `.history month` — анализ периода\n"
            "• `.history ask <вопрос>` — вопрос по переписке\n"
            "• `.history context <id>` — оригинальный контекст сообщения\n"
            "• `.history export` — экспорт отчёта файлом .txt\n"
            "• `.history stop` — отменить длительный анализ\n"
            "• `.history clear` — очистить кэш анализа этого чата\n"
        ).replace("`", "").replace("*", "")
