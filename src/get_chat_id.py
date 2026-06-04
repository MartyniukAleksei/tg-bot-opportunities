"""Хелпер: дізнатися свій MY_CHAT_ID через Bot API getUpdates.

Сценарій (один раз):
1. Створити бота через @BotFather, вписати BOT_TOKEN у .env.
2. Написати своєму боту в Telegram будь-що (напр. «привіт»).
3. `python src/get_chat_id.py` → бере chat_id з останніх апдейтів → вписати MY_CHAT_ID у .env.
"""

import os

import httpx
from dotenv import load_dotenv

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_PATH = os.path.join(PROJECT_ROOT, ".env")


def main():
    load_dotenv(ENV_PATH)
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("Немає BOT_TOKEN у .env. Створи бота через @BotFather.")

    resp = httpx.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=30)
    resp.raise_for_status()
    updates = resp.json().get("result", [])

    if not updates:
        print("Апдейтів немає. Спершу напиши своєму боту будь-що в Telegram, потім "
              "перезапусти цей скрипт.")
        return

    seen = {}
    for upd in updates:
        msg = upd.get("message") or upd.get("edited_message") or {}
        chat = msg.get("chat")
        if chat:
            seen[chat["id"]] = chat

    print("Знайдені чати (встав потрібний id у .env як MY_CHAT_ID):")
    for chat_id, chat in seen.items():
        name = chat.get("username") or chat.get("first_name") or chat.get("title") or ""
        print(f"  MY_CHAT_ID={chat_id}   ({chat.get('type')}, {name})")


if __name__ == "__main__":
    main()
