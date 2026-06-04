# Tech Stack

Стек свідомо мінімальний: один Python-процес, файли замість БД, безкоштовний
LLM, локальний запуск за розкладом.

## Основа

| Шар | Технологія | Чому саме це |
|-----|-----------|--------------|
| Мова | Python 3.11+ (`asyncio`) | Telethon і Gemini SDK — асинхронні |
| Читання Telegram | **Telethon** (MTProto) | єдиний спосіб читати канали, на які підписаний як користувач; Bot API так не вміє |
| LLM | **Gemini Flash** (free tier) | 1M контекст → весь тижневий батч в один виклик; безкоштовно для 1–2 запусків/тиждень |
| Gemini SDK | `google-genai` | офіційний уніфікований SDK, підтримує structured output |
| Доставка | **Telegram Bot API** | бот пише мені в особисті; простий `sendMessage` через HTTP |
| HTTP-клієнт | `httpx` | async, для викликів Bot API |
| Сховище | **JSON-файли** | без БД — на цьому обсязі це не потрібно |
| Розклад | **Windows Task Scheduler** (локально) | запуск 1–2 рази на тиждень; на *nix був би cron |
| Секрети | `.env` + `python-dotenv` | API-ключі, токен бота, my chat_id |

> **Примітка про модель Gemini.** Назва free-tier Flash-моделі змінюється
> (`gemini-2.5-flash`, `gemini-3-flash` тощо), а Google періодично ріже квоти.
> Тому конкретний ID моделі тримаємо в `config.json`, а не в коді, і обробляємо
> `429 RESOURCE_EXHAUSTED` з ретраєм. Актуальну назву звіряти в Google AI Studio.

> **Приватність.** На безкоштовному тарифі Google може використовувати промпти
> для тренування. Для публічних оголошень з каналів це прийнятно — нічого
> приватного в батч не потрапляє.

## Файли стану (замість БД)

Усі дані — звичайні JSON-файли в корені/`data/`. Жодних схем, міграцій, з'єднань.

### `config.json` — налаштування (редагую руками)
```json
{
  "channels": ["@channel_one", "@channel_two", "-1001234567890"],
  "interests": {
    "description": "Стажування й гранти в ML/AI, дата-сайєнс, хакатони, літні школи, обміни для студентів-першокурсників технічних спеціальностей",
    "keywords": ["стажування", "intern", "грант", "grant", "стипендія",
                 "хакатон", "hackathon", "школа", "summer school", "обмін",
                 "дедлайн", "deadline", "application", "конкурс"]
  },
  "gemini_model": "gemini-2.5-flash",
  "digest": { "top_n": 15, "min_score": 6 }
}
```

### `state.json` — звідки продовжувати (пише програма)
```json
{ "@channel_one": { "last_msg_id": 4821 }, "@channel_two": { "last_msg_id": 1903 } }
```
Зберігає останній оброблений `message_id` на канал, щоб не перечитувати старе.

### `sent.json` — антиповтор (пише програма)
```json
[ { "fingerprint": "a1b2c3...", "title": "Google STEP 2026", "sent_at": "2026-06-01" } ]
```
`fingerprint` = хеш від назви+посилання. Перед відправкою звіряємось, щоб одна
можливість не прийшла двічі в наступному дайджесті.

### `.env` — секрети (не комітимо)
```
TELEGRAM_API_ID=...
TELEGRAM_API_HASH=...
TELEGRAM_SESSION=...        # StringSession після одноразового логіну
GEMINI_API_KEY=...
BOT_TOKEN=...               # токен бота від @BotFather
MY_CHAT_ID=...              # мій chat_id, куди бот шле дайджест
```

## Структура репозиторію

```
tg-opportunities/
├── config.json            # налаштування (канали, інтереси, keywords)
├── .env                   # секрети (в .gitignore)
├── state.json             # last_msg_id на канал
├── sent.json              # лог надісланих можливостей
├── requirements.txt
├── README.md
├── data/
│   └── raw/               # (опційно) дамп сирих батчів для дебагу
└── src/
    ├── main.py            # оркеструє один прогін усього пайплайну
    ├── storage.py         # читання/запис JSON, fingerprint, lock
    ├── ingest.py          # Telethon: вичитати нові пости since last_msg_id
    ├── filter.py          # keyword-префільтр
    ├── llm.py             # Gemini: батч → дедуп + витяг + score (JSON)
    └── digest.py          # форматування + надсилання через Bot API
```

## Залежності (`requirements.txt`)

```
telethon
google-genai
httpx
python-dotenv
```

Усе. Чотири пакети, нуль інфраструктури.
