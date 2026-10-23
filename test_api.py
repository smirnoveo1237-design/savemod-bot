import asyncio
import os
import sys

import aiohttp

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

RESULTS = []


async def check(name, coro_factory, extract, attempts=3):
    last = ""
    for i in range(attempts):
        try:
            text = await coro_factory()
            val = extract(text)
            if val:
                RESULTS.append((name, True, str(val)[:90]))
                return
            last = "пустой ответ"
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
        if i < attempts - 1:
            await asyncio.sleep(2)
    RESULTS.append((name, False, last))


async def weather():
    import savemod_bot as B
    d = await B.fetch_weather("Moscow")
    if not d:
        return ""
    return f"{d['temp']}C {d['desc']} ({d['source']})"


async def wiki():
    async with aiohttp.ClientSession() as s:
        async with s.get(
            "https://ru.wikipedia.org/w/api.php",
            params={
                "action": "query", "format": "json", "prop": "extracts|info",
                "exintro": "1", "explaintext": "1", "redirects": "1",
                "inprop": "url", "titles": "Python",
            },
            headers={"User-Agent": "SaveModBot/1.0 (https://t.me/SavemodKopiy_bot)"},
            timeout=aiohttp.ClientTimeout(total=45),
        ) as r:
            if r.status != 200:
                return ""
            d = await r.json()
            page = next(iter(d.get("query", {}).get("pages", {}).values()))
            return page.get("extract", "")[:80]


async def translate():
    async with aiohttp.ClientSession() as s:
        async with s.get("https://api.mymemory.translated.net/get",
                         params={"q": "Hello world", "langpair": "en|ru"},
                         timeout=aiohttp.ClientTimeout(total=45)) as r:
            if r.status != 200:
                return ""
            d = await r.json()
            return d.get("responseData", {}).get("translatedText", "")


async def ipinfo():
    async with aiohttp.ClientSession() as s:
        async with s.get("http://ip-api.com/json/8.8.8.8", timeout=aiohttp.ClientTimeout(total=45)) as r:
            if r.status != 200:
                return ""
            d = await r.json()
            return f"{d.get('country')} / {d.get('isp')}"


async def github():
    async with aiohttp.ClientSession() as s:
        async with s.get("https://api.github.com/users/torvalds", timeout=aiohttp.ClientTimeout(total=45)) as r:
            if r.status != 200:
                return ""
            d = await r.json()
            return d.get("name", "")


async def main():
    print("=" * 60)
    print("ТЕСТ внешних API")
    print("=" * 60)

    await check("Погода (wttr.in/met.no)", weather, lambda v: v)
    await check("Википедия (REST)", wiki, lambda v: v)
    await check("Перевод (MyMemory)", translate, lambda v: v)
    await check("IP-гео (ip-api)", ipinfo, lambda v: v)
    await check("GitHub (dox)", github, lambda v: v)

    print()
    failed = 0
    for name, ok, detail in RESULTS:
        print(f"{'✅' if ok else '❌'} {name}: {detail}")
        if not ok:
            failed += 1

    print()
    if failed:
        print(f"Провалено API: {failed}")
        sys.exit(1)
    print("ВСЕ API РАБОТАЮТ")


if __name__ == "__main__":
    asyncio.run(main())
