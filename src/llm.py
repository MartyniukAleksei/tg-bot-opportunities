"""Gemini: з батчу відфільтрованих постів — структурований список можливостей.

Батч ріжеться на частини, щоб кожен запит вліз у free-tier ліміт вхідних токенів
на хвилину (250k TPM); між частинами — пауза. Кожен виклик Gemini Flash робить одразу:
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
from datetime import date
from typing import Optional

from google import genai
from google.genai import errors, types
from pydantic import BaseModel

log = logging.getLogger("tg-opportunities.llm")


class Opportunity(BaseModel):
    """Одна можливість на виході LLM. Поля з ROADMAP + source_ids для дедуп-прозорості."""
    title: str
    type: str
    summary: Optional[str] = None
    location: Optional[str] = None
    dates: Optional[str] = None
    deadline: Optional[str] = None
    deadline_date: Optional[str] = None
    link: Optional[str] = None
    eligibility: Optional[str] = None
    relevance_score: int
    source_ids: list[str] = []


SYSTEM_INSTRUCTION = """\
Ти — асистент, що відбирає можливості для студента з потоку постів (Telegram-канали та
куровані списки з GitHub).

Інтереси користувача (відбирай лише релевантне цьому опису):
{interests}

На вхід — список постів, кожен із коротким id (m1, m2, …), каналом, посиланнями й текстом.

Зроби рівно це:
1. Відкинь усе, що НЕ відповідає інтересам користувача (новини, реклама, меми,
   обговорення, оголошення не про можливості). ВИНЯТОК: пости з каналу, що починається
   з «github:», — це вже перевірені курованими списками можливості. Їх НЕ відкидай
   через тематику: поверни кожен окремим пунктом і просто постав чесний
   relevance_score (низький, якщо не по темі). Відкидай їх лише за минулим дедлайном.
2. Об'єднай дублікати-репости: якщо та сама можливість зустрічається в кількох постах
   (навіть різних каналах), зроби ОДИН пункт і перелічи всі вхідні id у source_ids.
3. Для кожної можливості витягни:
   - title: коротка назва можливості (з назвою компанії/організатора);
   - type: РІВНО одне зі значень: «Стажування», «Вакансія», «Школа», «Стипендія»,
     «Грант», «Хакатон / конкурс», «Обмін», «Курс / тренінг», «Інше».
     Літні/зимові школи (і fellowship-школи на кшталт LANL) — «Школа»; fellowship-
     чи intern-позиція в компанії — «Стажування»;
   - summary: 1–2 речення чистою УКРАЇНСЬКОЮ (без англійських вставок, окрім назв):
     що це і що саме дає — оплата, стипендія, покриття проїзду й проживання або
     вартість участі. Лише те, що є в тексті поста: не вигадуй оплату, вартість чи
     умови (зокрема не пиши «оплачуване», якщо про оплату в тексті нічого немає).
     Не повторюй те, що вже є в інших полях (дедлайн, «набір постійний»,
     місце, ступінь). Якщо крім назви сказати нічого — одне коротке речення
     про суть ролі, або null;
   - location: де проходить (місто, країна / онлайн / remote), або null;
   - dates: коли проходить сама програма / стажування (період або сезон), або null;
   - deadline: дедлайн подачі УКРАЇНСЬКОЮ, дату — як у тексті («20 грудня 2026»,
     «рання реєстрація до 15 грудня 2026»). Якщо набір постійний (rolling, registration
     open) — «постійний набір»; «(опубліковано YYYY-MM-DD)» додавай ЛИШЕ якщо в тексті
     є рядок posted / дата публікації. Невідомо, TBA, N/A — null;
   - deadline_date: той самий дедлайн у форматі YYYY-MM-DD, якщо в тексті є конкретна
     дата (для раннього/early-bird дедлайну — його дата). Для rolling чи невідомого — null;
   - link: посилання для подачі чи деталей, СКОПІЙОВАНЕ дослівно з вхідних посилань
     поста (не вигадуй; null, якщо немає);
   - eligibility: хто може брати участь / вимоги, стисло УКРАЇНСЬКОЮ
     («магістранти й аспіранти», «студенти бакалаврату»), або null;
   - relevance_score: ціле 0–10 — наскільки точно відповідає інтересам.
4. Поверни JSON-масив можливостей, відсортований за relevance_score спадно.

Сьогодні {today}. Відкинь можливості, дедлайн подачі яких уже минув або які вже
відбулися (дати проведення в минулому). Дату без року («30 May») відносимо до
найближчого такого дня в майбутньому, лише якщо з контексту не видно, що він минув.
Якщо релевантних можливостей немає — поверни порожній масив.
"""


def _post_block(i, m):
    """Один пост як текстовий блок: id + канал + посилання + текст."""
    links = ", ".join(m.get("links") or []) or "(немає)"
    text = (m.get("text") or "").strip()
    return f"id: m{i}\nКанал: {m.get('channel')}\nПосилання: {links}\nТекст:\n{text}"


# Бюджет однієї частини в символах. Консервативно ~2 символи на токен →
# ~180k токенів, із запасом до free-tier ліміту 250k вхідних токенів на хвилину.
CHUNK_CHARS = 360_000
# Ліміт постів у частині: на сотнях постів в одному запиті Gemini «лінується» й
# повертає лише кілька пунктів (181 пост → 5), тож тримаємо частини невеликими.
CHUNK_POSTS = 80
# Пауза після повної за символами частини, щоб хвилинне вікно TPM звільнилося.
# Після меншої частини пауза пропорційно коротша.
CHUNK_PAUSE_SEC = 65


def _build_chunks(numbered, max_chars=CHUNK_CHARS, max_posts=CHUNK_POSTS):
    """Розбити пари (номер, пост) на тексти-запити: ≤ max_chars і ≤ max_posts постів.

    id (m1, m2, …) — наскрізні номери всього батчу (і при повторному запиті частини),
    тож id_map у extract працює для всіх частин. Задовгий пост обрізається.
    """
    chunks, blocks, size = [], [], 0
    for i, m in numbered:
        block = _post_block(i, m)[:max_chars]
        if blocks and (size + len(block) > max_chars or len(blocks) >= max_posts):
            chunks.append(blocks)
            blocks, size = [], 0
        blocks.append(block)
        size += len(block) + 7  # + роздільник
    if blocks:
        chunks.append(blocks)
    return ["Пости:\n\n" + "\n\n---\n\n".join(b) for b in chunks]


def _parse(response):
    """Відповідь Gemini → list[dict]."""
    parsed = response.parsed
    if parsed:
        return [o.model_dump() for o in parsed]
    # Fallback, якщо SDK не розпарсив у pydantic.
    return json.loads(response.text)


# Тимчасові помилки, які варто перечекати: 429 (квота) + 5xx (перевантаження Google).
RETRYABLE_CODES = {429, 500, 502, 503, 504}


async def _generate_with_retry(client, model, contents, cfg, max_retries=5, base_delay=15):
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
    """Батч повідомлень → список можливостей від Gemini (list[dict]), без відбору.

    Порожній вхід → []. Відбір (min_score, top_n, термінові) — у select().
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
        system_instruction=SYSTEM_INSTRUCTION.format(
            interests=interests, today=date.today().isoformat()
        ),
        response_mime_type="application/json",
        response_schema=list[Opportunity],
        temperature=0.2,
    )

    numbered = list(enumerate(messages, start=1))
    log.info("extract: %d постів → Gemini (%s)", len(messages), model)
    opps = await _extract_numbered(client, model, cfg, numbered)

    # Перевірка повноти для курованих GitHub-джерел: Gemini на великих батчах мовчки
    # пропускає частину записів (навіть усупереч промпту). Непокриті — ще одним запитом.
    covered = {sid for o in opps for sid in (o.get("source_ids") or [])}
    missing = [(i, m) for i, m in numbered
               if str(m.get("channel", "")).startswith("github:") and f"m{i}" not in covered]
    if missing:
        log.info("extract: %d GitHub-записів без пункту — повторний запит", len(missing))
        await asyncio.sleep(5)
        opps.extend(await _extract_numbered(client, model, cfg, missing))

    # Перекласти ефемерні id (m1, m2, …) у стабільну ідентичність поста
    # "канал:msg_id" — це якір для надійного анти-повтору (digest.py).
    id_map = {f"m{i}": f"{m.get('channel')}:{m.get('msg_id')}"
              for i, m in enumerate(messages, start=1)}
    for o in opps:
        o["sources"] = [id_map[s] for s in (o.get("source_ids") or []) if s in id_map]
    return opps


def select(config, opps):
    """Фінальний відбір для дайджесту: прострочені геть; термінові (дедлайн ≤
    digest.urgent_days) — завжди й першими; решта — за score з min_score і top_n.

    Працює і для пунктів від Gemini, і для готових пунктів (школи з GitHub).
    """
    digest = config.get("digest", {})
    min_score = digest.get("min_score", 0)
    top_n = digest.get("top_n", len(opps))
    urgent_days = digest.get("urgent_days", 21)

    today = date.today()
    kept = []
    for o in opps:
        d = _parse_date(o.get("deadline_date"))
        if d and d < today:
            continue  # страховка: прострочене, навіть якщо LLM пропустила
        o["_urgent"] = bool(d and (d - today).days <= urgent_days)
        if o.get("relevance_score", 0) >= min_score:
            kept.append(o)

    # Термінові (дедлайн ≤ urgent_days) ідуть завжди й першими, понад ліміт top_n;
    # решта — за score, обрізана до top_n.
    urgent = sorted((o for o in kept if o["_urgent"]),
                    key=lambda o: o["deadline_date"])
    rest = sorted((o for o in kept if not o["_urgent"]),
                  key=lambda o: o.get("relevance_score", 0), reverse=True)
    cut = rest[top_n:]
    opps = urgent + rest[:top_n]

    log.info("select: %d можливостей (термінових %d) після min_score=%d/top_n=%d; "
             "обрізано лімітом: %s", len(opps), len(urgent), min_score, top_n,
             [o.get("title") for o in cut] or "—")
    return opps


async def _extract_numbered(client, model, cfg, numbered):
    """Пари (номер, пост) → можливості, частинами з паузою під ліміт TPM.

    Будь-яка частина впала → виняток летить у main, state не просувається.
    """
    chunks = _build_chunks(numbered)
    opps = []
    for n, contents in enumerate(chunks, start=1):
        if n > 1:
            prev = len(chunks[n - 2])
            await asyncio.sleep(max(5, CHUNK_PAUSE_SEC * prev / CHUNK_CHARS))
        response = await _generate_with_retry(client, model, contents, cfg)
        part = _parse(response)
        log.info("extract: частина %d/%d (%d символів) → %d можливостей",
                 n, len(chunks), len(contents), len(part))
        opps.extend(part)
    return opps


def _parse_date(value):
    """'YYYY-MM-DD' → date, або None для порожнього / невалідного."""
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


async def _run_pipeline():
    """ingest (свіжий семпл) → prefilter → extract. Для __main__-тесту."""
    import ingest
    import filter as flt
    import storage

    config = storage.load_json(ingest.CONFIG_PATH, default={})
    messages, _ = await ingest.fetch_new(config, {})
    kept, _ = flt.prefilter(messages, config["interests"]["keywords"])
    return select(config, await extract(config, kept))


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
