# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project status

This repo is currently **docs-only** — no code exists yet. The full design lives in
`docs/` (written in Ukrainian): `MISSION.md`, `TECHSTACK.md`, `ROADMAP.md`. Read all
three before writing code. Build strictly phase-by-phase per `docs/ROADMAP.md`
(phases 0 → 5), finishing each phase's "Готово коли" ("done when") criteria before
starting the next. Phase 6 (enhancements) only after 0–5 run on real data for a week+.

## What this is

A **personal, single-user** Telegram opportunity parser. It reads channels the owner
is subscribed to, extracts opportunity posts (internships, grants, scholarships,
hackathons, summer schools, competitions), keeps only ones relevant to the owner's
interests, deduplicates cross-channel reposts, and pushes a structured digest to a
Telegram bot 1–2× per week. Not a SaaS, not multi-user. **Every decision favors
simplicity over scalability.**

## Architecture

Single Python process, one run = one full pipeline pass, state in JSON files. No DB,
no queues, no vector search, no web UI, no microservices — adding any of these
contradicts the mission. Pipeline:

```
cron/Task Scheduler → ingest → filter → llm → digest
```

- **`src/ingest.py`** — Telethon (MTProto, user session) reads new posts per channel
  since the stored `last_msg_id`. Bot API can't read subscribed channels; Telethon
  logs in as the user. Channels processed sequentially with pauses; wrap in
  `try/except FloodWaitError` → `await asyncio.sleep(e.seconds)`.
- **`src/filter.py`** — keyword prefilter (case-insensitive, UA+EN) to drop obvious
  noise before the LLM call. Log kept/dropped counts for keyword calibration.
- **`src/llm.py`** — collects the **entire filtered batch into one Gemini Flash call**
  (1M context window). Gemini does dedup of reposts + field extraction
  (`title, type, deadline, link, eligibility`) + `relevance_score` 0–10, returning a
  strict JSON array. Use `response_mime_type: "application/json"` + response schema.
  Retry on `429 RESOURCE_EXHAUSTED` with exponential backoff.
- **`src/digest.py`** — drops opportunities whose fingerprint is already in
  `sent.json`, groups by type, formats Markdown, sends via Telegram Bot API
  (`httpx` `sendMessage`), splitting messages over the ~4096-char limit.
- **`src/storage.py`** — JSON load/save, `make_fingerprint(title, link)` (sha256),
  **atomic writes** (temp file + rename) so an interruption never corrupts state.
- **`src/main.py`** — orchestrates the pipeline with per-step logging and a top-level
  try/except.

### Critical invariant: state only advances on success

`state.json` (per-channel `last_msg_id`) and `sent.json` (sent fingerprints) must be
updated **only after** their corresponding step succeeds, so a crashed run can be
safely re-run without losing posts or re-sending a digest. This is what makes the
whole thing idempotent and unattended-safe.

## State files (not a DB)

- **`config.json`** — hand-edited: `channels`, `interests.description` (drives LLM
  relevance), `interests.keywords` (drives prefilter), `gemini_model`, `digest`
  (`top_n`, `min_score`).
- **`state.json`** — program-written: `{ "@channel": { "last_msg_id": N } }`.
- **`sent.json`** — program-written: list of `{ fingerprint, title, sent_at }` for
  cross-week anti-repeat.
- **`.env`** — secrets (gitignored): `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`,
  `TELEGRAM_SESSION` (StringSession), `GEMINI_API_KEY`, `BOT_TOKEN`, `MY_CHAT_ID`.

The Gemini model ID lives in `config.json`, **never hardcoded** — Google renames
free-tier Flash models and cuts quotas; verify the current name in Google AI Studio.

## Commands

```
pip install -r requirements.txt   # telethon, google-genai, httpx, python-dotenv
python src/login.py               # one-time: interactive Telegram login → prints StringSession for .env TELEGRAM_SESSION
python src/main.py                # run the full pipeline once (also what Task Scheduler calls)
```

Scheduling is **Windows Task Scheduler** (this is a Windows machine), running
`python src/main.py` 1–2× per week with the project as the working directory. Logs
go to `data/run.log`.

## Conventions

- `.env`, `state.json`, `sent.json`, and `data/` are gitignored.
- All Telegram/Gemini I/O is `asyncio`.
- Keep dependencies to the four in `requirements.txt`; do not add infrastructure.
