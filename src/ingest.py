"""Читання нових постів з Telegram-каналів через Telethon (MTProto, user-сесія).

Для кожного каналу з config читає лише нові повідомлення від збереженого last_msg_id
(зі state.json). На першому запуску каналу (стану ще нема) бере пости за останні
config["backfill_days"] днів. Канали обробляються послідовно з паузою; FloodWaitError
не валить процес.

fetch_new() лише ПОВЕРТАЄ (messages, new_state) — НЕ зберігає стан. Зберігає викликач
(у Фазі 1 — __main__-блок нижче; у Фазі 5 — main.py після успішного дайджесту), щоб
last_msg_id не просувався, поки пости реально не оброблені.
"""

import asyncio
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession
from telethon.tl.types import InputPeerChannel, MessageEntityTextUrl, MessageEntityUrl

import storage

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(PROJECT_ROOT, "config.json")
STATE_PATH = os.path.join(PROJECT_ROOT, "state.json")
ENV_PATH = os.path.join(PROJECT_ROOT, ".env")
# Кеш "@username" → [channel_id, access_hash]. StringSession не зберігає сутності між
# запусками, тож без кешу кожен прогін робить ResolveUsername на кожен канал, а Telegram
# суворо лімітує цей метод (сотні викликів на день → FloodWait на ~добу).
# Це кеш, а не прогрес: зберігається одразу, інваріант state.json не зачіпає.
PEERS_PATH = os.path.join(PROJECT_ROOT, "data", "peers.json")

PAUSE_SEC = 1.0  # пауза між каналами, щоб не дратувати rate-limit
# Довший FloodWait не чекаємо: канал пропускається (стан не зсувається, повториться
# наступного прогону), щоб один ліміт не підвісив весь прогін на години.
MAX_FLOOD_WAIT_SEC = 300

log = logging.getLogger("tg-opportunities.ingest")

_URL_RE = re.compile(r"https?://\S+")


def extract_links(message):
    """Зібрати всі посилання з повідомлення: з entity та з «голого» тексту.

    Джерела:
    - MessageEntityTextUrl — прихований лінк (текст-якір), URL у entity.url;
    - MessageEntityUrl — видимий URL, береться зрізом тексту за offset/length;
    - regex по тексту — на випадок URL без entity.
    Повертає список без дублікатів зі збереженням порядку появи.
    """
    text = message.message or ""
    links = []

    for entity in (message.entities or []):
        if isinstance(entity, MessageEntityTextUrl):
            links.append(entity.url)
        elif isinstance(entity, MessageEntityUrl):
            links.append(text[entity.offset:entity.offset + entity.length])

    links.extend(_URL_RE.findall(text))

    seen = set()
    deduped = []
    for link in links:
        link = link.strip()
        if link and link not in seen:
            seen.add(link)
            deduped.append(link)
    return deduped


async def fetch_new(config, state):
    """Вичитати нові пости з усіх каналів. Повертає (messages, new_state).

    messages — список dict {channel, msg_id, date(ISO), text, links}.
    new_state — копія state з оновленим last_msg_id для каналів, де були нові пости.
    """
    api_id = os.getenv("TELEGRAM_API_ID")
    api_hash = os.getenv("TELEGRAM_API_HASH")
    session = os.getenv("TELEGRAM_SESSION")
    if not (api_id and api_hash and session):
        raise SystemExit(
            "Немає TELEGRAM_API_ID / TELEGRAM_API_HASH / TELEGRAM_SESSION у .env. "
            "Спочатку запусти: python src/login.py"
        )

    channels = config.get("channels", [])
    backfill_days = config.get("backfill_days", 7)
    cutoff = datetime.now(timezone.utc) - timedelta(days=backfill_days)

    messages = []
    new_state = dict(state)

    client = TelegramClient(StringSession(session), int(api_id), api_hash)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise SystemExit(
                "Сесія недійсна або протермінована. Перезапусти: python src/login.py"
            )

        peers = storage.load_json(PEERS_PATH, default={})
        for channel in channels:
            last_id = state.get(channel, {}).get("last_msg_id", 0)
            peer = await _resolve_peer(client, channel, peers)
            if peer is None:
                await asyncio.sleep(PAUSE_SEC)
                continue
            collected, max_id = await _read_channel(client, channel, peer, last_id, cutoff)
            messages.extend(collected)
            if max_id > last_id:
                new_state[channel] = {"last_msg_id": max_id}
            log.info("%s: %d нових (last_msg_id %s -> %s)",
                     channel, len(collected), last_id, max_id or last_id)
            await asyncio.sleep(PAUSE_SEC)
    finally:
        await client.disconnect()

    return messages, new_state


async def _resolve_peer(client, channel, peers):
    """InputPeer каналу: з кешу peers.json, або через ResolveUsername (і в кеш).

    Повертає None, якщо канал не вдалося знайти — тоді його пропускаємо.
    """
    cached = peers.get(channel)
    if cached:
        return InputPeerChannel(cached[0], cached[1])
    try:
        peer = await client.get_input_entity(channel)
    except FloodWaitError as e:
        log.warning("%s: FloodWait %d с на пошук username — пропускаю канал", channel, e.seconds)
        return None
    except Exception:
        log.exception("%s: не вдалося знайти канал — пропускаю", channel)
        return None
    if isinstance(peer, InputPeerChannel):
        peers[channel] = [peer.channel_id, peer.access_hash]
        storage.save_json(PEERS_PATH, peers)
    return peer


async def _read_channel(client, channel, peer, last_id, cutoff):
    """Прочитати один канал. Інкрементально (min_id) або backfill за датою (перший раз).

    FloodWaitError → чекаємо й повторюємо канал (довший за MAX_FLOOD_WAIT_SEC — пропуск). Інші помилки логуємо й повертаємо
    порожньо, щоб стан каналу лишився старим (нічого не загубиться, повториться далі).
    """
    if last_id:
        kwargs = {"min_id": last_id}
    else:
        kwargs = {"offset_date": cutoff, "reverse": True}

    while True:
        collected = []
        max_id = last_id
        try:
            async for msg in client.iter_messages(peer, **kwargs):
                max_id = max(max_id, msg.id)
                collected.append({
                    "channel": channel,
                    "msg_id": msg.id,
                    "date": msg.date.isoformat() if msg.date else None,
                    "text": msg.message or "",
                    "links": extract_links(msg),
                })
            return collected, max_id
        except FloodWaitError as e:
            if e.seconds > MAX_FLOOD_WAIT_SEC:
                log.warning("%s: FloodWait %d с — задовго, пропускаю канал", channel, e.seconds)
                return [], last_id
            log.warning("%s: FloodWait %d с — чекаю й повторюю", channel, e.seconds)
            await asyncio.sleep(e.seconds)
        except Exception:
            log.exception("%s: помилка читання — пропускаю канал", channel)
            return [], last_id


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_dotenv(ENV_PATH)

    config = storage.load_json(CONFIG_PATH, default={})
    state = storage.load_json(STATE_PATH, default={})

    messages, new_state = asyncio.run(fetch_new(config, state))

    log.info("Усього нових постів: %d", len(messages))
    storage.save_json(STATE_PATH, new_state)
    log.info("state.json збережено")
