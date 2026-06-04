"""Gemini: з одного батчу відфільтрованих постів — структурований список можливостей.

Один виклик Gemini Flash (1M-вікно вміщає весь тижневий батч) робить одразу:
- дедуп репостів (та сама можливість у різних каналах → один пункт);
- витяг полів (title, type, deadline, link, eligibility);
- ранкінг за відповідністю інтересам (relevance_score 0–10).

Парсинг надійний через structured output (response_schema). 429 RESOURCE_EXHAUSTED
обробляється експоненційним ретраєм.
"""

import asyncio
import json
import logging
import os
from typing import Optional

from google import genai
from google.genai import errors, types
from pydantic import BaseModel

log = logging.getLogger("tg-opportunities.llm")


class Opportunity(BaseModel):
    """Одна можливість на виході LLM. Поля з ROADMAP + source_ids для дедуп-прозорості."""
    title: str
    type: str
    deadline: Optional[str] = None
    link: Optional[str] = None
    eligibility: Optional[str] = None
    relevance_score: int
    source_ids: list[str] = []


SYSTEM_INSTRUCTION = """\
Ти — асистент, що відбирає можливості для студента з потоку Telegram-постів.

Інтереси користувача (відбирай лише релевантне цьому опису):
{interests}

На вхід — список постів, кожен із коротким id (m1, m2, …), каналом, посиланнями й текстом.

Зроби рівно це:
1. Відкинь усе, що НЕ відповідає інтересам користувача (новини, реклама, меми,
   обговорення, оголошення не про можливості).
2. Об'єднай дублікати-репости: якщо та сама можливість зустрічається в кількох постах
   (навіть різних каналах), зроби ОДИН пункт і перелічи всі вхідні id у source_ids.
3. Для кожної можливості витягни:
   - title: коротка назва можливості;
   - type: тип (стажування, грант, стипендія, хакатон, школа, обмін, конкурс тощо);
   - deadline: дедлайн подачі як у тексті (або null, якщо не вказано);
   - link: найрелевантніше посилання, СКОПІЙОВАНЕ дослівно з вхідних посилань поста
     (або null, якщо немає);
   - eligibility: хто може брати участь / умови (стисло, або null);
   - relevance_score: ціле 0–10 — наскільки точно відповідає інтересам.
4. Поверни JSON-масив можливостей, відсортований за relevance_score спадно.

Якщо релевантних можливостей немає — поверни порожній масив.
"""


def _build_contents(messages):
    """Зібрати весь батч в один текстовий блок: id + канал + посилання + текст."""
    blocks = []
    for i, m in enumerate(messages, start=1):
        links = ", ".join(m.get("links") or []) or "(немає)"
        text = (m.get("text") or "").strip()
        blocks.append(
            f"id: m{i}\nКанал: {m.get('channel')}\nПосилання: {links}\nТекст:\n{text}"
        )
    return "Пости:\n\n" + "\n\n---\n\n".join(blocks)


# Тимчасові помилки, які варто перечекати: 429 (квота) + 5xx (перевантаження Google).
RETRYABLE_CODES = {429, 500, 502, 503, 504}


async def _generate_with_retry(client, model, contents, cfg, max_retries=5, base_delay=5):
    """Виклик generate_content із ретраєм на тимчасові помилки (429 / 5xx, експоненційно)."""
    for attempt in range(max_retries + 1):
        try:
            return await client.aio.models.generate_content(
                model=model, contents=contents, config=cfg
            )
        except errors.APIError as e:
            if e.code in RETRYABLE_CODES and attempt < max_retries:
                delay = min(base_delay * (2 ** attempt), 120)
                log.warning("%s %s — пауза %d с (спроба %d/%d)",
                            e.code, e.status, delay, attempt + 1, max_retries)
                await asyncio.sleep(delay)
            else:
                raise


async def extract(config, messages):
    """Батч повідомлень → відранжований список можливостей (list[dict]).

    Порожній вхід → []. Застосовує digest.min_score і digest.top_n.
    """
    if not messages:
        log.info("extract: порожній батч, пропускаю виклик LLM")
        return []

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise SystemExit("Немає GEMINI_API_KEY у .env.")

    client = genai.Client(api_key=api_key)
    model = config["gemini_model"]
    interests = config.get("interests", {}).get("description", "")

    cfg = types.GenerateContentConfig(
        system_instruction=SYSTEM_INSTRUCTION.format(interests=interests),
        response_mime_type="application/json",
        response_schema=list[Opportunity],
        temperature=0.2,
    )

    contents = _build_contents(messages)
    log.info("extract: %d постів → Gemini (%s)", len(messages), model)
    response = await _generate_with_retry(client, model, contents, cfg)

    parsed = response.parsed
    if parsed:
        opps = [o.model_dump() for o in parsed]
    else:
        # Fallback, якщо SDK не розпарсив у pydantic.
        opps = json.loads(response.text)

    # Перекласти ефемерні id (m1, m2, …) у стабільну ідентичність поста
    # "канал:msg_id" — це якір для надійного анти-повтору (digest.py).
    id_map = {f"m{i}": f"{m.get('channel')}:{m.get('msg_id')}"
              for i, m in enumerate(messages, start=1)}
    for o in opps:
        o["sources"] = [id_map[s] for s in (o.get("source_ids") or []) if s in id_map]

    digest = config.get("digest", {})
    min_score = digest.get("min_score", 0)
    top_n = digest.get("top_n", len(opps))

    opps = [o for o in opps if o.get("relevance_score", 0) >= min_score]
    opps.sort(key=lambda o: o.get("relevance_score", 0), reverse=True)
    opps = opps[:top_n]

    log.info("extract: %d можливостей після min_score=%d/top_n=%d", len(opps), min_score, top_n)
    return opps


async def _run_pipeline():
    """ingest (свіжий семпл) → prefilter → extract. Для __main__-тесту."""
    import ingest
    import filter as flt
    import storage

    config = storage.load_json(ingest.CONFIG_PATH, default={})
    messages, _ = await ingest.fetch_new(config, {})
    kept, _ = flt.prefilter(messages, config["interests"]["keywords"])
    return await extract(config, kept)


if __name__ == "__main__":
    from dotenv import load_dotenv
    import ingest

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_dotenv(ingest.ENV_PATH)

    opps = asyncio.run(_run_pipeline())

    print()
    print(f"МОЖЛИВОСТЕЙ: {len(opps)}")
    print("=" * 70)
    for o in opps:
        print(f"[{o.get('relevance_score')}] {o.get('type')} — {o.get('title')}")
        print(f"    дедлайн: {o.get('deadline')}")
        print(f"    лінк:    {o.get('link')}")
        print(f"    хто:     {o.get('eligibility')}")
        print(f"    джерела: {o.get('source_ids')}")
        print("-" * 70)
