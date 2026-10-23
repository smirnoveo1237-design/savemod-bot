"""Одноразовая чистка мусора тестов из БД."""
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

c = sqlite3.connect("savemod.db")
c.row_factory = sqlite3.Row

c.execute("DELETE FROM chat_settings WHERE chat_id IN (-100555, 111, 700, 888)")
c.execute("DELETE FROM user_settings WHERE user_id IN (111, 500, 654, 777, 8800271305)")
c.execute("DELETE FROM afk_users WHERE user_id = 8502601092")
c.execute("DELETE FROM muted_users")
c.execute("DELETE FROM business_connections WHERE user_id IN (500, 8800271305)")
c.execute("DELETE FROM fun_stats")
c.execute("DELETE FROM stats WHERE user_id IN (111, 500, 654, 777, 99999)")
c.execute("DELETE FROM games")
c.execute("DELETE FROM wordle_state")
c.execute("DELETE FROM hangman_state")
c.execute("DELETE FROM memory_state")
c.execute("DELETE FROM battle_state")
c.execute("DELETE FROM notes")
c.execute("DELETE FROM reminders")
c.execute("DELETE FROM deleted_messages")
c.execute("DELETE FROM autoresponder WHERE chat_id = 8502601092")
c.commit()

for t in [
    "business_connections",
    "chat_settings",
    "autoresponder",
    "user_settings",
    "afk_users",
    "muted_users",
    "fun_stats",
    "games",
]:
    n = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    print(f"  {t}: {n}")

print("\nОставшиеся autoresponder:")
for r in c.execute("SELECT * FROM autoresponder"):
    print("  ", dict(r))
print("Оставшиеся connections:")
for r in c.execute("SELECT * FROM business_connections"):
    print("  ", dict(r))

c.close()
print("\nЧистка завершена")
