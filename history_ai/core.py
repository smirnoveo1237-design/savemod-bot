"""Точные (детерминированные) вычисления по переписке.

Всё количественное считается здесь программно; ИИ получает уже готовые
метрики и оригинальные сообщения только для интерпретации.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections import Counter
from datetime import datetime, timedelta

SESSION_GAP = 1800  # сек: пауза, после которой начинается новый диалог

STOPWORDS = {
    "и", "в", "во", "не", "что", "он", "на", "я", "с", "со", "как", "а", "то",
    "все", "всё", "она", "так", "его", "но", "да", "ты", "к", "у", "же", "вы",
    "за", "бы", "по", "только", "ее", "её", "мне", "было", "вот", "от", "меня",
    "еще", "ещё", "нет", "о", "из", "ему", "теперь", "когда", "даже", "ну",
    "вдруг", "ли", "если", "уже", "или", "ни", "быть", "был", "была", "были",
    "него", "до", "вас", "нибудь", "опять", "уж", "вам", "ведь", "там", "потом",
    "себя", "ничего", "ей", "может", "они", "тут", "где", "есть", "надо", "ней",
    "для", "мы", "тебя", "их", "чем", "была", "сам", "чтоб", "без", "будто",
    "чего", "раз", "тоже", "себе", "под", "будет", "ж", "тогда", "кто", "этот",
    "того", "потому", "этого", "какой", "совсем", "ним", "здесь", "этом",
    "один", "почти", "мой", "тем", "чтобы", "нее", "бы", "сейчас", "при", "эти",
    "нас", "про", "всего", "них", "какая", "много", "разве", "эту", "моя",
    "впрочем", "хорошо", "свою", "этой", "перед", "иногда", "лучше", "чуть",
    "том", "нельзя", "такой", "им", "более", "всегда", "конечно", "всю", "между",
    "это", "эта", "эти", "этот", "который", "которая", "которое", "которые",
    "та", "тот", "те", "тут", "так", "там", "туда", "сюда", "откуда", "куда",
    "просто", "очень", "можно", "нужно", "наверное", "вроде", "типа", "блин",
    "давай", "ладно", "ок", "окей", "ага", "угу", "ясно", "понятно", "кстати",
    "вообще", "ваще", "че", "чё", "что-то", "как-то", "это", "да", "нет",
    "the", "a", "an", "is", "are", "to", "of", "and", "in", "on", "it", "you",
    "i", "me", "my", "we", "he", "she", "they", "this", "that", "for", "with",
}

WARM_RE = re.compile(
    r"\b(?:любл\w*|скуча\w*|обним\w*|целу\w*|нежн\w*|спасиб\w*|молод\w*|"
    r"умниц\w*|красив\w*|солнышк\w*|зайк\w*|котик\w*|родн\w*|горжусь|"
    r"береги\w*|дорог\w*|прекрасн\w*|радост\w*|мил(?:ая|ый|ое|ые|о)|"
    r"соскучил\w*|приятн\w*|хорош(?:ая|ий|его|ую)|лучш(?:ая|ий|ее|ие))\b",
    re.IGNORECASE,
)
SUPPORT_RE = re.compile(
    r"\b(?:поддерж\w*|держись|получится|всё\s+будет\s+хорошо|все\s+будет\s+хорошо|"
    r"я\s+с\s+тобой|я\s+рядом|помогу|помочь|если\s+что|не\s+переживай|"
    r"не\s+волнуйся|отдохн\w*|ты\s+справишься|у\s+тебя\s+получится|верю\s+в\s+тебя)\b",
    re.IGNORECASE,
)
GRATITUDE_RE = re.compile(
    r"\b(?:спасиб\w*|благодар\w*|спс|пасиб\w*|ценю|признател\w*)\b", re.IGNORECASE
)
CONFLICT_RE = re.compile(
    r"\b(?:отстань|заткнись|надоел\w*|бесишь|достал\w*|не\s+пиши|не\s+сейчас|"
    r"не\s+до\s+тебя|мне\s+некогда|уйди|пофиг|всё\s+равно|все\s+равно|"
    r"тупая|тупой|дурак\w*|дура\b|идиот\w*|хватит|не\s+хочу\s+общаться|"
    r"сам\s+виноват|надоело|достало|бесит|раздража\w*|обидел\w*|злюсь|злой|злая)\b",
    re.IGNORECASE,
)
COLD_RE = re.compile(
    r"\b(?:ок|окей|ага|угу|ясно|понятно|норм|ладно|мда|хз|потом|позже|занят\w*)\b",
    re.IGNORECASE,
)
APOLOGY_RE = re.compile(
    r"\b(?:извини\w*|прости\w*|сорри|сорян|виноват\w*|мир|миримся|помиримся|"
    r"давай\s+не\s+будем\s+ссориться)\b",
    re.IGNORECASE,
)
HUMOR_RE = re.compile(r"(?:\)\)\)|\)\)|😂|🤣|😅|хаха|хех|ахах|лол|\bлмао\b|\bржу\b)", re.IGNORECASE)
ADDRESS_RE = re.compile(
    r"\b(?:зайк\w*|котик\w*|солнышк\w*|родн\w*|мил(?:ая|ый)|дорог\w*|любим\w*|"
    r"малыш\w*|детка|малыш|красав\w*|умниц\w*)\b", re.IGNORECASE
)
QUESTION_WORDS_RE = re.compile(
    r"\b(?:почему|зачем|как|где|когда|что|кто|какой|какая|какое|какие|сколько|"
    r"куда|откуда|чей|чья|разве|неужели)\b", re.IGNORECASE
)
ASK_ABOUT_OTHER_RE = re.compile(
    r"(?:как\s+ты|ты\s+как|как\s+дела|как\s+настроение|как\s+самочувствие|"
    r"у\s+тебя|как\s+прош[её]л|как\s+выходные|как\s+работа|как\s+уч[её]ба|"
    r"что\s+нового|чем\s+занимаешься|как\s+спал|как\s+день|как\s+ты\s+сегодня)",
    re.IGNORECASE,
)
CONTINUE_RE = re.compile(
    r"\b(?:расскажи|продолжай|дальше|а\s+что\s+потом|а\s+как|интересно|"
    r"давай\s+ещ[её]|что\s+было\s+дальше|подробнее|а\s+ты)\b", re.IGNORECASE
)
EMOJI_RE = re.compile(
    "[\U0001F1E6-\U0001F1FF]{2}|[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2764\u2705\u274C]"
)
WARM_EMOJI = set("❤️💕💖💗💓💞💘💝💟🥰😍😘🤗😊☺😚😙😻💋🌹💐🎁😌")
COLD_EMOJI = set("😒🙄😑😐😕🙁☹🥶💩🤡👎")

CATEGORIES = [
    "теплота", "забота", "поддержка", "благодарность", "нежность", "радость",
    "раздражение", "недовольство", "разочарование", "сарказм", "ирония", "юмор",
    "неоднозначность", "примирение", "интерес к собеседнику",
    "эмоциональная открытость",
]
EVENT_TYPES = [
    "первые личные разговоры", "первые ласковые обращения", "серьёзное обсуждение",
    "конфликт", "недопонимание", "примирение", "поддержка", "необычное изменение",
    "длинный содержательный разговор", "возвращение к старой теме",
    "значимая договорённость",
]
STYLE_KINDS = [
    "сарказм", "ирония", "дружеский подкол", "шутка", "двусмысленная фраза",
    "скрытое недовольство", "неоднозначный ответ",
]
LEVELS = ("FACT", "OBSERVATION", "INTERPRETATION", "HYPOTHESIS")


def parse_ts(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    s = str(value).strip()
    if not s:
        return None
    for fmt, ln in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%dT%H:%M:%S", 19),
                    ("%Y-%m-%d %H:%M", 16), ("%Y-%m-%d", 10),
                    ("%d.%m.%Y %H:%M:%S", 19), ("%d.%m.%Y %H:%M", 16)):
        try:
            return datetime.strptime(s[:ln], fmt)
        except Exception:
            continue
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)
    except Exception:
        return None


def _fmt_ts(ts: datetime | None, with_year: bool = False) -> str:
    if not ts:
        return "—"
    return ts.strftime("%d.%m.%Y %H:%M" if with_year else "%d.%m %H:%M")


def normalize_messages(messages: list[dict], owner_id: int | None = None) -> list[dict]:
    """Единый формат сообщения; сохраняет исходные поля, добавляет удобные.

    Корректно обрабатывает сообщения без текста, с эмодзи, пересланные
    (без sender_name), удалённые, дубликаты и без timestamp.
    """
    out: list[dict] = []
    seen: set = set()
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        try:
            uid = int(m.get("sender_id") or 0)
        except (TypeError, ValueError):
            uid = 0
        raw_name = str(m.get("sender_name") or "").strip()
        if owner_id and uid == owner_id:
            label = "Ты"
            name = raw_name or "Ты"
        else:
            if not raw_name or raw_name.isdigit():
                name = "Собеседник" if uid else "Аноним"
            else:
                name = raw_name
            label = name
        text = str(m.get("text") or "").strip()
        try:
            mid = int(m.get("message_id")) if m.get("message_id") is not None else None
        except (TypeError, ValueError):
            mid = None
        try:
            deleted = bool(int(m.get("deleted") or 0))
        except (TypeError, ValueError):
            deleted = bool(m.get("deleted"))
        ts = parse_ts(m.get("created_at"))
        # Дедупликация: одинаковый message_id и автор (если ID нет — по тексту+времени)
        key = (mid, uid, text) if mid is not None else (uid, text, str(m.get("created_at") or ""))
        if key in seen:
            continue
        seen.add(key)
        item = dict(m)
        item.update({
            "sender_id": uid,
            "sender_name": name,
            "label": label,
            "text": text,
            "message_id": mid,
            "created_at": ts.strftime("%Y-%m-%d %H:%M:%S") if ts else str(m.get("created_at") or ""),
            "ts": ts,
            "deleted": deleted,
            "has_emoji": bool(EMOJI_RE.search(text)),
        })
        out.append(item)
    out.sort(key=lambda x: (x["ts"] is None, x["ts"] or datetime.min))
    return out


class HistoryDataset:
    """Нормализованная переписка + детерминированные метрики."""

    def __init__(self, messages: list[dict], owner_id: int | None = None,
                 source: str = "db", meta: dict | None = None):
        self.owner_id = owner_id
        self.source = source
        self.meta = meta or {}
        self.raw_count = len(messages or [])
        self.msgs = normalize_messages(messages, owner_id)
        self.by_id: dict[int, dict] = {}
        for m in self.msgs:
            if m["message_id"] is not None and m["message_id"] not in self.by_id:
                self.by_id[m["message_id"]] = m
        self._idx_by_obj = {id(m): i for i, m in enumerate(self.msgs)}

    # --- базовые помощники ---------------------------------------------------
    def __len__(self):
        return len(self.msgs)

    def labels(self) -> dict[int, str]:
        out: dict[int, str] = {}
        counts: dict[int, int] = {}
        for m in self.msgs:
            uid = m["sender_id"]
            counts[uid] = counts.get(uid, 0) + 1
            if uid not in out or (out[uid] in ("Аноним", "Собеседник") and m["label"] not in ("Аноним", "Собеседник")):
                out[uid] = m["label"]
        return out

    def ts(self) -> list[datetime]:
        return [m["ts"] for m in self.msgs if m["ts"]]

    def date_range(self, msgs: list[dict] | None = None) -> tuple[datetime | None, datetime | None]:
        msgs = self.msgs if msgs is None else msgs
        ts = [m["ts"] for m in msgs if m["ts"]]
        return (min(ts), max(ts)) if ts else (None, None)

    def msg_ref(self, m: dict) -> str:
        mid = m.get("message_id")
        mid_s = str(mid) if mid is not None else "?"
        return f"id={mid_s} · {_fmt_ts(m.get('ts'))} · {m.get('label')}"

    def transcript(self, msgs: list[dict] | None = None, *, cap: int = 80,
                   max_chars: int = 8000, text_limit: int = 180) -> str:
        """Компактная стенограмма с обязательными ID и датами."""
        msgs = self.msgs if msgs is None else msgs
        if not msgs:
            return "(нет сообщений)"
        chosen = msgs
        if len(msgs) > cap:
            step = max(1, len(msgs) / cap)
            chosen = [msgs[int(i * step)] for i in range(cap)]
            chosen[-1] = msgs[-1]
            # уникализируем
            uniq, seen = [], set()
            for m in chosen:
                k = id(m)
                if k not in seen:
                    seen.add(k)
                    uniq.append(m)
            chosen = uniq
        lines: list[str] = []
        used = 0
        for m in chosen:
            mid = m.get("message_id")
            when = _fmt_ts(m.get("ts"))
            txt = " ".join((m.get("text") or "").split())
            if not txt:
                txt = "(без текста)"
            if len(txt) > text_limit:
                txt = txt[:text_limit] + "…"
            extra = []
            if m.get("deleted"):
                extra.append("удалено")
            if m.get("has_emoji"):
                extra.append("эмодзи")
            line = f"[id={mid if mid is not None else '—'} | {when} | {m.get('label')}]: {txt}"
            if extra:
                line += " (" + ", ".join(extra) + ")"
            if lines and used + len(line) > max_chars:
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines)

    def fingerprint(self, msgs: list[dict] | None = None, extra: str = "") -> str:
        msgs = self.msgs if msgs is None else msgs
        parts = [str(self.owner_id), str(len(msgs)), extra]
        ids = []
        for m in msgs:
            ids.append(f"{m.get('message_id')}:{m.get('sender_id')}:{m.get('created_at')}:{m.get('text')}:{int(bool(m.get('deleted')))}")
        h = hashlib.sha256()
        h.update("|".join(parts).encode("utf-8"))
        h.update("\n".join(ids).encode("utf-8"))
        return h.hexdigest()

    # --- статистика ----------------------------------------------------------
    def stats(self, msgs: list[dict] | None = None) -> dict:
        msgs = self.msgs if msgs is None else msgs
        total = len(msgs)
        first, last = self.date_range(msgs)
        days = ((last.date() - first.date()).days + 1) if (first and last) else 0
        participants: dict[int, dict] = {}
        words: Counter = Counter()
        bigrams: Counter = Counter()
        emojis: Counter = Counter()
        hours: Counter = Counter()
        day_counts: Counter = Counter()
        weekday = [0] * 7
        heat = [[0] * 6 for _ in range(7)]
        seq: list[dict] = []

        def _p(uid: int, m: dict) -> dict:
            if uid not in participants:
                participants[uid] = {
                    "uid": uid, "label": m["label"], "count": 0, "chars": 0,
                    "questions": 0, "deleted": 0, "initiations": 0,
                    "responses": [], "double": 0, "warm": 0, "support": 0,
                    "gratitude": 0, "addresses": 0, "humor": 0, "conflict": 0,
                    "cold": 0, "apology": 0, "emoji": 0, "active_days": set(),
                    "ask_about_other": 0, "continues": 0,
                }
            p = participants[uid]
            if p["label"] in ("Аноним", "Собеседник") and m["label"] not in ("Аноним", "Собеседник"):
                p["label"] = m["label"]
            return p

        for m in sorted(msgs, key=lambda x: (x["ts"] is None, x["ts"] or datetime.min)):
            uid = m["sender_id"]
            text = m.get("text") or ""
            ts = m.get("ts")
            p = _p(uid, m)
            p["count"] += 1
            p["chars"] += len(text)
            if "?" in text:
                p["questions"] += 1
            if m.get("deleted"):
                p["deleted"] += 1
            w = len(WARM_RE.findall(text))
            s = len(SUPPORT_RE.findall(text))
            g = len(GRATITUDE_RE.findall(text))
            a = len(ADDRESS_RE.findall(text))
            hu = len(HUMOR_RE.findall(text))
            c = len(CONFLICT_RE.findall(text))
            co = 1 if (COLD_RE.fullmatch(text.strip().lower().strip(".,!?")) or len(text) < 3) else 0
            ap = len(APOLOGY_RE.findall(text))
            p["warm"] += w
            p["support"] += s
            p["gratitude"] += g
            p["addresses"] += a
            p["humor"] += hu
            p["conflict"] += c
            p["cold"] += co
            p["apology"] += ap
            p["ask_about_other"] += 1 if ASK_ABOUT_OTHER_RE.search(text) else 0
            p["continues"] += 1 if CONTINUE_RE.search(text) else 0
            ems = EMOJI_RE.findall(text)
            p["emoji"] += len(ems)
            for e in ems:
                emojis[e] += 1
            if ts:
                hours[ts.hour] += 1
                day_counts[ts.date()] += 1
                weekday[ts.weekday()] += 1
                heat[ts.weekday()][min(5, ts.hour // 4)] += 1
                p["active_days"].add(ts.date())
            toks = re.findall(r"[а-яёa-z0-9']+", text.lower())
            content = [t for t in toks if len(t) >= 3 and t not in STOPWORDS and not t.isdigit()]
            for t in content:
                words[t] += 1
            for i in range(len(content) - 1):
                bigrams[content[i] + " " + content[i + 1]] += 1
            seq.append(m)

        total_init = 0
        sessions: list[dict] = []
        cur: list[dict] = []
        prev_ts = prev_uid = None
        gaps: list[float] = []
        response_gaps: list[float] = []
        unanswered_q = 0
        q_total = 0
        prev_was_q = False

        for m in seq:
            ts, uid, text = m.get("ts"), m["sender_id"], m.get("text") or ""
            gap = (ts - prev_ts).total_seconds() if (ts and prev_ts) else None
            if gap is not None:
                gaps.append(gap)
            is_q = "?" in text
            if prev_was_q and prev_uid == uid and (gap is None or gap > SESSION_GAP):
                unanswered_q += 1
            if prev_was_q and prev_uid != uid and gap is not None and gap <= SESSION_GAP:
                prev_was_q = False
            if is_q:
                q_total += 1
            if prev_uid is None or (gap is not None and gap > SESSION_GAP):
                if cur:
                    sessions.append({"messages": cur, "start": cur[0].get("ts"),
                                     "end": cur[-1].get("ts")})
                cur = [m]
                total_init += 1
                p = participants[uid]
                p["initiations"] += 1
                p.setdefault("ends", 0)
                prev_was_q = is_q
            else:
                cur.append(m)
                if prev_uid == uid:
                    participants[uid]["double"] += 1
                elif gap is not None and gap <= SESSION_GAP:
                    participants[uid]["responses"].append(gap)
                    response_gaps.append(gap)
                    if prev_was_q:
                        prev_was_q = False
            prev_ts, prev_uid = ts, uid
        if cur:
            sessions.append({"messages": cur, "start": cur[0].get("ts"),
                             "end": cur[-1].get("ts")})
        # Кто завершает диалоги (последнее слово в сессии)
        for sess in sessions:
            last_uid = sess["messages"][-1]["sender_id"]
            participants[last_uid].setdefault("ends", 0)
            participants[last_uid]["ends"] += 1
        if prev_was_q:
            unanswered_q += 1

        for p in participants.values():
            p["active_days"] = len(p["active_days"])
            p["share"] = round(100 * p["count"] / total) if total else 0
            p["avg_len"] = round(p["chars"] / p["count"], 1) if p["count"] else 0
            p["median_response"] = _median(p["responses"])
            p["mean_response"] = round(sum(p["responses"]) / len(p["responses"]), 1) if p["responses"] else 0
            p["response_count"] = len(p["responses"])
            # Для сериализации/промпта — без больших списков
            p["responses"] = p["responses"][-200:]

        answered = max(0, q_total - unanswered_q)
        all_sorted = sorted(gaps)
        return {
            "total": total,
            "first_ts": first.strftime("%Y-%m-%d %H:%M:%S") if first else None,
            "last_ts": last.strftime("%Y-%m-%d %H:%M:%S") if last else None,
            "days": days,
            "participants": participants,
            "initiations_total": total_init,
            "sessions": sessions,
            "questions_total": q_total,
            "questions_answered": answered,
            "questions_unanswered": unanswered_q,
            "pauses": {
                "count": len(all_sorted),
                "mean": round(sum(all_sorted) / len(all_sorted), 1) if all_sorted else 0,
                "median": _median(all_sorted),
                "max": round(all_sorted[-1], 1) if all_sorted else 0,
                "response_mean": round(sum(response_gaps) / len(response_gaps), 1) if response_gaps else 0,
                "response_median": _median(response_gaps),
                "response_max": round(max(response_gaps), 1) if response_gaps else 0,
            },
            "hours": dict(hours),
            "weekday": weekday,
            "heat": heat,
            "day_counts": {str(k): v for k, v in sorted(day_counts.items())},
            "words": dict(words.most_common(40)),
            "bigrams": dict(bigrams.most_common(20)),
            "emojis": dict(emojis.most_common(15)),
            "deleted": sum(1 for m in msgs if m.get("deleted")),
            "with_emoji": sum(1 for m in msgs if m.get("has_emoji")),
            "empty_text": sum(1 for m in msgs if not (m.get("text") or "").strip()),
            "long_messages": sum(1 for m in msgs if len(m.get("text") or "") >= 120),
            "short_messages": sum(1 for m in msgs if len(m.get("text") or "") < 15),
        }

    # --- взаимность ----------------------------------------------------------
    def reciprocity(self, msgs: list[dict] | None = None) -> dict:
        st = self.stats(msgs)
        rows = []
        for uid, p in st["participants"].items():
            rows.append({
                "uid": uid, "label": p["label"],
                "starts_conversations": p["initiations"],
                "questions": p["questions"],
                "asks_about_other": p["ask_about_other"],
                "continues_topic": p["continues"],
                "support": p["support"],
                "gratitude": p["gratitude"],
                "warm": p["warm"],
                "addresses": p["addresses"],
                "ends_conversations": p.get("ends", 0),
                "unanswered_questions": _unanswered_by(msgs if msgs is not None else self.msgs, uid),
                "returns_after_pause": _returns_after_pause(msgs if msgs is not None else self.msgs, uid),
            })
        return {"total_messages": st["total"],
                "initiations_total": st["initiations_total"],
                "participants": rows}

    # --- паузы ---------------------------------------------------------------
    def pauses(self, msgs: list[dict] | None = None) -> dict:
        msgs = sorted(self.msgs if msgs is None else msgs,
                      key=lambda x: (x["ts"] is None, x["ts"] or datetime.min))
        rows = []
        for i in range(1, len(msgs)):
            a, b = msgs[i - 1], msgs[i]
            if not (a.get("ts") and b.get("ts")):
                continue
            gap = (b["ts"] - a["ts"]).total_seconds()
            rows.append({"gap": gap, "from": a, "to": b,
                         "responder": b["sender_id"],
                         "returns_after_pause": gap > SESSION_GAP})
        rows.sort(key=lambda r: -r["gap"])
        longest = [{
            "gap_seconds": r["gap"],
            "from_id": r["from"].get("message_id"),
            "to_id": r["to"].get("message_id"),
            "from": r["from"].get("label"),
            "to": r["to"].get("label"),
            "from_ts": _fmt_ts(r["from"].get("ts")),
            "to_ts": _fmt_ts(r["to"].get("ts")),
            "text_from": (r["from"].get("text") or "")[:120],
            "text_to": (r["to"].get("text") or "")[:120],
        } for r in rows[:10]]
        st = self.stats(msgs)
        return {"summary": st["pauses"], "longest": longest,
                "participants": [{
                    "label": p["label"],
                    "median_response": p["median_response"],
                    "mean_response": p["mean_response"],
                    "response_count": p["response_count"],
                    "returns_after_pause": _returns_after_pause(msgs, uid),
                    "ends_conversations": p.get("ends", 0),
                    "unanswered_questions": _unanswered_by(msgs, uid),
                } for uid, p in st["participants"].items()]}

    # --- периоды -------------------------------------------------------------
    def periods(self, unit: str = "week") -> list[dict]:
        """Разбиение на периоды (day/week/month) по датам сообщений."""
        unit = {"день": "day", "неделя": "week", "месяц": "month"}.get(unit, unit)
        if unit not in ("day", "week", "month"):
            unit = "week"
        groups: dict[str, list[dict]] = {}
        for m in self.msgs:
            ts = m.get("ts")
            if not ts:
                continue
            if unit == "day":
                key = ts.strftime("%Y-%m-%d")
            elif unit == "month":
                key = ts.strftime("%Y-%m")
            else:
                y, w, _ = ts.isocalendar()
                key = f"{y}-W{int(w):02d}"
            groups.setdefault(key, []).append(m)
        out = []
        for key in sorted(groups):
            g = groups[key]
            s, e = self.date_range(g)
            st = self.stats(g)
            out.append({
                "key": key,
                "unit": unit,
                "start": s.strftime("%Y-%m-%d") if s else None,
                "end": e.strftime("%Y-%m-%d") if e else None,
                "messages": g,
                "stats": _compact_stats(st),
            })
        return out

    # --- локальные сигналы ---------------------------------------------------
    def local_signals(self, msgs: list[dict] | None = None, limit: int = 60) -> list[dict]:
        """Кандидаты-события по словарям (не заменяют ИИ, а дают ему опору)."""
        msgs = self.msgs if msgs is None else msgs
        out: list[dict] = []
        seen: set = set()
        first_affection_done = False
        for m in msgs:
            t = m.get("text") or ""
            tags: list[str] = []
            if WARM_RE.search(t) or any(e in WARM_EMOJI for e in EMOJI_RE.findall(t)):
                tags.append("теплота")
            if SUPPORT_RE.search(t):
                tags.append("поддержка")
            if GRATITUDE_RE.search(t):
                tags.append("благодарность")
            if APOLOGY_RE.search(t):
                tags.append("примирение")
            if CONFLICT_RE.search(t):
                tags.append("конфликт/недовольство")
            if HUMOR_RE.search(t):
                tags.append("юмор")
            if ADDRESS_RE.search(t):
                tags.append("ласковое обращение")
                if not first_affection_done:
                    tags.append("первое ласковое обращение")
                    first_affection_done = True
            if len(t) >= 200:
                tags.append("длинное сообщение")
            if not tags:
                continue
            key = (m.get("message_id"), tuple(tags))
            if key in seen:
                continue
            seen.add(key)
            out.append({"message_id": m.get("message_id"), "ts": m.get("ts"),
                        "date": _fmt_ts(m.get("ts")), "sender": m.get("label"),
                        "tags": tags, "quote": _quote(t, 100)})
            if len(out) >= limit:
                break
        return out

    def repeated_phrases(self, msgs: list[dict] | None = None, min_count: int = 2) -> list[dict]:
        msgs = self.msgs if msgs is None else msgs
        ngram_msgs: dict[str, list[dict]] = {}
        for m in msgs:
            toks = re.findall(r"[а-яёa-z0-9']+", (m.get("text") or "").lower())
            seen_here = set()
            for n in (2, 3, 4):
                for i in range(len(toks) - n + 1):
                    gram = " ".join(toks[i:i + n])
                    if all(w in STOPWORDS for w in gram.split()):
                        continue
                    if len(gram) < 8:
                        continue
                    if gram in seen_here:
                        continue
                    seen_here.add(gram)
                    ngram_msgs.setdefault(gram, []).append(m)
        out = []
        for gram, ms in ngram_msgs.items():
            if len(ms) >= min_count and len({m["sender_id"] for m in ms}) >= 1:
                out.append({
                    "phrase": gram, "count": len(ms),
                    "sender_ids": sorted({m["sender_id"] for m in ms}),
                    "labels": sorted({m["label"] for m in ms}),
                    "message_ids": [m.get("message_id") for m in ms if m.get("message_id") is not None][:10],
                    "dates": [_fmt_ts(m.get("ts")) for m in ms][:10],
                })
        # Убираем подфразы более длинных с тем же числом вхождений
        out.sort(key=lambda x: (-x["count"], -len(x["phrase"])))
        kept: list[dict] = []
        for item in out:
            if any(item["phrase"] in k["phrase"] and item["count"] == k["count"] for k in kept):
                continue
            kept.append(item)
            if len(kept) >= 15:
                break
        return kept

    def conflict_candidates(self, msgs: list[dict] | None = None, limit: int = 6) -> list[dict]:
        """Окна вокруг сообщений с признаками конфликта (для проверки ИИ)."""
        msgs = self.msgs if msgs is None else msgs
        idx = {id(m): i for i, m in enumerate(msgs)}
        windows = []
        used_until = -1
        for i, m in enumerate(msgs):
            if i <= used_until:
                continue
            t = m.get("text") or ""
            if not (CONFLICT_RE.search(t) or APOLOGY_RE.search(t)):
                continue
            lo, hi = max(0, i - 4), min(len(msgs), i + 6)
            chunk = msgs[lo:hi]
            windows.append({"start_index": lo, "end_index": hi,
                            "start_id": chunk[0].get("message_id"),
                            "end_id": chunk[-1].get("message_id"),
                            "trigger_id": m.get("message_id"),
                            "trigger_date": _fmt_ts(m.get("ts")),
                            "transcript": self.transcript(chunk, cap=20, max_chars=2500)})
            used_until = hi
            if len(windows) >= limit:
                break
        return windows

    def unique_facts_local(self, msgs: list[dict] | None = None) -> list[dict]:
        msgs = self.msgs if msgs is None else msgs
        facts: list[dict] = []
        if not msgs:
            return facts
        longest = max(msgs, key=lambda m: len(m.get("text") or ""))
        if len(longest.get("text") or "") >= 80:
            facts.append({"fact": f"Самое длинное сообщение — {len(longest['text'])} симв.",
                          "message_id": longest.get("message_id"),
                          "date": _fmt_ts(longest.get("ts")),
                          "sender": longest.get("label"),
                          "quote": _quote(longest["text"], 140)})
        # Самая длинная пауза между сообщениями
        dd = sorted([m for m in msgs if m.get("ts")], key=lambda m: m["ts"])
        if len(dd) > 1:
            best = max(((dd[i]["ts"] - dd[i - 1]["ts"]).total_seconds(), dd[i - 1], dd[i])
                       for i in range(1, len(dd)))
            gap, a, b = best
            if gap >= 3600:
                facts.append({"fact": f"Самая длинная пауза — {_fmt_dur(gap)} "
                                      f"({_fmt_ts(a['ts'])} → {_fmt_ts(b['ts'])})",
                              "message_id": b.get("message_id"),
                              "date": _fmt_ts(b.get("ts")), "sender": b.get("label"),
                              "quote": _quote(b.get("text") or "", 100)})
        reps = self.repeated_phrases(msgs, min_count=2)
        if reps:
            top = reps[0]
            facts.append({"fact": f"Часто повторяющаяся фраза: «{top['phrase']}» "
                                  f"({top['count']} раз)",
                          "message_id": top["message_ids"][0] if top["message_ids"] else None,
                          "date": top["dates"][0] if top["dates"] else "—",
                          "sender": ", ".join(top["labels"]),
                          "quote": top["phrase"]})
        st = self.stats(msgs)
        if st["day_counts"]:
            d, n = max(st["day_counts"].items(), key=lambda kv: kv[1])
            facts.append({"fact": f"Самый активный день — {d} ({n} сообщ.)",
                          "message_id": None, "date": d, "sender": "—", "quote": ""})
        if st["sessions"]:
            big = max(st["sessions"], key=lambda s: len(s["messages"]))
            if len(big["messages"]) >= 5:
                first_m = big["messages"][0]
                facts.append({"fact": f"Самый длинный непрерывный диалог — "
                                      f"{len(big['messages'])} сообщ. ({_fmt_ts(big.get('start'))})",
                              "message_id": first_m.get("message_id"),
                              "date": _fmt_ts(big.get("start")),
                              "sender": first_m.get("label"),
                              "quote": _quote(first_m.get("text") or "", 100)})
        addrs: Counter = Counter()
        for m in msgs:
            for a in ADDRESS_RE.findall(m.get("text") or ""):
                addrs[a.lower()] += 1
        rare = [a for a, c in addrs.items() if c == 1]
        if rare:
            facts.append({"fact": "Редкие обращения (по одному разу): " + ", ".join(rare[:5]),
                          "message_id": None, "date": "—", "sender": "—", "quote": ""})
        if st["emojis"]:
            e, n = next(iter(st["emojis"].items()))
            facts.append({"fact": f"Самый частый эмодзи {e} ({n} раз)",
                          "message_id": None, "date": "—", "sender": "—", "quote": ""})
        return facts

    # --- выборка для вопроса ".history ask" ----------------------------------
    def retrieve_for_question(self, question: str, limit: int = 50) -> dict:
        q = (question or "").lower()
        q_tokens = [t for t in re.findall(r"[а-яёa-z0-9']+", q)
                    if len(t) >= 3 and t not in STOPWORDS]
        stems = {t[:6] for t in q_tokens}
        # Ограничение периода: месяцы/недели/дни
        month_map = {
            "январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6,
            "июл": 7, "август": 8, "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12,
        }
        month_filter = None
        for stem, num in month_map.items():
            if stem in q:
                month_filter = num
                break
        msgs = self.msgs
        if month_filter:
            filtered = [m for m in msgs if m.get("ts") and m["ts"].month == month_filter]
            if filtered:
                msgs = filtered
        scored: list[tuple[float, dict]] = []
        for m in msgs:
            text = (m.get("text") or "").lower()
            if not text:
                continue
            toks = set(re.findall(r"[а-яёa-z0-9']+", text))
            score = 0.0
            for t in q_tokens:
                if t in text:
                    score += 2.0
                elif t[:6] in {x[:6] for x in toks}:
                    score += 1.0
            if score <= 0:
                continue
            # Бонус за сигнальные слова вопроса
            for kw, pat in (("конфликт", CONFLICT_RE), ("шутк", HUMOR_RE),
                            ("поддержк", SUPPORT_RE), ("благодар", GRATITUDE_RE),
                            ("инициатив", QUESTION_WORDS_RE), ("пауз", None)):
                if kw in q and pat is not None and pat.search(text):
                    score += 1.0
            scored.append((score, m))
        scored.sort(key=lambda x: (-x[0], -(x[1]["ts"].timestamp() if x[1].get("ts") else 0)))
        picked: list[dict] = []
        seen: set = set()
        index = {id(m): i for i, m in enumerate(msgs)}
        for _, m in scored[:limit]:
            i = index.get(id(m), 0)
            for j in range(max(0, i - 1), min(len(msgs), i + 2)):
                k = id(msgs[j])
                if k not in seen:
                    seen.add(k)
                    picked.append(msgs[j])
            if len(picked) >= limit + 10:
                break
        uses_fallback = False
        if not picked:
            uses_fallback = True
            if len(msgs) <= limit:
                picked = list(msgs)
            else:
                step = max(1, len(msgs) / limit)
                picked = [msgs[int(i * step)] for i in range(limit)]
        picked.sort(key=lambda x: (x["ts"] is None, x["ts"] or datetime.min))
        return {
            "question": question,
            "messages": picked,
            "relevant_count": len(scored),
            "month_filter": month_filter,
            "fallback": uses_fallback,
            "period_stats": _compact_stats(self.stats(msgs)),
        }


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

def _median(vals: list[float]) -> float:
    if not vals:
        return 0.0
    v = sorted(vals)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def _fmt_dur(secs: float) -> str:
    secs = int(secs)
    if secs < 60:
        return f"{secs} сек"
    if secs < 3600:
        return f"{secs // 60} мин"
    if secs < 86400:
        return f"{secs // 3600} ч {(secs % 3600) // 60} мин"
    return f"{secs // 86400} дн."


def _quote(text: str, n: int = 100) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[:n - 1] + "…"


def _compact_stats(st: dict) -> dict:
    """Метрики без тяжёлых списков — для промптов, кэша и отчётов."""
    return {
        "total": st["total"],
        "first_ts": st["first_ts"],
        "last_ts": st["last_ts"],
        "days": st["days"],
        "initiations_total": st["initiations_total"],
        "questions_total": st["questions_total"],
        "questions_answered": st["questions_answered"],
        "questions_unanswered": st["questions_unanswered"],
        "deleted": st["deleted"],
        "with_emoji": st["with_emoji"],
        "empty_text": st["empty_text"],
        "long_messages": st["long_messages"],
        "short_messages": st["short_messages"],
        "pauses": st["pauses"],
        "participants": [{
            "uid": p["uid"], "label": p["label"], "count": p["count"],
            "share": p["share"], "avg_len": p["avg_len"],
            "questions": p["questions"], "initiations": p["initiations"],
            "median_response": p["median_response"],
            "mean_response": p["mean_response"],
            "response_count": p["response_count"],
            "double": p["double"], "warm": p["warm"], "support": p["support"],
            "gratitude": p["gratitude"], "addresses": p["addresses"],
            "humor": p["humor"], "conflict": p["conflict"], "cold": p["cold"],
            "apology": p["apology"], "emoji": p["emoji"],
            "active_days": p["active_days"], "ask_about_other": p["ask_about_other"],
            "continues": p["continues"], "ends": p.get("ends", 0),
        } for p in st["participants"].values()],
        "hours": st["hours"],
        "weekday": st["weekday"],
        "day_counts": st["day_counts"],
        "words": dict(list(st["words"].items())[:20]),
        "bigrams": dict(list(st["bigrams"].items())[:10]),
        "emojis": st["emojis"],
    }


def _unanswered_by(msgs: list[dict], uid: int) -> int:
    """Сколько вопросов участника остались без ответа собеседника рядом."""
    ms = sorted(msgs, key=lambda x: (x["ts"] is None, x["ts"] or datetime.min))
    n = 0
    for i, m in enumerate(ms):
        if m["sender_id"] != uid:
            continue
        if "?" not in (m.get("text") or ""):
            continue
        answered = False
        for j in range(i + 1, min(len(ms), i + 4)):
            b = ms[j]
            if not b.get("ts") or not m.get("ts"):
                continue
            if (b["ts"] - m["ts"]).total_seconds() > SESSION_GAP:
                break
            if b["sender_id"] != uid:
                answered = True
                break
        if not answered:
            n += 1
    return n


def _returns_after_pause(msgs: list[dict], uid: int) -> int:
    ms = sorted(msgs, key=lambda x: (x["ts"] is None, x["ts"] or datetime.min))
    n = 0
    prev = None
    for m in ms:
        if prev is not None and m["sender_id"] == uid:
            if prev.get("ts") and m.get("ts") and (m["ts"] - prev["ts"]).total_seconds() > SESSION_GAP:
                n += 1
        prev = m
    return n
