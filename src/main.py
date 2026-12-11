"""Оркестратор одного прогону пайплайну: ingest → filter → llm → digest.

Два режими — окремі дайджести, що не конкурують за місця (кожен зі своїм top_n):
- telegram — пости з каналів (launchd: середа й субота);
- github   — стажування SimplifyJobs і AI-школи (launchd: четвер).
`python src/main.py telegram|github`; без аргументу — обидва по черзі.

Один запуск = повний цикл без втручання. Інваріант відмовостійкості: стан
(state.json) просувається ТІЛЬКИ після успішного дайджесту, тож збій можна безпечно
перезапустити (повтор не загубить постів і не надішле дубль — див. коментар у run()).
"""

import asyncio
import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv

import digest
import filter as flt
import github_sources
import ingest
import llm
import storage

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(PROJECT_ROOT, "config.json")
ENV_PATH = os.path.join(PROJECT_ROOT, ".env")
STATE_PATH = os.path.join(PROJECT_ROOT, "state.json")
LOG_PATH = os.path.join(PROJECT_ROOT, "data", "run.log")

log = logging.getLogger("tg-opportunities")

MODES = ("telegram", "github")
HEADERS = {
    "telegram": "📬 Дайджест із Telegram-каналів",
    "github": "🐙 GitHub: стажування та школи",
}


def setup_logging():
    """Логування в консоль і у файл data/run.log (UTF-8, з ротацією)."""
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # Уникнути дублювання хендлерів при повторному виклику.
    if root.handlers:
        return

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)

    file_handler = RotatingFileHandler(
        LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)


def mode_config(config, mode):
    """config, де digest = загальні налаштування + перевизначення digest.<mode>."""
    base = config.get("digest", {})
    merged = {k: v for k, v in base.items() if k not in MODES}
    merged.update(base.get(mode) or {})
    return {**config, "digest": merged}


async def run(mode):
    """Повний цикл одного режиму (telegram | github). Повертає лічильники кроків."""
    load_dotenv(ENV_PATH)
    config = mode_config(storage.load_json(CONFIG_PATH, default={}), mode)
    state = storage.load_json(STATE_PATH, default={})

    if mode == "telegram":
        messages, new_state = await ingest.fetch_new(config, state)
        ready = []
    else:
        # Школи приходять готовими пунктами (без Gemini), стажування — постами для LLM.
        messages, ready, new_state = await github_sources.fetch_new(config, state)
    kept, _ = flt.prefilter(messages, config["interests"]["keywords"])
    opps = llm.select(config, await llm.extract(config, kept) + ready)
    sent_n = await digest.deliver(config, opps, header=HEADERS[mode])

    # ІНВАРІАНТ: стан просувається лише тут, після успіху всіх кроків (вкл. digest).
    # Якщо впало раніше — state не зрушив, наступний запуск перечитає ті самі пости.
    # Якщо впало між deliver (sent.json уже записано) і цим рядком — наступний запуск
    # перечитає ті самі пости, але filter_unseen відсіє їх за sent.json → 0 дублів.
    storage.save_json(STATE_PATH, new_state)

    return {"fetched": len(messages), "filtered": len(kept),
            "opportunities": len(opps), "sent": sent_n}


def main():
    setup_logging()
    args = sys.argv[1:]
    if any(a not in MODES for a in args):
        raise SystemExit(f"Невідомий режим: {args}. Можливі: {', '.join(MODES)}")
    failed = False
    for mode in args or MODES:
        log.info("=== прогін [%s] стартував ===", mode)
        try:
            stats = asyncio.run(run(mode))
            log.info("підсумок [%s]: постів=%d, після фільтра=%d, можливостей=%d, "
                     "надіслано=%d", mode, stats["fetched"], stats["filtered"],
                     stats["opportunities"], stats["sent"])
        except Exception:
            # Режими незалежні: збій одного не скасовує інший.
            log.exception("прогін [%s] впав — стан НЕ оновлено, безпечний повтор", mode)
            failed = True
        finally:
            log.info("=== прогін [%s] завершився ===", mode)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
