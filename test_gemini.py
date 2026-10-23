import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import savemod_bot as B


async def main():
    print("=" * 60)
    print("ТЕСТ Gemini (живой API)")
    print("=" * 60)
    print("Модели:", B.GEMINI_MODELS)

    answer, error = await B.gemini_ask("Сколько будет 2+2? Ответь одним числом.")
    print()
    if answer:
        print("ОТВЕТ OK:", answer.strip()[:150])
    else:
        print("ОШИБКА:", error[:250])
        sys.exit(1)

    # Проверка: все провайдеры недоступны -> внятная ошибка, без краша
    old_providers = B.OPENAI_COMPAT_PROVIDERS
    old_poll = B._pollinations
    old_gem = B._gemini

    async def _down_poll(query):
        return None, "pollinations down"

    async def _down_gem(query):
        return None, "gemini down"

    B.OPENAI_COMPAT_PROVIDERS = []
    B._pollinations = _down_poll
    B._gemini = _down_gem
    try:
        a2, e2 = await B.gemini_ask("тест")
    finally:
        B.OPENAI_COMPAT_PROVIDERS = old_providers
        B._pollinations = old_poll
        B._gemini = old_gem
    print()
    print("Fallback-ошибка (ожидаем текст, не краш):", (e2 or "")[:120])
    if a2 or not e2:
        print("ПРОВАЛ: ожидалась ошибка без ответа")
        sys.exit(1)

    print()
    print("GEMINI OK")


if __name__ == "__main__":
    asyncio.run(main())
