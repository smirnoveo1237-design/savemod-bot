"""Провайдер ИИ: вызов, таймауты, retry, лимит параллельности, JSON-схемы.

Провайдер абстрагирован: снаружи передаётся любая async-функция
`ask(prompt, **kwargs) -> (answer | None, error)`. Поэтому модель/провайдера
можно заменить, не меняя модули анализа; ключи здесь не хранятся.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re

log = logging.getLogger("savemod.history_ai")


class ProviderUnavailable(RuntimeError):
    pass


def extract_json(text: str):
    """Достаёт первый JSON-объект/массив из ответа модели (в т.ч. из ```json)."""
    if not text:
        return None
    t = text.strip()
    # Снять markdown-обёртку
    t = re.sub(r"^```(?:json)?\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s*```$", "", t)
    dec = json.JSONDecoder()
    starts = [i for i in (t.find("{"), t.find("[")) if i >= 0]
    if not starts:
        return None
    for start in sorted(starts):
        try:
            obj, _ = dec.raw_decode(t[start:])
            return obj
        except Exception:
            continue
    return None


def _truncate(text: str, n: int = 1200) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[:n] + "…"


class AIClient:
    """Обёртка над провайдером: лимит параллельных запросов, таймаут, retry."""

    def __init__(self, ask_func, *, concurrency: int | None = None,
                 timeout: float | None = None, attempts: int | None = None,
                 available_check=None, provider_label: str = "AI-цепочка .aimodels"):
        self.ask_func = ask_func
        self.concurrency = int(concurrency or os.getenv("HISTORY_AI_CONCURRENCY", "3"))
        self.timeout = float(timeout or os.getenv("HISTORY_AI_TIMEOUT", "75"))
        self.attempts = int(attempts or os.getenv("HISTORY_AI_ATTEMPTS", "2"))
        self.available_check = available_check
        self.provider_label = provider_label
        self._sem = asyncio.Semaphore(max(1, self.concurrency))
        self.calls = 0
        self.cache_hits = 0
        self.last_error = ""
        self.deadline: float | None = None

    def start_budget(self, seconds: float | None = None) -> None:
        """Общий лимит времени на один запуск анализа (сек)."""
        import time as _time
        sec = float(seconds if seconds is not None else os.getenv("HISTORY_AI_BUDGET", "180"))
        self.deadline = _time.monotonic() + max(5.0, sec)

    def available(self) -> bool:
        if self.available_check is None:
            return True
        try:
            return bool(self.available_check())
        except Exception:
            return False

    async def text(self, prompt: str, *, max_tokens: int | None = None,
                   system: str | None = None,
                   temperature: float | None = None) -> tuple[str | None, str]:
        """Один осмысленный ответ с retry и таймаутом. Не выдумывает ответ."""
        if not self.available():
            return None, "не настроен ни один AI-провайдер"
        import time as _time
        err = ""
        for attempt in range(max(1, self.attempts)):
            call_timeout = self.timeout
            if self.deadline is not None:
                remaining = self.deadline - _time.monotonic()
                if remaining < 1.0:
                    return None, "исчерпан лимит времени AI-анализа"
                call_timeout = min(call_timeout, remaining)
            kwargs: dict = {}
            if max_tokens:
                kwargs["max_tokens"] = max_tokens
            if system:
                kwargs["system"] = system
            if temperature is not None:
                kwargs["temperature"] = temperature
            try:
                async with self._sem:
                    self.calls += 1
                    res = await asyncio.wait_for(
                        self.ask_func(prompt, **kwargs), timeout=call_timeout
                    )
                    if isinstance(res, tuple):
                        ans = res[0] if len(res) > 0 else None
                        e = res[1] if len(res) > 1 else ""
                    else:
                        ans, e = res, ""
            except asyncio.TimeoutError:
                ans, e = None, f"таймаут {int(self.timeout)} с"
            except ProviderUnavailable:
                raise
            except Exception as exc:  # noqa: BLE001
                ans, e = None, f"{type(exc).__name__}: {str(exc)[:160]}"
            if ans and str(ans).strip():
                return str(ans).strip(), ""
            err = e or "пустой ответ"
            self.last_error = err
            if attempt + 1 < self.attempts:
                await asyncio.sleep(min(4.0, 1.2 * (attempt + 1)))
        return None, err or "нет ответа ИИ"

    async def json(self, prompt: str, validator, *, system: str | None = None,
                   max_tokens: int = 1800,
                   extra_retries: int = 1) -> tuple[object | None, str]:
        """Структурированный JSON-ответ с проверкой схемы `validator(obj) -> (ok, err)`.

        При невалидном JSON/схеме делает повтор с описанием ошибки.
        Возвращает (obj, "") или (None, error). Никогда не подставляет выдумку.
        """
        base = prompt
        last_err = ""
        tries = max(1, extra_retries + 1)
        for i in range(tries):
            ans, err = await self.text(base, system=system, max_tokens=max_tokens)
            if not ans:
                return None, err or "нет ответа ИИ"
            obj = extract_json(ans)
            if obj is None:
                last_err = "ответ не является JSON"
            else:
                try:
                    ok, verr = validator(obj)
                except Exception as exc:  # noqa: BLE001
                    ok, verr = False, f"ошибка проверки схемы: {exc}"
                if ok:
                    return obj, ""
                last_err = verr or "схема не совпала"
            if i + 1 < tries:
                base = (
                    prompt
                    + "\n\nПРЕДЫДУЩИЙ ОТВЕТ БЫЛ НЕВАЛИДЕН: " + _truncate(str(ans), 500)
                    + "\nПРИЧИНА: " + str(last_err)
                    + "\nВерни ТОЛЬКО корректный JSON без пояснений и без markdown."
                )
        self.last_error = last_err
        return None, last_err
