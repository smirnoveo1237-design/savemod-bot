"""Запускает все наборы тестов и печатает сводку. Кодировка utf-8 гарантирована."""
import os
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE = os.path.dirname(os.path.abspath(__file__))

SUITES = [
    ("test_bot.py", "Тесты команд (офлайн)"),
    ("test_new_features.py", "Тесты новых функций"),
    ("test_business.py", "Тесты Business-режима и личного чата"),
    ("test_e2e_new.py", "E2E: новые команды"),
    ("test_api.py", "Живые внешние API"),
    ("test_gemini.py", "Живой Gemini AI"),
    ("test_e2e.py", "E2E: апдейт -> диспетчер -> Telegram"),
]

failed = []

for script, title in SUITES:
    print("=" * 62)
    print(f"  {title}")
    print("=" * 62)
    proc = subprocess.run(
        [sys.executable, script],
        cwd=BASE,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    out = proc.stdout or ""
    for line in out.splitlines():
        s = line.strip()
        if (
            s.startswith(("✅", "❌"))
            or "Пройдено:" in s
            or "Провалено:" in s
            or s in ("ВСЕ ТЕСТЫ ПРОШЛИ", "ВСЕ API РАБОТАЮТ", "GEMINI OK", "E2E ПРОЙДЕН")
        ):
            print("  " + s)
    if proc.returncode != 0:
        failed.append(title)
        print(f"  [returncode={proc.returncode}]")
        tail = (proc.stderr or "").splitlines()[-8:]
        for t in tail:
            print("  ! " + t)
    print()

print("=" * 62)
if failed:
    print("ПРОВАЛЕНО:", ", ".join(failed))
    sys.exit(1)
print("ВСЕ НАБОРЫ ТЕСТОВ ПРОШЛИ")
print("=" * 62)
