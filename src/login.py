"""Одноразовий інтерактивний логін у Telegram → друкує StringSession.

Запускати ОДИН раз. Сценарій:
1. Заповнити в .env TELEGRAM_API_ID і TELEGRAM_API_HASH (з https://my.telegram.org).
2. `python src/login.py` → ввести номер телефону й код з Telegram.
3. Скопіювати надрукований рядок у .env як TELEGRAM_SESSION=...
Після цього ingest.py підключається без повторного інтерактиву.
"""

import asyncio
import os

from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.sessions import StringSession

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_PATH = os.path.join(PROJECT_ROOT, ".env")


async def main():
    load_dotenv(ENV_PATH)
    api_id = os.getenv("TELEGRAM_API_ID")
    api_hash = os.getenv("TELEGRAM_API_HASH")
    if not api_id or not api_hash:
        raise SystemExit(
            "Немає TELEGRAM_API_ID / TELEGRAM_API_HASH у .env. "
            "Візьми їх на https://my.telegram.org і впиши у .env."
        )

    client = TelegramClient(StringSession(), int(api_id), api_hash)
    # start() інтерактивно запитає номер телефону й код (через input()).
    await client.start()
    session_string = client.session.save()
    await client.disconnect()

    print()
    print("Логін успішний.")
    print("-" * 60)
    print("Встав цей рядок у .env (одним рядком, без лапок):")
    print()
    print(f"TELEGRAM_SESSION={session_string}")
    print()
    print("Більше login.py запускати не треба.")


if __name__ == "__main__":
    asyncio.run(main())
