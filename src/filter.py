"""Keyword-префільтр: грубе сито, що прибирає явний шум до LLM (Фаза 3).

Свідомо «щедрий» на recall — краще пропустити сумнівне далі, ніж вирізати справжню
можливість. Тонке відсіювання релевантності робить LLM. Логіка проста:
відкинути коротке без посилань; лишити, якщо є keyword АБО (посилання + маркер дедлайну).
"""

import logging
import re

log = logging.getLogger("tg-opportunities.filter")

# Коротші пости БЕЗ посилань вважаємо шумом (реакції, «дякую», короткі коментарі).
MIN_TEXT_LEN = 80

# Специфічні маркери дедлайну/подачі (UA/EN). Навмисно без узагальнень типу «до »,
# які дають забагато хибних збігів.
DEADLINE_MARKERS = [
    "дедлайн", "deadline", "until", "apply", "application",
    "реєстрац", "registration", "крайній термін", "термін подач",
]


def _compile_keywords(keywords):
    """Скомпілювати keywords у патерни з межею слова на початку.

    `\\b` перед keyword означає: збіг лише коли слово ПОЧИНАЄТЬСЯ з keyword. Це
    дозволяє основи (`програм` ловить «програмування», «program», «програміст»),
    але уникає хибних збігів усередині слів для коротких токенів (`ai` не ловить
    «training», `ml` не ловить «html», `курс` не ловить «екскурсія»).
    """
    return [re.compile(r"\b" + re.escape(k.lower())) for k in keywords]


def prefilter(messages, keywords):
    """Відсіяти шум. Повертає (kept, stats).

    kept — підмножина messages у тому ж порядку.
    stats — {total, kept, dropped_short, dropped_noise} для калібрування keywords.
    """
    patterns = _compile_keywords(keywords)
    kept = []
    dropped_short = 0
    dropped_noise = 0

    for m in messages:
        text = (m.get("text") or "").lower()
        links = m.get("links") or []

        # 1. Надто коротке й без посилань → шум.
        if len(text) < MIN_TEXT_LEN and not links:
            dropped_short += 1
            continue

        # 2. Лишити, якщо є keyword АБО (посилання + маркер дедлайну).
        has_kw = any(p.search(text) for p in patterns)
        has_marker = any(mk in text for mk in DEADLINE_MARKERS)
        if has_kw or (links and has_marker):
            kept.append(m)
        else:
            dropped_noise += 1

    stats = {
        "total": len(messages),
        "kept": len(kept),
        "dropped_short": dropped_short,
        "dropped_noise": dropped_noise,
    }
    log.info("prefilter: %d -> %d (короткий шум: %d, без ознак: %d)",
             stats["total"], stats["kept"], dropped_short, dropped_noise)
    return kept, stats


def _first_line(text, limit=100):
    """Перший непорожній рядок тексту, обрізаний до limit — для прев'ю в логах."""
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line[:limit]
    return "(без тексту)"


if __name__ == "__main__":
    # Калібрувальник keywords: тягне свіжий семпл за backfill_days, ІГНОРУЮЧИ state
    # (порожній стан), НЕ зберігає state.json, і показує що лишилось / що відсіялось.
    import asyncio
    import os

    from dotenv import load_dotenv

    import ingest
    import storage

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_dotenv(ingest.ENV_PATH)
    config = storage.load_json(ingest.CONFIG_PATH, default={})

    messages, _ = asyncio.run(ingest.fetch_new(config, {}))
    kept, stats = prefilter(messages, config["interests"]["keywords"])

    kept_ids = {(m["channel"], m["msg_id"]) for m in kept}
    dropped = [m for m in messages if (m["channel"], m["msg_id"]) not in kept_ids]

    print()
    print("STATS:", stats)
    print("-" * 60)
    print(f"ЗАЛИШЕНО (приклади, до 10 з {len(kept)}):")
    for m in kept[:10]:
        print(f"  [{m['channel']}] {_first_line(m['text'])}")
    print("-" * 60)
    print(f"ВІДКИНУТО (приклади, до 10 з {len(dropped)}):")
    for m in dropped[:10]:
        print(f"  [{m['channel']}] {_first_line(m['text'])}")
