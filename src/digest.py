"""Збір дайджесту, анти-повтор і доставка в Telegram-бот через Bot API.

Перед збиранням відсіюємо можливості, чий fingerprint уже в sent.json (анти-повтор
між тижнями). Решту групуємо за типом, форматуємо в HTML, шлемо через sendMessage
(довгий дайджест розбиваємо на кілька повідомлень ≤4096). sent.json дописуємо ЛИШЕ
після успішної відправки — щоб збій не «з'їв» можливість мовчки.
"""

import asyncio
import html
import logging
import os
from datetime import date

import httpx

import storage

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SENT_PATH = os.path.join(PROJECT_ROOT, "sent.json")
ENV_PATH = os.path.join(PROJECT_ROOT, ".env")

TELEGRAM_LIMIT = 4096
CHUNK_LIMIT = 3900   # запас під заголовки/розмітку
MAX_ELIG_LEN = 400   # обрізати задовгий eligibility

log = logging.getLogger("tg-opportunities.digest")


def opp_keys(opp):
    """Набір стабільних ключів можливості для анти-повтору.

    Можливість вважаємо вже надісланою, якщо збігся БУДЬ-ЯКИЙ ключ:
    - посилання (стабільне між прогонами й між тижнями — ловить репости);
    - кожне джерело "канал:msg_id" (ловить той самий пост при повторному читанні,
      коли LLM інакше сформулював назву чи змінив лінк);
    - назва — слабкий запасний ключ, лише коли немає ні лінка, ні джерел.
    """
    keys = []
    link = (opp.get("link") or "").strip().lower()
    if link:
        keys.append("l:" + link)
    for src in opp.get("sources") or []:
        keys.append("s:" + str(src))
    if not keys:
        keys.append("t:" + storage.make_fingerprint(opp.get("title", ""), ""))
    return keys


def filter_unseen(opportunities, sent):
    """Лишити лише можливості, чий жоден ключ ще не зустрічався в sent.

    Кожній лишеній додаємо _keys (запишемо їх у sent.json після відправки).
    """
    seen = set()
    for row in sent:
        seen.update(row.get("keys", []))
    fresh = []
    for opp in opportunities:
        keys = opp_keys(opp)
        if seen.isdisjoint(keys):
            fresh.append({**opp, "_keys": keys})
            seen.update(keys)  # щоб дублікати в межах одного батчу не пройшли двічі
    return fresh


def _post_link(opp):
    """Зібрати t.me-лінк на оригінальний пост із першого джерела "канал:msg_id".

    Публічний канал "@name:123" → https://t.me/name/123
    Приватний "-1001234567890:123" → https://t.me/c/1234567890/123 (відкриється
    в застосунку для учасника каналу).
    """
    for src in opp.get("sources") or []:
        chan, _, mid = str(src).rpartition(":")
        if not mid.isdigit():
            continue
        if chan.startswith("@"):
            return f"https://t.me/{chan[1:]}/{mid}"
        if chan.startswith("-100"):
            return f"https://t.me/c/{chan[4:]}/{mid}"
    return None


def _format_block(opp, n):
    """HTML-блок одного пункту з номером: назва, опис, де/коли, дедлайн, хто, лінки."""
    lines = [f"{n}. <b>{html.escape(opp.get('title', '') or 'Без назви')}</b>"]
    summary = str(opp.get("summary") or "").strip()
    if summary:
        lines.append(html.escape(summary[:1].upper() + summary[1:]))
    for icon, key in (("📍", "location"), ("🗓", "dates")):
        if opp.get(key):
            lines.append(f"{icon} {html.escape(str(opp[key]))}")
    deadline = opp.get("deadline")
    lines.append(f"⏳ Дедлайн: {html.escape(str(deadline)) if deadline else 'не вказано'}")
    elig = opp.get("eligibility")
    if elig:
        elig = str(elig)[:MAX_ELIG_LEN]
        lines.append(f"👥 {html.escape(elig)}")
    links = []
    link = (opp.get("link") or "").strip()
    if link.startswith(("http://", "https://")):
        links.append(f'<a href="{html.escape(link, quote=True)}">Подати / деталі</a>')
    post = _post_link(opp)
    if post and post != link:
        links.append(f'<a href="{html.escape(post, quote=True)}">Пост у Telegram</a>')
    if links:
        lines.append("🔗 " + " · ".join(links))
    return "\n".join(lines)


def format_digest(opportunities, header=None):
    """Згрупувати за типом і зібрати у чанки ≤ CHUNK_LIMIT. Повертає list[str]."""
    # Групи в порядку максимального score спадно; усередині — як прийшли (за score).
    # Термінові (дедлайн скоро, позначені в llm.extract) — окремою групою на початку.
    URGENT = "🔥 Дедлайн скоро"
    groups = {}
    for opp in opportunities:
        typ = URGENT if opp.get("_urgent") else (opp.get("type", "Інше") or "Інше")
        groups.setdefault(typ, []).append(opp)
    ordered_types = sorted(
        (t for t in groups if t != URGENT),
        key=lambda t: max(o.get("relevance_score", 0) for o in groups[t]),
        reverse=True,
    )
    if URGENT in groups:
        ordered_types.insert(0, URGENT)

    chunks = []
    buf = [f"<b>{html.escape(header)}</b>"] if header else []
    size = len(buf[0]) + 2 if buf else 0
    idx = 0  # наскрізна нумерація пунктів через увесь дайджест

    def flush():
        nonlocal buf, size
        if buf:
            chunks.append("\n\n".join(buf))
            buf, size = [], 0

    for typ in ordered_types:
        pieces = [f"<b>━━ {html.escape(typ.upper())} ━━</b>"]
        for o in groups[typ]:
            idx += 1
            pieces.append(_format_block(o, idx))
        for piece in pieces:
            add = len(piece) + 2  # під роздільник \n\n
            if size + add > CHUNK_LIMIT:
                flush()
            buf.append(piece)
            size += add
    flush()
    return chunks


async def send_message(client, token, chat_id, text):
    """Надіслати один шматок дайджесту через Bot API sendMessage."""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = await client.post(url, json={
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    })
    resp.raise_for_status()


async def deliver(config, opportunities, header=None):
    """Відсіяти надіслане, надіслати нове, оновити sent.json. Повертає к-сть надісланих."""
    sent = storage.load_json(SENT_PATH, [])
    fresh = filter_unseen(opportunities, sent)
    if not fresh:
        log.info("deliver: нічого нового (усе вже в sent.json)")
        return 0

    token = os.getenv("BOT_TOKEN")
    chat_id = os.getenv("MY_CHAT_ID")
    if not (token and chat_id):
        raise SystemExit("Немає BOT_TOKEN / MY_CHAT_ID у .env. Див. get_chat_id.py.")

    chunks = format_digest(fresh, header=header)
    log.info("deliver: %d нових можливостей, %d повідомлень", len(fresh), len(chunks))

    async with httpx.AsyncClient(timeout=30) as client:
        for chunk in chunks:
            await send_message(client, token, chat_id, chunk)

    # Лише після успішної відправки усіх чанків — фіксуємо в sent.json.
    today = date.today().isoformat()
    sent.extend({"keys": o["_keys"], "title": o.get("title", ""), "sent_at": today}
                for o in fresh)
    storage.save_json(SENT_PATH, sent)
    log.info("deliver: sent.json оновлено (+%d)", len(fresh))
    return len(fresh)


if __name__ == "__main__":
    from dotenv import load_dotenv

    import ingest
    import llm
    import storage as _storage

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_dotenv(ENV_PATH)

    config = _storage.load_json(ingest.CONFIG_PATH, default={})
    opps = asyncio.run(llm._run_pipeline())
    n = asyncio.run(deliver(config, opps))
    log.info("Готово: надіслано %d можливостей", n)
