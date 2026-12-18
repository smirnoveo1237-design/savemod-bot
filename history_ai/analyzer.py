"""AI-модули анализа переписки.

Каждый модуль:
1. считает факты локально (core.py);
2. при необходимости зовёт ИИ структурированным JSON-запросом;
3. проверяет, что все ID/даты/цитаты существуют в исходной переписке;
4. кэширует результат по отпечатку входных сообщений.

ИИ не выдумывает статистику: числа приходят из core.py. Ответы ИИ без
подтверждения в сообщениях отбрасываются/помечаются.
"""

from __future__ import annotations

import json
import re
from datetime import datetime

from .core import (
    ADDRESS_RE, CATEGORIES, CONFLICT_RE, EVENT_TYPES, GRATITUDE_RE, STYLE_KINDS,
    SUPPORT_RE, WARM_RE, HistoryDataset, _compact_stats, _fmt_ts, _quote,
)

FORBIDDEN_FEELINGS = re.compile(
    r"\b(?:он[аи]?\s+люб(?:ит|ят)|ты\s+люб(?:ишь|ишь\s+его|ишь\s+её)|"
    r"люблю\s+тебя|любит\s+тебя|влюблен\w*|привязан\w*|"
    r"настоящ\w*\s+чувств\w*|сильнее\s+привязан\w*)\b",
    re.IGNORECASE,
)


class AnalysisCancelled(Exception):
    pass


class _InvalidSchema(Exception):
    pass


def _relevant_text(obj) -> str:
    if isinstance(obj, str):
        return obj
    return json.dumps(obj, ensure_ascii=False)


def _no_feelings(obj) -> tuple[bool, str]:
    t = _relevant_text(obj)
    m = FORBIDDEN_FEELINGS.search(t)
    if m:
        return False, (f"недопустимая формулировка о чувствах: «{m.group(0)}». "
                       "Говори только о наблюдаемом поведении.")
    return True, ""


def _clamp_conf(v) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.5
    return max(0.0, min(1.0, round(f, 2)))


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def _quote_verified(quote: str, msg_text: str) -> str:
    """Возвращает дословный фрагмент из сообщения или '' (цитата выдумана)."""
    q = _norm_text(quote).strip("«»\"' ")
    t = _norm_text(msg_text)
    if not q or not t:
        return ""
    if q in t:
        # вернуть исходный регистр из сообщения
        idx = t.find(q)
        return " ".join(msg_text.split())[idx:idx + len(q)]
    # Попробуем самое длинное слово из цитаты
    for word in sorted(re.findall(r"[а-яёa-z0-9]+", q), key=len, reverse=True):
        if len(word) >= 4 and word in t:
            return word
    return ""


def verify_per_message(ds: HistoryDataset, items, *, id_field="message_id",
                       text_field="explanation", quote_field="quote",
                       default_level="OBSERVATION", allowed_field=None,
                       allowed_values=None, min_confidence=0.0) -> list[dict]:
    """Оставляет только элементы с реальным message_id; правит дату/автора/цитату."""
    out: list[dict] = []
    seen: set = set()
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        try:
            mid = int(raw.get(id_field))
        except (TypeError, ValueError):
            continue
        m = ds.by_id.get(mid)
        if not m:
            continue
        if allowed_field and allowed_values:
            val = str(raw.get(allowed_field) or "").strip().lower()
            match = next((a for a in allowed_values if a.lower() == val), None)
            if match is None:
                # мягкая нормализация по подстроке
                match = next((a for a in allowed_values if a.lower() in val or val in a.lower()), None)
            if match is None:
                continue
            raw[allowed_field] = match
        conf = _clamp_conf(raw.get("confidence", 0.5))
        if conf < min_confidence:
            continue
        expl = str(raw.get(text_field) or "").strip()
        if not expl:
            continue
        expl = expl[:400]
        ok, _err = _no_feelings(expl)
        if not ok:
            continue
        quote = ""
        if quote_field:
            quote = _quote_verified(str(raw.get(quote_field) or ""), m.get("text") or "")
        ctx_ids = []
        for cid in raw.get("context_ids") or raw.get("related_ids") or []:
            try:
                c = int(cid)
            except (TypeError, ValueError):
                continue
            if c in ds.by_id and c != mid:
                ctx_ids.append(c)
        level = str(raw.get("level") or default_level).upper()
        if level not in ("FACT", "OBSERVATION", "INTERPRETATION", "HYPOTHESIS"):
            level = default_level
        key = (mid, raw.get(allowed_field) if allowed_field else "", expl[:60])
        if key in seen:
            continue
        seen.add(key)
        item = {
            "message_id": mid,
            "date": _fmt_ts(m.get("ts"), with_year=True),
            "ts": m.get("ts").strftime("%Y-%m-%d %H:%M:%S") if m.get("ts") else "",
            "sender": m.get("label"),
            "quote": quote,
            "context_ids": ctx_ids[:6],
            "confidence": conf,
            "level": level,
            "explanation": expl,
        }
        if allowed_field:
            item[allowed_field] = raw.get(allowed_field)
        out.append(item)
    out.sort(key=lambda x: x.get("ts") or "")
    return out


def _batches(msgs: list[dict], size: int, max_batches: int) -> list[list[dict]]:
    if not msgs:
        return []
    chunks = [msgs[i:i + size] for i in range(0, len(msgs), size)]
    if len(chunks) <= max_batches:
        return chunks
    # Равномерно по времени: сохраняем и начало, и конец
    idxs = sorted({round(i * (len(chunks) - 1) / (max_batches - 1)) for i in range(max_batches)}) \
        if max_batches > 1 else [0]
    return [chunks[i] for i in idxs]


def _validator_keys(required_keys: list[str], list_key: str | None = None):
    def _v(obj):
        if not isinstance(obj, dict):
            return False, "ожидался JSON-объект"
        for k in required_keys:
            if k not in obj:
                return False, f"нет обязательного ключа {k}"
        if list_key is not None:
            if not isinstance(obj.get(list_key), list):
                return False, f"{list_key} должен быть списком"
            if len(obj[list_key]) > 80:
                return False, f"{list_key}: слишком много элементов"
        ok, err = _no_feelings(obj)
        if not ok:
            return False, err
        return True, ""
    return _v


class HistoryAnalyzer:
    """Набор AI-модулей поверх одного датасета переписки."""

    PROMPT_VERSION = "v1"

    def __init__(self, ds: HistoryDataset, client, store, chat_id: int,
                 cancel_event=None, progress=None):
        self.ds = ds
        self.client = client
        self.store = store
        self.chat_id = chat_id
        self.cancel_event = cancel_event
        self.progress_cb = progress
        self.stage = ""
        self.used_cache = 0
        self.ai_calls_start = getattr(client, "calls", 0)
        self.ai_cache_start = getattr(client, "cache_hits", 0)

    # --- инфраструктура -----------------------------------------------------
    def _check_cancel(self):
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise AnalysisCancelled("анализ отменён пользователем")

    async def progress(self, text: str):
        self.stage = text
        self._check_cancel()
        if self.progress_cb:
            try:
                await self.progress_cb(text)
            except Exception:
                pass

    def _labels_line(self) -> str:
        labs = self.ds.labels()
        return ", ".join(f"{lab} (uid={uid})" for uid, lab in labs.items()) or "—"

    async def _cached_json(self, kind: str, msgs: list[dict], prompt: str,
                           validator, *, extra: str = "", max_tokens: int = 1800,
                           system: str | None = None):
        key = self.store.make_key(
            self.PROMPT_VERSION, kind, self.client.provider_label,
            self.ds.owner_id, self.ds.fingerprint(msgs, extra),
        )
        cached = self.store.get_cache(key)
        if cached is not None:
            self.used_cache += 1
            if hasattr(self.client, "cache_hits"):
                self.client.cache_hits += 1
            return cached, ""
        self._check_cancel()
        obj, err = await self.client.json(prompt, validator, system=system,
                                          max_tokens=max_tokens)
        if obj is not None:
            self.store.set_cache(key, obj, chat_id=self.chat_id, kind=kind)
        return obj, err

    def _sys(self) -> str:
        return (
            "Ты — аккуратный русскоязычный аналитик переписки. Отвечай ТОЛЬКО "
            "на русском языке. Не выдумывай факты, цитаты, даты и статистику. "
            "Опирайся только на переданные сообщения и метрики. Разделяй FACT "
            "(проверяемый факт), OBSERVATION (наблюдение), INTERPRETATION "
            "(осторожная интерпретация) и HYPOTHESIS (предположение). Не делай "
            "выводов о любви, привязанности или истинных чувствах. Указывай "
            "уверенность 0..1. Возвращай только валидный JSON."
        )

    def _stats_block(self, st: dict | None = None) -> str:
        st = st or self.ds.stats()
        c = _compact_stats(st)
        return json.dumps(c, ensure_ascii=False)

    def _context_msgs(self, msgs: list[dict], batch: list[dict]) -> list[dict]:
        """Добавляет по одному соседу до/после к выбранным сообщениям."""
        idx = {id(m): i for i, m in enumerate(msgs)}
        ids = {id(m) for m in batch}
        extra = []
        for m in batch:
            i = idx.get(id(m), 0)
            for j in (i - 1, i + 1):
                if 0 <= j < len(msgs) and id(msgs[j]) not in ids:
                    ids.add(id(msgs[j]))
                    extra.append(msgs[j])
        allm = list(batch) + extra
        allm.sort(key=lambda x: (x["ts"] is None, x["ts"] or datetime.min))
        return allm

    # --- модуль 1: семантический анализ -------------------------------------
    async def semantic(self, msgs: list[dict] | None = None,
                       max_batches: int = 12, batch_size: int = 36) -> dict:
        msgs = self.ds.msgs if msgs is None else msgs
        if not msgs:
            return {"events": [], "note": "нет сообщений", "coverage": "0/0"}
        batches = _batches(msgs, batch_size, max_batches)
        all_events: list[dict] = []
        errors: list[str] = []
        done = 0
        for n, batch in enumerate(batches, 1):
            self._check_cancel()
            await self.progress(f"🧠 Семантический анализ: пакет {n}/{len(batches)}")
            ctx = self._context_msgs(msgs, batch) if len(msgs) <= 400 else batch
            prompt = (
                "Задача: семантический анализ сообщений с учётом контекста.\n"
                f"Участники: {self._labels_line()}.\n"
                "Категории (выбирай ТОЛЬКО из списка): " + ", ".join(CATEGORIES) + ".\n"
                "Правила:\n"
                "• Не определяй эмоцию только по эмодзи или ключевому слову.\n"
                "• Учитывай иронию, сарказм, дружеские подколы и привычный стиль.\n"
                "• Не выдавай предположения о чувствах за факт.\n"
                "• В message_id указывай ID из списка. В quote — дословный короткий "
                "фрагмент из этого сообщения.\n"
                "• explanation — до 20 слов, осторожно. confidence — 0..1.\n"
                "• level: OBSERVATION или INTERPRETATION или HYPOTHESIS (FACT только "
                "для явно выраженных эмоций вроде прямой благодарности).\n"
                "• Если событий мало — верни меньше; ничего не выдумывай.\n"
                "Верни JSON: {\"events\":[{\"message_id\":123,\"category\":\"...\","
                "\"quote\":\"...\",\"explanation\":\"...\",\"context_ids\":[124],"
                "\"confidence\":0.7,\"level\":\"OBSERVATION\"}]}\n\n"
                "Сообщения:\n" + self.ds.transcript(ctx, cap=90, max_chars=6500)
            )
            validator = _validator_keys(["events"], "events")
            obj, err = await self._cached_json(
                "semantic", ctx, prompt, validator,
                extra=f"batch={n}|ids=" + ",".join(str(m.get('message_id')) for m in batch),
                system=self._sys(), max_tokens=2000,
            )
            if obj is None:
                errors.append(err)
                continue
            verified = verify_per_message(
                self.ds, obj.get("events"), allowed_field="category",
                allowed_values=CATEGORIES, default_level="OBSERVATION",
            )
            all_events.extend(verified)
            done += len(batch)
        # Дедупликация
        uniq: list[dict] = []
        seen: set = set()
        for e in sorted(all_events, key=lambda x: x.get("ts") or ""):
            k = (e["message_id"], e.get("category"))
            if k in seen:
                continue
            seen.add(k)
            uniq.append(e)
        return {
            "events": uniq,
            "errors": errors[:3],
            "coverage": f"{min(done, len(msgs))}/{len(msgs)}",
            "ai_ok": bool(uniq) or not errors,
        }

    # --- модуль 2: динамика --------------------------------------------------
    def _local_changes(self, a: dict, b: dict) -> list[dict]:
        out: list[dict] = []
        ta, tb = a["total"], b["total"]
        if ta and tb:
            pct = round(100 * (tb - ta) / ta)
            if abs(pct) >= 25:
                out.append({"aspect": "количество сообщений",
                            "text": f"{ta} → {tb} ({pct:+d}%)",
                            "level": "FACT", "confidence": 0.95})
        qa = a["questions_total"] / ta if ta else 0
        qb = b["questions_total"] / tb if tb else 0
        if ta and tb and abs(qb - qa) >= 0.08:
            out.append({"aspect": "частота вопросов",
                        "text": f"{round(100 * qa)}% → {round(100 * qb)}%",
                        "level": "FACT", "confidence": 0.9})
        pa = {p["uid"]: p for p in a["participants"]}
        pb = {p["uid"]: p for p in b["participants"]}
        for uid in set(pa) & set(pb):
            la = pa[uid]["label"]
            wa = (pa[uid]["warm"] + pa[uid]["support"]) / max(1, pa[uid]["count"])
            wb = (pb[uid]["warm"] + pb[uid]["support"]) / max(1, pb[uid]["count"])
            if abs(wb - wa) >= 0.15:
                out.append({"aspect": f"тёплые/поддерживающие сигналы ({la})",
                            "text": f"{wa:.2f} → {wb:.2f} на сообщение",
                            "level": "OBSERVATION", "confidence": 0.7})
            if pa[uid]["median_response"] and pb[uid]["median_response"]:
                ra, rb = pa[uid]["median_response"], pb[uid]["median_response"]
                if (ra and rb) and (max(ra, rb) / max(1, min(ra, rb)) >= 1.5):
                    out.append({"aspect": f"медиана ответа ({la})",
                                "text": f"{int(ra)} с → {int(rb)} с",
                                "level": "FACT", "confidence": 0.85})
        return out

    async def dynamics(self, unit: str = "week", max_pairs: int = 8,
                       msgs: list[dict] | None = None) -> dict:
        msgs = self.ds.msgs if msgs is None else msgs
        ds = HistoryDataset(msgs, self.ds.owner_id) if msgs is not self.ds.msgs else self.ds
        periods = ds.periods(unit)
        compact = [{
            "key": p["key"], "start": p["start"], "end": p["end"],
            "total": p["stats"]["total"],
            "participants": [{"label": x["label"], "count": x["count"],
                              "share": x["share"], "avg_len": x["avg_len"],
                              "questions": x["questions"],
                              "median_response": x["median_response"]}
                             for x in p["stats"]["participants"]],
            "pauses": p["stats"]["pauses"],
        } for p in periods]
        if len(periods) < 2:
            return {"unit": unit, "periods": compact, "changes": [],
                    "local_changes": [], "note": "для сравнения периодов нужно минимум 2 периода"}
        changes: list[dict] = []
        local_changes: list[dict] = []
        errors: list[str] = []
        pairs = list(zip(periods, periods[1:]))[-max_pairs:]
        for n, (pa, pb) in enumerate(pairs, 1):
            self._check_cancel()
            await self.progress(f"📈 Динамика: {pa['key']} → {pb['key']} ({n}/{len(pairs)})")
            local_changes.extend([
                dict(c, **{"from": pa["key"], "to": pb["key"]})
                for c in self._local_changes(pa["stats"], pb["stats"])
            ])
            prompt = (
                "Задача: сравнить два соседних периода переписки и описать КОНКРЕТНЫЕ "
                "изменения (не пересказ статистики).\n"
                f"Период A: {pa['key']} ({pa['start']} — {pa['end']})\n"
                f"Период B: {pb['key']} ({pb['start']} — {pb['end']})\n"
                f"Участники: {self._labels_line()}.\n"
                "Метрики A: " + json.dumps(pa["stats"], ensure_ascii=False) + "\n"
                "Метрики B: " + json.dumps(pb["stats"], ensure_ascii=False) + "\n"
                "Сообщения A:\n" + ds.transcript(pa["messages"], cap=14, max_chars=2200) + "\n"
                "Сообщения B:\n" + ds.transcript(pb["messages"], cap=14, max_chars=2200) + "\n"
                "Правила: опирайся на метрики и сообщения; evidence_ids — реальные ID; "
                "не выдумывай; учитывай, что при малом числе сообщений выводы ненадёжны; "
                "не утверждай о чувствах.\n"
                "Верни JSON: {\"changes\":[{\"aspect\":\"...\",\"description\":\"...\","
                "\"evidence_ids\":[123],\"confidence\":0.7,\"level\":\"OBSERVATION\"}]}"
            )
            pair_msgs = pa["messages"] + pb["messages"]
            obj, err = await self._cached_json(
                "dynamics", pair_msgs, prompt,
                _validator_keys(["changes"], "changes"),
                extra=f"{unit}|{pa['key']}|{pb['key']}", system=self._sys(),
                max_tokens=1500,
            )
            if obj is None:
                errors.append(err)
                continue
            valid_ids = {m["message_id"] for m in pair_msgs if m.get("message_id") is not None}
            for raw in obj.get("changes") or []:
                if not isinstance(raw, dict):
                    continue
                desc = str(raw.get("description") or "").strip()[:400]
                if not desc:
                    continue
                ok, _ = _no_feelings(desc)
                if not ok:
                    continue
                ev = []
                for cid in raw.get("evidence_ids") or []:
                    try:
                        c = int(cid)
                    except (TypeError, ValueError):
                        continue
                    if c in valid_ids:
                        ev.append(c)
                if not ev and raw.get("evidence_ids"):
                    continue  # все ссылки выдуманы
                changes.append({
                    "from": pa["key"], "to": pb["key"],
                    "aspect": str(raw.get("aspect") or "изменение")[:80],
                    "description": desc,
                    "evidence_ids": ev[:6],
                    "confidence": _clamp_conf(raw.get("confidence", 0.5)),
                    "level": str(raw.get("level") or "OBSERVATION").upper()
                    if str(raw.get("level") or "OBSERVATION").upper() in
                    ("FACT", "OBSERVATION", "INTERPRETATION", "HYPOTHESIS")
                    else "OBSERVATION",
                })
        return {"unit": unit, "periods": compact, "changes": changes,
                "local_changes": local_changes[:30], "errors": errors[:3]}

    # --- модуль 3: закономерности -------------------------------------------
    async def patterns(self, msgs: list[dict] | None = None) -> dict:
        msgs = self.ds.msgs if msgs is None else msgs
        if not msgs:
            return {"patterns": [], "note": "нет сообщений"}
        await self.progress("🔁 Поиск закономерностей")
        repeated = self.ds.repeated_phrases(msgs, min_count=2)
        signals = self.ds.local_signals(msgs, limit=40)
        prompt = (
            "Задача: найти ПОВТОРЯЮЩИЕСЯ сценарии и закономерности общения.\n"
            f"Участники: {self._labels_line()}.\n"
            "Метрики: " + self._stats_block(self.ds.stats(msgs)) + "\n"
            "Повторяющиеся фразы (локальный подсчёт): "
            + json.dumps(repeated[:12], ensure_ascii=False) + "\n"
            "Сигнальные сообщения: " + json.dumps(
                [{"id": s["message_id"], "date": s["date"], "sender": s["sender"],
                  "tags": s["tags"], "quote": s["quote"]} for s in signals[:25]],
                ensure_ascii=False) + "\n"
            "Переписка (выборка):\n" + self.ds.transcript(msgs, cap=60, max_chars=5000) + "\n"
            "Правила: закономерность — только при >= 2 подтверждённых случаях. "
            "Не называй единичное совпадение закономерностью. Указывай даты, "
            "примеры message_id, участников, уверенность и альтернативные объяснения.\n"
            "Верни JSON: {\"patterns\":[{\"description\":\"...\",\"occurrences\":2,"
            "\"dates\":[\"03.11\"],\"example_ids\":[123,456],\"participants\":[\"...\"],"
            "\"confidence\":0.6,\"alternatives\":\"...\",\"level\":\"OBSERVATION\"}]}"
        )
        validator = _validator_keys(["patterns"], "patterns")
        obj, err = await self._cached_json(
            "patterns", msgs, prompt, validator, extra="patterns",
            system=self._sys(), max_tokens=1800,
        )
        out: list[dict] = []
        if obj is not None:
            for raw in obj.get("patterns") or []:
                if not isinstance(raw, dict):
                    continue
                try:
                    occ = int(raw.get("occurrences") or 0)
                except (TypeError, ValueError):
                    occ = 0
                desc = str(raw.get("description") or "").strip()[:400]
                if occ < 2 or not desc:
                    continue
                ok, _ = _no_feelings(desc)
                if not ok:
                    continue
                ids = []
                for cid in raw.get("example_ids") or []:
                    try:
                        c = int(cid)
                    except (TypeError, ValueError):
                        continue
                    if c in self.ds.by_id:
                        ids.append(c)
                if raw.get("example_ids") and not ids:
                    continue
                out.append({
                    "description": desc, "occurrences": occ,
                    "dates": [str(d)[:20] for d in (raw.get("dates") or [])][:8],
                    "example_ids": ids[:8],
                    "participants": [str(p)[:40] for p in (raw.get("participants") or [])][:5],
                    "confidence": _clamp_conf(raw.get("confidence", 0.5)),
                    "alternatives": str(raw.get("alternatives") or "не указаны")[:300],
                    "level": "OBSERVATION",
                })
        # Локальные повторяющиеся фразы — проверяемая опора (не выдаём за ИИ)
        local = [{
            "phrase": r["phrase"], "count": r["count"],
            "message_ids": r["message_ids"][:5], "dates": r["dates"][:5],
            "labels": r["labels"],
        } for r in repeated[:8]]
        return {"patterns": out, "local_repeated": local, "error": err if obj is None else ""}

    # --- модуль 4: важные события -------------------------------------------
    async def events(self, msgs: list[dict] | None = None) -> dict:
        msgs = self.ds.msgs if msgs is None else msgs
        if not msgs:
            return {"events": [], "note": "нет сообщений"}
        await self.progress("🧩 Поиск важных событий")
        signals = self.ds.local_signals(msgs, limit=50)
        windows = self.ds.conflict_candidates(msgs, limit=4)
        prompt = (
            "Задача: найти важные события переписки и построить хронологию.\n"
            f"Участники: {self._labels_line()}.\n"
            "Возможные типы (только из списка): " + "; ".join(EVENT_TYPES) + ".\n"
            "Метрики: " + self._stats_block(self.ds.stats(msgs)) + "\n"
            "Локальные кандидаты (по словарям, могут быть неточны): "
            + json.dumps([{"id": s["message_id"], "date": s["date"],
                           "sender": s["sender"], "tags": s["tags"]} for s in signals[:30]],
                          ensure_ascii=False) + "\n"
            + ("Окна конфликтов:\n" + "\n---\n".join(w["transcript"] for w in windows[:2]) + "\n" if windows else "")
            + "Переписка (выборка):\n" + self.ds.transcript(msgs, cap=80, max_chars=6500) + "\n"
            "Правила: событие подтверждай реальными message_id; не выдумывай даты и "
            "цитаты; не приписывай мотивы; первые события — только по порядку сообщений; "
            "указывай уверенность; level — OBSERVATION/INTERPRETATION/HYPOTHESIS.\n"
            "Верни JSON: {\"events\":[{\"type\":\"...\",\"message_id\":123,"
            "\"context_ids\":[122,124],\"date\":\"03.11\",\"description\":\"...\","
            "\"quote\":\"...\",\"confidence\":0.7,\"level\":\"OBSERVATION\"}]}"
        )
        obj, err = await self._cached_json(
            "events", msgs, prompt, _validator_keys(["events"], "events"),
            extra="events", system=self._sys(), max_tokens=2000,
        )
        out: list[dict] = []
        if obj is not None:
            verified = verify_per_message(
                self.ds, obj.get("events"), allowed_field="type",
                allowed_values=EVENT_TYPES, default_level="OBSERVATION",
                text_field="description",
            )
            # Для "первые" события проверяем, что это действительно первое по типу
            seen_types: set = set()
            for ev in verified:
                t = ev.get("type", "")
                if t.startswith("первые") or t.startswith("первое"):
                    if t in seen_types:
                        continue
                    seen_types.add(t)
                out.append(ev)
        return {"events": out, "error": err if obj is None else "",
                "local_candidates_count": len(signals)}

    # --- модуль 5: профили участников ---------------------------------------
    def _local_profiles(self, msgs: list[dict]) -> list[dict]:
        st = self.ds.stats(msgs)
        out = []
        for p in st["participants"].values():
            style_bits = []
            if p["avg_len"] >= 100:
                style_bits.append("подробные сообщения")
            elif p["avg_len"] <= 25:
                style_bits.append("короткие сообщения")
            else:
                style_bits.append("средняя длина сообщений")
            if p["questions"] / max(1, p["count"]) >= 0.25:
                style_bits.append("часто задаёт вопросы")
            if p["humor"] >= 2:
                style_bits.append("часто использует юмор/смех")
            if p["warm"] + p["support"] >= 3:
                style_bits.append("часто тёплые/поддерживающие формулировки")
            if p["addresses"] >= 1:
                style_bits.append("использует ласковые обращения")
            if p["emoji"] >= 3:
                style_bits.append("активно использует эмодзи")
            out.append({
                "uid": p["uid"], "label": p["label"],
                "facts": {
                    "messages": p["count"], "share_pct": p["share"],
                    "avg_len": p["avg_len"], "questions": p["questions"],
                    "initiations": p["initiations"],
                    "median_response_sec": p["median_response"],
                    "active_days": p["active_days"],
                    "warm_hits": p["warm"], "support_hits": p["support"],
                    "gratitude_hits": p["gratitude"], "addresses": p["addresses"],
                    "humor_hits": p["humor"], "emoji": p["emoji"],
                },
                "observed_style": "; ".join(style_bits),
            })
        return out

    async def profiles(self, msgs: list[dict] | None = None) -> dict:
        msgs = self.ds.msgs if msgs is None else msgs
        local = self._local_profiles(msgs)
        if not msgs:
            return {"profiles": local, "source": "local", "note": "нет сообщений"}
        await self.progress("👤 Профили участников")
        prompt = (
            "Задача: описать наблюдаемые особенности общения каждого участника "
            "ИМЕННО в этой переписке. Это не психологический диагноз.\n"
            "Не делай категоричных выводов о личности; пиши «в этой переписке», "
            "«по наблюдаемым сообщениям». Не утверждай о чувствах.\n"
            "Метрики участников: " + json.dumps(local, ensure_ascii=False) + "\n"
            "Темы (частые слова): " + json.dumps(self.ds.stats(msgs)["bigrams"], ensure_ascii=False) + "\n"
            "Переписка (выборка):\n" + self.ds.transcript(msgs, cap=70, max_chars=5500) + "\n"
            "Верни JSON: {\"profiles\":[{\"label\":\"...\",\"style\":\"...\","
            "\"humor\":\"...\",\"questions\":\"...\",\"expressiveness\":\"...\","
            "\"gratitude\":\"...\",\"addresses\":\"...\",\"initiative\":\"...\","
            "\"detailed_answers\":\"...\",\"conversation_support\":\"...\","
            "\"topics\":\"...\",\"observations\":[\"...\"],\"confidence\":0.7}]}"
        )
        obj, err = await self._cached_json(
            "profiles", msgs, prompt, _validator_keys(["profiles"], "profiles"),
            extra="profiles", system=self._sys(), max_tokens=1800,
        )
        if obj is None:
            return {"profiles": local, "source": "local",
                    "error": err or "ИИ недоступен"}
        labels = {lab.lower(): lab for lab in self.ds.labels().values()}
        merged = []
        by_label = {}
        for raw in obj.get("profiles") or []:
            if not isinstance(raw, dict):
                continue
            lab = str(raw.get("label") or "").strip()
            match = labels.get(lab.lower())
            if not match:
                match = next((v for k, v in labels.items() if lab.lower() and (lab.lower() in k or k in lab.lower())), None)
            if not match:
                continue
            clean = {"label": match, "confidence": _clamp_conf(raw.get("confidence", 0.5))}
            for k in ("style", "humor", "questions", "expressiveness", "gratitude",
                      "addresses", "initiative", "detailed_answers",
                      "conversation_support", "topics"):
                v = str(raw.get(k) or "").strip()[:300]
                ok, _ = _no_feelings(v)
                clean[k] = v if ok else ""
            obs = []
            for o in (raw.get("observations") or [])[:5]:
                s = str(o or "").strip()[:300]
                ok, _ = _no_feelings(s)
                if ok and s:
                    obs.append(s)
            clean["observations"] = obs
            by_label[match] = clean
        for loc in local:
            entry = by_label.get(loc["label"])
            if entry:
                merged.append({"facts": loc["facts"], **entry})
            else:
                merged.append({"facts": loc["facts"], "label": loc["label"],
                               "observed_style": loc["observed_style"]})
        return {"profiles": merged, "source": "ai+local", "local": local}

    # --- модуль 6: взаимность -----------------------------------------------
    async def reciprocity(self, msgs: list[dict] | None = None) -> dict:
        msgs = self.ds.msgs if msgs is None else msgs
        local = self.ds.reciprocity(msgs)
        if not msgs:
            return {"local": local, "explanations": [], "note": "нет сообщений"}
        await self.progress("⚖️ Анализ взаимности")
        prompt = (
            "Задача: объяснить распределение наблюдаемой инициативы и внимания.\n"
            "ЗАПРЕЩЕНО писать «кто больше любит», «кто сильнее привязан» и делать "
            "выводы о чувствах по количеству сообщений или скорости ответа.\n"
            "Количественные показатели (посчитаны программно): "
            + json.dumps(local, ensure_ascii=False) + "\n"
            "Переписка (выборка):\n" + self.ds.transcript(msgs, cap=60, max_chars=4500) + "\n"
            "Верни JSON: {\"explanations\":[{\"label\":\"...\",\"text\":\"...\"}],"
            "\"observations\":[\"...\"],\"caveats\":\"...\",\"confidence\":0.7}"
        )
        obj, err = await self._cached_json(
            "reciprocity", msgs, prompt,
            _validator_keys(["explanations", "observations"]),
            extra="reciprocity", system=self._sys(), max_tokens=1400,
        )
        if obj is None:
            return {"local": local, "explanations": [], "observations": [],
                    "error": err or "ИИ недоступен", "source": "local"}
        expl = []
        for raw in obj.get("explanations") or []:
            if not isinstance(raw, dict):
                continue
            text = str(raw.get("text") or "").strip()[:500]
            ok, _ = _no_feelings(text)
            if ok and text:
                expl.append({"label": str(raw.get("label") or "")[:60], "text": text})
        return {
            "local": local, "source": "ai+local",
            "explanations": expl,
            "observations": [str(o)[:300] for o in (obj.get("observations") or [])[:6]],
            "caveats": str(obj.get("caveats") or "")[:300],
        }

    # --- модуль 7: конфликты -------------------------------------------------
    async def conflicts(self, msgs: list[dict] | None = None) -> dict:
        msgs = self.ds.msgs if msgs is None else msgs
        if not msgs:
            return {"episodes": [], "note": "нет сообщений"}
        await self.progress("⚠️ Анализ конфликтных эпизодов")
        windows = self.ds.conflict_candidates(msgs, limit=6)
        prompt = (
            "Задача: найти конфликтные эпизоды и разобрать их.\n"
            f"Участники: {self._labels_line()}.\n"
            "Правила: не приписывай мотивы без подтверждения; если контекста "
            "недостаточно — прямо напиши «недостаточно контекста»; отличай "
            "дружеские подколы от конфликта; указывай реальные ID.\n"
            + ("Окна-кандидаты (сообщения вокруг сигнальных слов):\n" +
               "\n---\n".join(f"Окно {i+1} (start={w['start_id']}, end={w['end_id']}):\n{w['transcript']}"
                              for i, w in enumerate(windows)) + "\n"
               if windows else "Явных сигнальных слов нет; проверь выборку переписки.\n")
            + "Переписка (выборка):\n" + self.ds.transcript(msgs, cap=60, max_chars=4000) + "\n"
            "Верни JSON: {\"episodes\":[{\"start_id\":123,\"end_id\":130,"
            "\"trigger_id\":125,\"cause\":\"...\",\"reactions\":\"...\","
            "\"development\":\"...\",\"ending\":\"...\",\"reconciliation\":\"да/нет/неясно\","
            "\"repeat\":\"...\",\"description\":\"...\",\"confidence\":0.6,"
            "\"level\":\"OBSERVATION\"}]}"
        )
        v = _validator_keys(["episodes"], "episodes")
        obj, err = await self._cached_json(
            "conflicts", msgs, prompt, v, extra="conflicts",
            system=self._sys(), max_tokens=2000,
        )
        out: list[dict] = []
        if obj is not None:
            for raw in obj.get("episodes") or []:
                if not isinstance(raw, dict):
                    continue
                try:
                    sid = int(raw.get("start_id")); eid = int(raw.get("end_id"))
                except (TypeError, ValueError):
                    continue
                if sid not in self.ds.by_id or eid not in self.ds.by_id:
                    continue
                desc = str(raw.get("description") or "").strip()[:400]
                cause = str(raw.get("cause") or "недостаточно контекста").strip()[:300]
                ok, _ = _no_feelings(desc + " " + cause)
                if not ok or not desc:
                    continue
                try:
                    tid = int(raw.get("trigger_id")) if raw.get("trigger_id") is not None else None
                except (TypeError, ValueError):
                    tid = None
                if tid not in self.ds.by_id:
                    tid = sid
                out.append({
                    "start_id": sid, "end_id": eid, "trigger_id": tid,
                    "start_date": _fmt_ts(self.ds.by_id[sid].get("ts"), True),
                    "end_date": _fmt_ts(self.ds.by_id[eid].get("ts"), True),
                    "cause": cause,
                    "reactions": str(raw.get("reactions") or "недостаточно контекста")[:300],
                    "development": str(raw.get("development") or "недостаточно контекста")[:300],
                    "ending": str(raw.get("ending") or "недостаточно контекста")[:300],
                    "reconciliation": str(raw.get("reconciliation") or "неясно")[:80],
                    "repeat": str(raw.get("repeat") or "неясно")[:200],
                    "description": desc,
                    "confidence": _clamp_conf(raw.get("confidence", 0.5)),
                    "level": str(raw.get("level") or "OBSERVATION").upper()
                    if str(raw.get("level") or "OBSERVATION").upper() in
                    ("FACT", "OBSERVATION", "INTERPRETATION", "HYPOTHESIS") else "OBSERVATION",
                })
        return {"episodes": out, "error": err if obj is None else "",
                "candidates": len(windows)}

    # --- модуль 8: сарказм и неоднозначность --------------------------------
    async def style_ambiguity(self, msgs: list[dict] | None = None,
                              max_batches: int = 4) -> dict:
        msgs = self.ds.msgs if msgs is None else msgs
        if not msgs:
            return {"items": [], "note": "нет сообщений"}
        batches = _batches(msgs, 30, max_batches)
        all_items: list[dict] = []
        errors: list[str] = []
        for n, batch in enumerate(batches, 1):
            self._check_cancel()
            await self.progress(f"🎭 Сарказм и неоднозначность: пакет {n}/{len(batches)}")
            prompt = (
                "Задача: классифицировать сарказм, иронию, дружеские подколы, шутки, "
                "двусмысленные фразы, скрытое недовольство, неоднозначные ответы.\n"
                "Типы (только из списка): " + ", ".join(STYLE_KINDS) + ".\n"
                f"Участники: {self._labels_line()}. Учитывай индивидуальный стиль "
                "и контекст; НЕ помечай дружескую шутку как конфликт из-за грубых слов.\n"
                "Сообщения:\n" + self.ds.transcript(self._context_msgs(msgs, batch) if len(msgs) <= 300 else batch,
                                                     cap=70, max_chars=5000) + "\n"
                "Верни JSON: {\"items\":[{\"message_id\":123,\"kind\":\"...\","
                "\"quote\":\"...\",\"explanation\":\"...\",\"confidence\":0.6,"
                "\"level\":\"INTERPRETATION\"}]}"
            )
            obj, err = await self._cached_json(
                "style", batch, prompt, _validator_keys(["items"], "items"),
                extra=f"style={n}|ids=" + ",".join(str(m.get('message_id')) for m in batch),
                system=self._sys(), max_tokens=1600,
            )
            if obj is None:
                errors.append(err)
                continue
            verified = verify_per_message(
                self.ds, obj.get("items"), allowed_field="kind",
                allowed_values=STYLE_KINDS, default_level="INTERPRETATION",
            )
            # сарказм/ирония/подколы — не факт конфликта
            for it in verified:
                it["not_conflict_note"] = "Это стилистическая классификация, не доказательство конфликта."
            all_items.extend(verified)
        uniq, seen = [], set()
        for it in sorted(all_items, key=lambda x: x.get("ts") or ""):
            k = (it["message_id"], it.get("kind"))
            if k in seen:
                continue
            seen.add(k)
            uniq.append(it)
        return {"items": uniq, "errors": errors[:3]}

    # --- модуль 9: паузы -----------------------------------------------------
    async def pauses(self, msgs: list[dict] | None = None) -> dict:
        msgs = self.ds.msgs if msgs is None else msgs
        local = self.ds.pauses(msgs)
        if not msgs:
            return {"local": local, "observations": [], "note": "нет сообщений"}
        await self.progress("⏸ Анализ пауз и возвращений к диалогу")
        prompt = (
            "Задача: осторожно проинтерпретировать паузы и скорость ответов.\n"
            "ЗАПРЕЩЕНО называть отсутствие ответа игнорированием без доказательств; "
            "скорость ответа — не мера заинтересованности. Опирайся на метрики.\n"
            "Метрики пауз (программно): " + json.dumps(
                {"summary": local["summary"], "longest": local["longest"][:5],
                 "participants": local["participants"]}, ensure_ascii=False) + "\n"
            "Переписка (выборка):\n" + self.ds.transcript(msgs, cap=50, max_chars=4200) + "\n"
            "Верни JSON: {\"observations\":[{\"text\":\"...\",\"evidence_ids\":[123],"
            "\"confidence\":0.6,\"level\":\"OBSERVATION\"}],\"caveats\":\"...\"}"
        )
        obj, err = await self._cached_json(
            "pauses", msgs, prompt,
            _validator_keys(["observations"], "observations"),
            extra="pauses", system=self._sys(), max_tokens=1400,
        )
        obs = []
        if obj is not None:
            for raw in obj.get("observations") or []:
                if not isinstance(raw, dict):
                    continue
                text = str(raw.get("text") or "").strip()[:400]
                ok, _ = _no_feelings(text)
                if not ok or not text:
                    continue
                ids = []
                for cid in raw.get("evidence_ids") or []:
                    try:
                        c = int(cid)
                    except (TypeError, ValueError):
                        continue
                    if c in self.ds.by_id:
                        ids.append(c)
                if raw.get("evidence_ids") and not ids:
                    continue
                obs.append({"text": text, "evidence_ids": ids[:5],
                            "confidence": _clamp_conf(raw.get("confidence", 0.5)),
                            "level": str(raw.get("level") or "OBSERVATION").upper()
                            if str(raw.get("level") or "OBSERVATION").upper() in
                            ("FACT", "OBSERVATION", "INTERPRETATION", "HYPOTHESIS")
                            else "OBSERVATION"})
        return {"local": local, "observations": obs,
                "caveats": str((obj or {}).get("caveats") or "")[:300],
                "error": err if obj is None else ""}

    # --- модуль 10: контекстная память --------------------------------------
    async def memory(self, unit: str = "week", max_periods: int = 8) -> dict:
        periods = self.ds.periods(unit)
        if not periods:
            return {"summaries": [], "note": "нет периодов"}
        selected = periods[-max_periods:]
        saved: list[dict] = []
        prev_summary: dict | None = None
        errors: list[str] = []
        for n, p in enumerate(selected, 1):
            self._check_cancel()
            await self.progress(f"🧠 Контекстная память: {p['key']} ({n}/{len(selected)})")
            stored = self.store.get_summary(self.chat_id, p["key"])
            fp = self.ds.fingerprint(p["messages"], extra=f"mem:{p['key']}")
            if stored and stored.get("_fp") == fp:
                prev_summary = stored
                saved.append(stored)
                continue
            prompt = (
                "Задача: сделать краткое структурированное summary периода "
                f"{p['key']} ({p['start']} — {p['end']}) для внутренней памяти анализа.\n"
                "Summary — вспомогательный контекст, не заменяет оригинальные сообщения.\n"
                f"Участники: {self._labels_line()}.\n"
                "Метрики периода: " + json.dumps(p["stats"], ensure_ascii=False) + "\n"
                "Summary предыдущего периода: " + json.dumps(prev_summary or {}, ensure_ascii=False) + "\n"
                "Сообщения периода:\n" + self.ds.transcript(p["messages"], cap=60, max_chars=5000) + "\n"
                "Верни JSON: {\"topics\":[\"...\"],\"events\":[{\"id\":123,\"text\":\"...\"}],"
                "\"repeated_addresses\":[\"...\"],\"previous_context\":\"...\","
                "\"open_topics\":[\"...\"],\"style_changes\":\"...\",\"related_event_ids\":[123]}"
            )
            v = _validator_keys(["topics", "events", "open_topics"])
            obj, err = await self._cached_json(
                "memory", p["messages"], prompt, v,
                extra=f"memory:{unit}:{p['key']}:prev={bool(prev_summary)}",
                system=self._sys(), max_tokens=1200,
            )
            if obj is None:
                errors.append(err)
                continue
            clean_events = []
            for ev in obj.get("events") or []:
                if not isinstance(ev, dict):
                    continue
                try:
                    mid = int(ev.get("id"))
                except (TypeError, ValueError):
                    continue
                if mid in self.ds.by_id:
                    clean_events.append({"id": mid, "text": str(ev.get("text") or "")[:200]})
            rel = []
            for cid in obj.get("related_event_ids") or []:
                try:
                    c = int(cid)
                except (TypeError, ValueError):
                    continue
                if c in self.ds.by_id:
                    rel.append(c)
            summary = {
                "_fp": fp,
                "period": p["key"], "start": p["start"], "end": p["end"],
                "topics": [str(t)[:80] for t in (obj.get("topics") or [])][:8],
                "events": clean_events[:8],
                "repeated_addresses": [str(t)[:60] for t in (obj.get("repeated_addresses") or [])][:6],
                "previous_context": str(obj.get("previous_context") or "")[:400],
                "open_topics": [str(t)[:100] for t in (obj.get("open_topics") or [])][:6],
                "style_changes": str(obj.get("style_changes") or "")[:300],
                "related_event_ids": rel[:8],
            }
            ok, _ = _no_feelings(summary)
            if not ok:
                errors.append("недопустимая формулировка в summary")
                continue
            self.store.save_summary(self.chat_id, p["key"], summary)
            prev_summary = summary
            saved.append(summary)
        return {"unit": unit, "summaries": saved, "errors": errors[:3]}

    # --- модуль 11: уникальные факты ----------------------------------------
    async def unique_facts(self, msgs: list[dict] | None = None) -> dict:
        msgs = self.ds.msgs if msgs is None else msgs
        local = self.ds.unique_facts_local(msgs)
        if not msgs:
            return {"facts": local, "ai_facts": [], "note": "нет сообщений"}
        await self.progress("💎 Поиск уникальных фактов")
        prompt = (
            "Задача: найти необычные/уникальные особенности переписки: внутренние шутки, "
            "повторяющиеся выражения, редкие обращения, самые содержательные разговоры, "
            "возврат к старым темам, необычные диалоги. Не выдумывай.\n"
            "Локальные факты (уже проверены): " + json.dumps(local, ensure_ascii=False) + "\n"
            "Повторяющиеся фразы: " + json.dumps(self.ds.repeated_phrases(msgs, 2)[:6], ensure_ascii=False) + "\n"
            "Переписка (выборка):\n" + self.ds.transcript(msgs, cap=60, max_chars=4500) + "\n"
            "Верни JSON: {\"observations\":[{\"text\":\"...\",\"message_ids\":[123],"
            "\"confidence\":0.6,\"level\":\"OBSERVATION\"}]}"
        )
        obj, err = await self._cached_json(
            "unique", msgs, prompt, _validator_keys(["observations"], "observations"),
            extra="unique", system=self._sys(), max_tokens=1400,
        )
        ai_facts: list[dict] = []
        if obj is not None:
            for raw in obj.get("observations") or []:
                if not isinstance(raw, dict):
                    continue
                text = str(raw.get("text") or "").strip()[:400]
                ok, _ = _no_feelings(text)
                if not ok or not text:
                    continue
                ids = []
                for cid in raw.get("message_ids") or []:
                    try:
                        c = int(cid)
                    except (TypeError, ValueError):
                        continue
                    if c in self.ds.by_id:
                        ids.append(c)
                if raw.get("message_ids") and not ids:
                    continue
                ai_facts.append({"text": text, "message_ids": ids[:5],
                                 "confidence": _clamp_conf(raw.get("confidence", 0.5)),
                                 "level": "OBSERVATION"})
        return {"facts": local, "ai_facts": ai_facts, "error": err if obj is None else ""}

    # --- модуль 12: AI VERDICT ----------------------------------------------
    def local_verdict(self, st: dict | None = None) -> dict:
        """Точный вердикт без ИИ (если модель недоступна) — честно помечен."""
        st = st or self.ds.stats()
        parts = []
        for p in st["participants"].values():
            parts.append(
                f"{p['label']}: {p['count']} сообщ. ({p['share']}%), ср. длина {p['avg_len']}, "
                f"вопросов {p['questions']}, начал диалогов {p['initiations']}"
                + (f", медиана ответа {int(p['median_response'])} с" if p["median_response"] else "")
            )
        map_ = ["📊 Картина (FACT): всего {} сообщений, {} участник(ов), {} дн.".format(
            st["total"], len(st["participants"]), st["days"])]
        map_.append("Инициатива (FACT): " + ", ".join(
            f"{p['label']} — {p['initiations']}" for p in st["participants"].values()))
        map_.append("Вопросы (FACT): {} задано, {} остались без ответа рядом".format(
            st["questions_total"], st["questions_unanswered"]))
        return {
            "source": "local",
            "overall": map_,
            "participants": parts,
            "initiative": ["См. показатели выше — они посчитаны программно."],
            "reciprocity": ["Количество сообщений и скорость ответа не измеряют чувства."],
            "emotional_dynamics": [
                f"Тёплых сигналов: {sum(p['warm'] for p in st['participants'].values())}, "
                f"поддержки: {sum(p['support'] for p in st['participants'].values())}, "
                f"конфликтных слов: {sum(p['conflict'] for p in st['participants'].values())}."
            ],
            "changes": ["Для оценки динамики запустите анализ при доступном ИИ."],
            "patterns": ["Повторяющиеся фразы считаются локально: `.history patterns`."],
            "events": ["События требуют ИИ-интерпретации; локальные кандидаты — в `.history warm` / `.history cold`."],
            "conflicts": ["Локально найдено сигнальных сообщений: {}.".format(
                sum(p['conflict'] for p in st['participants'].values()))],
            "care_support": ["См. показатели поддержки и благодарностей в статистике."],
            "interesting": ["Уникальные факты считаются локально: `.history words`."],
            "limitations": ["ИИ был недоступен — показана только локальная сводка. "
                            "Она не содержит интерпретаций и не заменяет AI Verdict."],
            "conclusion": ["Данные точные, но интерпретация ограничена отсутствием ИИ."],
            "evidence_ids": [],
            "confidence": 0.9,
        }

    async def verdict(self, modules: dict | None = None) -> dict:
        st = self.ds.stats()
        modules = modules or {}
        await self.progress("🤖 AI Verdict: сборка итогового отчёта")
        digest = {
            "stats": _compact_stats(st),
            "semantic": modules.get("semantic"),
            "dynamics": {k: v for k, v in (modules.get("dynamics") or {}).items()
                         if k in ("periods", "changes", "local_changes")},
            "patterns": (modules.get("patterns") or {}).get("patterns"),
            "local_repeated": (modules.get("patterns") or {}).get("local_repeated"),
            "events": (modules.get("events") or {}).get("events"),
            "profiles": (modules.get("profiles") or {}).get("profiles"),
            "reciprocity": (modules.get("reciprocity") or {}).get("explanations"),
            "reciprocity_local": modules.get("reciprocity_local"),
            "conflicts": (modules.get("conflicts") or {}).get("episodes"),
            "style": (modules.get("style") or {}).get("items"),
            "pauses": {k: v for k, v in (modules.get("pauses") or {}).items() if k in ("local", "observations")},
            "memory": (modules.get("memory") or {}).get("summaries"),
            "unique": modules.get("unique"),
        }
        if sum(len(_relevant_text(v)) for v in digest.values()) > 18000:
            # Ограничиваем самые тяжёлые списки
            digest["semantic"] = (digest.get("semantic") or {}).get("events", [])[:20]
            digest["events"] = digest.get("events", [])[:15]
            digest["style"] = (digest.get("style") or [])[:15]
            digest["conflicts"] = (digest.get("conflicts") or [])[:5]
        prompt = (
            "Задача: единый итоговый отчёт (AI Verdict) по переписке.\n"
            "Структура из 13 разделов (используй ключи ниже):\n"
            "overall — общая картина; participants — особенности каждого участника; "
            "initiative — распределение инициативы; reciprocity — взаимность; "
            "emotional_dynamics — эмоциональная динамика; changes — изменения за период; "
            "patterns — основные закономерности; events — важные события; "
            "conflicts — конфликтные эпизоды; care_support — внимание и поддержка; "
            "interesting — самые интересные наблюдения; limitations — ограничения анализа; "
            "conclusion — главный итог.\n"
            "Требования: естественный язык, не механическое перечисление статистики. "
            "Сопоставляй источники данных, не повторяй одно наблюдение в разных разделах, "
            "ищи противоречия между показателями, отмечай недостаток данных, приводи "
            "подтверждения (ID сообщений), отделяй FACT от OBSERVATION/INTERPRETATION/"
            "HYPOTHESIS. Не выдумывай факты, даты, цитаты и статистику. Не делай выводов "
            "о любви, привязанности или истинных чувствах. Каждый раздел — строка или "
            "массив строк (до 4 строк).\n"
            "Данные модулей (JSON):\n" + json.dumps(digest, ensure_ascii=False) + "\n"
            "Также верни evidence_ids — до 15 реальных ID сообщений, подтверждающих "
            "ключевые выводы, и confidence 0..1.\n"
            "Верни JSON с ключами: overall, participants, initiative, reciprocity, "
            "emotional_dynamics, changes, patterns, events, conflicts, care_support, "
            "interesting, limitations, conclusion, evidence_ids, confidence."
        )
        required = ["overall", "participants", "initiative", "reciprocity",
                    "emotional_dynamics", "changes", "patterns", "events",
                    "conflicts", "care_support", "interesting", "limitations",
                    "conclusion"]
        v = _validator_keys(required)
        # Кэш вердикта по сводке всех модулей
        key_msgs = self.ds.msgs
        obj, err = await self._cached_json(
            "verdict", key_msgs, prompt, v,
            extra="verdict:" + self.ds.fingerprint(
                key_msgs, extra=json.dumps(digest, ensure_ascii=False, default=str)[:4000]),
            system=self._sys(), max_tokens=2600,
        )
        if obj is None:
            lv = self.local_verdict(st)
            lv["error"] = err or "ИИ недоступен"
            lv["modules_with_ai"] = {
                k: bool(modules.get(k)) for k in
                ("semantic", "dynamics", "patterns", "events", "profiles",
                 "reciprocity", "conflicts", "style", "pauses", "unique")
            }
            return lv
        ev_ids = []
        for cid in obj.get("evidence_ids") or []:
            try:
                c = int(cid)
            except (TypeError, ValueError):
                continue
            if c in self.ds.by_id:
                ev_ids.append(c)
        out = {"source": "ai", "confidence": _clamp_conf(obj.get("confidence", 0.6)),
               "evidence_ids": ev_ids[:15]}
        for k in required:
            val = obj.get(k)
            if isinstance(val, list):
                out[k] = [str(x)[:500] for x in val if str(x).strip()][:5]
            else:
                out[k] = [str(val or "").strip()[:700]]
            if not out[k]:
                out[k] = ["—"]
        return out

    # --- AI ASK --------------------------------------------------------------
    async def ask(self, question: str, msgs: list[dict] | None = None) -> dict:
        question = (question or "").strip()
        if not question:
            return {"answer": None, "error": "пустой вопрос", "cited_ids": [], "messages": []}
        ds = self.ds if msgs is None else HistoryDataset(msgs, self.ds.owner_id)
        await self.progress("🔎 Поиск релевантных сообщений…")
        ret = ds.retrieve_for_question(question, limit=45)
        picked = ret["messages"]
        self._check_cancel()
        await self.progress("💬 ИИ отвечает на вопрос по переписке…")
        summaries = self.store.list_summaries(self.chat_id, limit=4) if self.store else []
        stats = ret["period_stats"]
        prompt = (
            "Задача: ответить на вопрос пользователя ТОЛЬКО по переписке ниже.\n"
            f"Вопрос: {question}\n"
            f"Участники: {', '.join(lab for lab in ds.labels().values()) or '—'}.\n"
            "Метрики выбранного набора (программно): " + json.dumps(stats, ensure_ascii=False) + "\n"
            "Краткая память прошлых периодов (вспомогательно): "
            + json.dumps(summaries, ensure_ascii=False)[:2000] + "\n"
            "Релевантные оригинальные сообщения (формат [id=.. | дата | автор]):\n"
            + ds.transcript(picked, cap=60, max_chars=6500) + "\n"
            "Правила:\n"
            "• Опирайся ТОЛЬКО на эти сообщения и метрики; если данных не хватает — "
            "прямо скажи об этом.\n"
            "• Приводи ID сообщений в виде [id=123] и даты для подтверждения.\n"
            "• Не выдумывай цитаты, даты и факты.\n"
            "• Отделяй FACT / OBSERVATION / INTERPRETATION / HYPOTHESIS.\n"
            "• Не утверждай о чувствах человека.\n"
            "Верни JSON: {\"answer\":\"...\",\"cited_ids\":[123],\"confidence\":0.7,"
            "\"limitations\":\"...\"}"
        )
        valid_ids = {m["message_id"] for m in picked if m.get("message_id") is not None}

        def _v(obj):
            if not isinstance(obj, dict):
                return False, "ожидался JSON-объект"
            if not isinstance(obj.get("answer"), str) or not obj["answer"].strip():
                return False, "нет поля answer"
            return _no_feelings(obj)

        key = self.store.make_key(
            self.PROMPT_VERSION, "ask", self.client.provider_label, self.ds.owner_id,
            self.ds.fingerprint(picked, extra=question + "|" + str(len(summaries))),
        )
        cached = self.store.get_cache(key)
        if cached is not None:
            obj, err = cached, ""
            self.used_cache += 1
        else:
            obj, err = await self.client.json(prompt, _v, system=self._sys(), max_tokens=1500)
            if obj is not None:
                self.store.set_cache(key, obj, chat_id=self.chat_id, kind="ask")
        evidence = [{
            "message_id": m.get("message_id"), "date": _fmt_ts(m.get("ts"), True),
            "sender": m.get("label"), "quote": _quote(m.get("text") or "", 120),
        } for m in picked]
        if obj is None:
            return {"answer": None, "error": err or "ИИ недоступен",
                    "cited_ids": [], "messages": evidence,
                    "relevant_count": ret["relevant_count"],
                    "fallback_retrieval": ret["fallback"]}
        cited = []
        for cid in obj.get("cited_ids") or []:
            try:
                c = int(cid)
            except (TypeError, ValueError):
                continue
            if c in valid_ids:
                cited.append(c)
        # Дополнительно вытащим ссылки вида [id=123] из текста
        for m in re.finditer(r"(?:id\s*=\s*|\[)(\d{1,12})(?:\]|)", obj.get("answer") or ""):
            c = int(m.group(1))
            if c in valid_ids and c not in cited:
                cited.append(c)
        return {
            "answer": str(obj.get("answer") or "").strip(),
            "cited_ids": cited[:20],
            "confidence": _clamp_conf(obj.get("confidence", 0.6)),
            "limitations": str(obj.get("limitations") or "")[:400],
            "messages": evidence,
            "relevant_count": ret["relevant_count"],
            "fallback_retrieval": ret["fallback"],
            "month_filter": ret.get("month_filter"),
            "source": "ai",
        }
