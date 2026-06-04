"""Оркестратор одного прогону пайплайну: ingest → filter → llm → digest.

Один запуск = повний цикл без втручання. Інваріант відмовостійкості: стан
(state.json) просувається ТІЛЬКИ після успішного дайджесту, тож збій можна безпечно
перезапустити (повтор не загубить постів і не надішле дубль — див. коментар у run()).
"""

import asyncio
import logging
import os
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv

import digest
import filter as flt
import ingest
import llm
import storage

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(PROJECT_ROOT, "config.json")
ENV_PATH = os.path.join(PROJECT_ROOT, ".env")
STATE_PATH = os.path.join(PROJECT_ROOT, "state.json")
LOG_PATH = os.path.join(PROJECT_ROOT, "data", "run.log")

log = logging.getLogger("tg-opportunities")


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


async def run():
    """Повний цикл. Повертає лічильники кроків."""
    load_dotenv(ENV_PATH)
    config = storage.load_json(CONFIG_PATH, default={})
    state = storage.load_json(STATE_PATH, default={})

    messages, new_state = await ingest.fetch_new(config, state)
    kept, _ = flt.prefilter(messages, config["interests"]["keywords"])
    opps = await llm.extract(config, kept)
    sent_n = await digest.deliver(config, opps)

    # ІНВАРІАНТ: стан просувається лише тут, після успіху всіх кроків (вкл. digest).
    # Якщо впало раніше — state не зрушив, наступний запуск перечитає ті самі пости.
    # Якщо впало між deliver (sent.json уже записано) і цим рядком — наступний запуск
    # перечитає ті самі пости, але filter_unseen відсіє їх за sent.json → 0 дублів.
    storage.save_json(STATE_PATH, new_state)

    return {"fetched": len(messages), "filtered": len(kept),
            "opportunities": len(opps), "sent": sent_n}


def main():
    setup_logging()
    log.info("=== прогін стартував ===")
    try:
        stats = asyncio.run(run())
        log.info("підсумок: постів=%d, після фільтра=%d, можливостей=%d, надіслано=%d",
                 stats["fetched"], stats["filtered"], stats["opportunities"], stats["sent"])
    except Exception:
        log.exception("прогін впав — стан НЕ оновлено, безпечний повтор")
        raise
    finally:
        log.info("=== прогін завершився ===")


if __name__ == "__main__":
    main()
