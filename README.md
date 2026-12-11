# tg-opportunities

Персональний парсер можливостей зі Telegram. Читає задані канали, відбирає оголошення
про можливості (стажування, інтернатури, вакансії в IT, хакатони, гранти, стипендії,
курси, інтенсиви, школи, обміни), лишає релевантні твоїм інтересам, дедуплікує репости
між каналами й за розкладом присилає структурований дайджест у Telegram-бот.

Стек свідомо мінімальний: один Python-процес, файли замість БД, безкоштовний Gemini,
локальний запуск за розкладом. Один прогін: `ingest → filter → llm → digest`.

## Можливості

- Читає канали як **користувач** (Telethon/MTProto) — те, що Bot API не вміє.
- Інкрементально: лише нові пости від попереднього запуску.
- Keyword-префільтр прибирає явний шум до LLM.
- **Gemini Flash** за один виклик: дедуп репостів + витяг полів + ранкінг релевантності.
- Дайджест у бот із нумерацією й посиланнями на оригінальні пости.
- Анти-повтор між тижнями; стан зберігається лише після успіху прогону.

## Архітектура

| Модуль | Роль |
|--------|------|
| `src/ingest.py` | Telethon: нові пости з каналів від `last_msg_id` |
| `src/filter.py` | keyword-префільтр (межа слова, укр/англ/рос) |
| `src/llm.py` | Gemini: дедуп + витяг (`title/type/deadline/eligibility`) + score |
| `src/digest.py` | анти-повтор, HTML-форматування, надсилання в бот |
| `src/main.py` | оркестрація; стан оновлюється лише після успіху |
| `src/storage.py` | атомарний запис JSON + fingerprint |
| `src/login.py`, `src/get_chat_id.py` | одноразові хелпери налаштування |

## Встановлення

```bash
git clone <твій-репозиторій> tg-opportunities
cd tg-opportunities
python -m venv .venv
# Windows:
.venv\Scripts\python.exe -m pip install -r requirements.txt
# Linux/macOS:
# .venv/bin/python -m pip install -r requirements.txt
```

Потрібен Python 3.11+.

## Налаштування секретів

Скопіюй `.env.example` → `.env` і заповни (файл `.env` у `.gitignore`, не комітиться):

- `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` — з https://my.telegram.org (API development tools).
- `TELEGRAM_SESSION` — одноразовий логін `python src/login.py` (введи номер і код,
  скопіюй надрукований StringSession).
- `GEMINI_API_KEY` — з https://aistudio.google.com/apikey
- `BOT_TOKEN` — створи бота через **@BotFather** (`/newbot`).
- `MY_CHAT_ID` — напиши боту будь-що, тоді `python src/get_chat_id.py` покаже твій id.

## Конфігурація (`config.json`)

- `channels` — канали (`@username` або числовий id);
- `interests.description` — опис інтересів (керує релевантністю в LLM);
- `interests.keywords` — keywords префільтра;
- `gemini_model` — id моделі (звіряти в Google AI Studio — назви free-tier змінюються);
- `backfill_days` — скільки днів історії брати на першому запуску каналу;
- `digest.top_n`, `digest.min_score` — кількість пунктів і поріг релевантності.

## Запуск

```bash
python src/main.py
```

Читає нові пости → фільтрує → Gemini → дайджест у бот. Повторний запуск без нових
постів нічого не надсилає. Лог — `data/run.log`.

Окремі етапи для калібрування: `src/ingest.py`, `src/filter.py`, `src/llm.py`.

## Розклад (macOS launchd)

Два окремі дайджести, щоб пункти з Telegram і з GitHub не конкурували за місця:

- `deploy/com.tg-opportunities.plist` — `main.py telegram`, середа та субота о 21:00;
- `deploy/com.tg-opportunities.github.plist` — `main.py github` (стажування SimplifyJobs
  і AI-школи), четвер о 21:00.

Шляхи в них абсолютні: якщо проєкт лежить деінде, заміни їх. Запусти `src/main.py` вручну
хоча б раз до встановлення, щоб з'явився каталог `data/` для `data/launchd.log`.

```bash
cp deploy/com.tg-opportunities.plist deploy/com.tg-opportunities.github.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.tg-opportunities.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.tg-opportunities.github.plist
```

Керування:

```bash
launchctl kickstart -k gui/$(id -u)/com.tg-opportunities   # запустити зараз
launchctl print gui/$(id -u)/com.tg-opportunities          # статус, last exit code
launchctl bootout gui/$(id -u)/com.tg-opportunities        # вимкнути
```

Для GitHub-дайджесту — те саме з міткою `com.tg-opportunities.github`.

Після зміни plist зроби `bootout`, знову скопіюй файл і виконай `bootstrap`.

Якщо Мак спав у запланований час, launchd запустить прогін одразу після пробудження.
Якщо Мак був вимкнений, прогін пропускається до наступного разу. Щоб Мак сам
прокидався, можна виконати `sudo pmset repeat wakeorpoweron WS 20:55:00`
(надійно працює лише від зарядки).

## Файли стану

Пише програма, у `.gitignore`, редагувати вручну не треба:

- `state.json` — останній оброблений `msg_id` на канал;
- `sent.json` — ключі вже надісланих можливостей (анти-повтор);
- `data/run.log` — лог прогонів.

Стан просувається **тільки після успішного дайджесту** — збій безпечно перезапускається
без втрати постів і без дублів.

## Безпека

- **Ніколи не комітити `.env`** — там ключі Telegram, Gemini й токен бота. Захищено `.gitignore`.
- `data/run.log` теж ігнорується — у URL-логах Bot API видно токен.
- Якщо секрет колись витік: перевипусти токен бота через @BotFather (`/revoke`) і ключ
  Gemini в AI Studio, онови `.env`.
