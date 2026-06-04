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

## Розклад (Windows Task Scheduler)

Шляхи в коді рахуються від файлу, тож робоча директорія не важлива. У PowerShell
(заміни `$proj` на свій шлях):

```powershell
$proj = "C:\шлях\до\tg-opportunities"
$action   = New-ScheduledTaskAction -Execute "$proj\.venv\Scripts\python.exe" -Argument "$proj\src\main.py"
$trigger  = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Wednesday,Saturday -At "21:00"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun
Register-ScheduledTask -TaskName "tg-opportunities" -Action $action -Trigger $trigger -Settings $settings -Force
```

`-StartWhenAvailable` надолужує пропущений запуск після ввімкнення; `-WakeToRun`
будить комп зі сну. (Linux/macOS — звичайний `cron`.)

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
