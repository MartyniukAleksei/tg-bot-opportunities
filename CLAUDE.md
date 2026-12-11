# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project status

Phases 0–5 of `docs/ROADMAP.md` are implemented (`src/`) and the bot runs on a
schedule. The design lives in `docs/` (written in Ukrainian): `MISSION.md`,
`TECHSTACK.md`, `ROADMAP.md` — read them before changing behavior. Phase 6
(enhancements) only after 0–5 run on real data for a week+.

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
launchd → ingest → filter → llm → digest
```

- **`src/ingest.py`** — Telethon (MTProto, user session) reads new posts per channel
  since the stored `last_msg_id`. Bot API can't read subscribed channels; Telethon
  logs in as the user. Channels processed sequentially with pauses; wrap in
  `try/except FloodWaitError` → `await asyncio.sleep(e.seconds)`.
- **`src/github_sources.py`** — curated GitHub lists via `httpx` (raw files, no auth):
  SimplifyJobs internships `listings.json` (new by `date_posted`; US/Canada-only,
  placement/apprentice and off-topic titles skipped) become post-shaped dicts that go
  through filter → llm. The `awesome-ai-summerschool` README tables (new by school URL)
  become ready digest items **without Gemini** (it silently dropped schools in large
  batches); held events and passed deadlines are filtered and `deadline_date` parsed in
  code. Both merge in `llm.select()` (urgent deadlines ≤ `digest.urgent_days` always
  included first, then `min_score` / `top_n`). State lives in `state.json` under
  `github:<repo>`; same success-only invariant.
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

- **`config.json`** — hand-edited: `channels`, `github_sources`, `interests.description` (drives LLM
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
python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
.venv/bin/python src/login.py     # one-time: interactive Telegram login → prints StringSession for .env TELEGRAM_SESSION
.venv/bin/python src/main.py telegram   # Telegram-channel digest only
.venv/bin/python src/main.py github     # GitHub digest only (SimplifyJobs + AI schools)
.venv/bin/python src/main.py            # both, one after another (two separate digests)
```

There are **two separate digests** so Telegram and GitHub items never compete for the
same `top_n` slots: each mode has its own state keys, its own `digest.<mode>` overrides
in `config.json`, and a header line. Scheduling is **macOS launchd** (this is a Mac):
`deploy/com.tg-opportunities.plist` (`telegram`, Wednesday and Saturday 21:00) and
`deploy/com.tg-opportunities.github.plist` (`github`, Thursday 21:00) are copied to
`~/Library/LaunchAgents/`. A run missed while the Mac was asleep fires on wake.
Logs go to `data/run.log`; crashes before logging is set up go to `data/launchd.log`.

## Conventions

- `.env`, `state.json`, `sent.json`, and `data/` are gitignored.
- All Telegram/Gemini I/O is `asyncio`.
- Keep dependencies to the four in `requirements.txt`; do not add infrastructure.
