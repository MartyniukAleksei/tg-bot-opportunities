"""Додаткові джерела з GitHub: курировані списки стажувань і AI-шкіл.

- Стажування SimplifyJobs перетворюються на «пости» формату Telegram
  ({channel, msg_id, date, text, links}) і йдуть шляхом filter → llm → digest
  (Gemini оцінює релевантність).
- Школи з awesome-ai-summerschool уже структуровані (місце, дати, дедлайн, вартість),
  тож стають готовими пунктами дайджесту БЕЗ Gemini: модель на великих батчах
  непередбачувано губила частину шкіл. Дедлайн розбирається кодом.

Джерела (налаштовуються в config["github_sources"]):
- simplify — SimplifyJobs/SummerYYYY-Internships: структурований listings.json.
  Новизна — за date_posted (state: {"last_msg_id": max date_posted}).
- summer_schools — hazratali/awesome-ai-summerschool: markdown-таблиці в README.
  Новизна — за посиланням школи (state: {"seen": [url, ...]}).

fetch_new() лише ПОВЕРТАЄ (messages, opportunities, new_state); стан зберігає
main.py після успішного дайджесту. Збій одного джерела логується й пропускається,
його стан лишається старим (наступний запуск повторить).
"""

import logging
import re
from datetime import date, datetime, timedelta, timezone

import httpx

log = logging.getLogger("tg-opportunities.github")

RAW = "https://raw.githubusercontent.com/{repo}/{branch}/{path}"
TIMEOUT = httpx.Timeout(60.0)

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN",
    "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV",
    "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN",
    "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC", "PR",
}
US_STATE_NAMES = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut",
    "delaware", "florida", "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa",
    "kansas", "kentucky", "louisiana", "maine", "maryland", "massachusetts", "michigan",
    "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada",
    "new hampshire", "new jersey", "new mexico", "new york", "north carolina",
    "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania", "rhode island",
    "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont", "virginia",
    "washington", "west virginia", "wisconsin", "wyoming",
}
US_CITY_ALIASES = {"sf", "south sf", "nyc", "la", "dc", "bay area"}

# Британські формати лише для студентів місцевих вузів / з правом на роботу у UK:
# річна практика в межах навчання («year in industry», «industrial placement»)
# та apprenticeships. SimplifyJobs кладе їх у ту саму категорію, що й стажування.
LOCAL_ONLY_RE = re.compile(
    r"year in industry|industrial placement|placement year|\bplacement\b|apprentice",
    re.I,
)


def _is_us_or_canada(location):
    """Чи локація зі SimplifyJobs у США/Канаді («Charleston, WV», «SF», «Toronto, ON, Canada»)."""
    loc = location.strip()
    low = loc.lower()
    if low in US_CITY_ALIASES or low in US_STATE_NAMES:
        return True
    if "usa" in low or "united states" in low or "canada" in low:
        return True
    tail = loc.rsplit(",", 1)[-1].strip()
    return "," in loc and tail in US_STATES


# Назва стажування має стосуватися SWE / AI / ML / Data / Quant / research.
# Відсікає «Support Operations Analyst», «Mechatronics Intern», «Statistician» тощо,
# яким Gemini непослідовно ставив 6–8. Перекривається config `title_keywords`.
DEFAULT_TITLE_KEYWORDS = [
    "software", "engineer", "developer", "swe", "sde", "backend", "frontend",
    "full stack", "fullstack", "machine learning", "ml", "ai", "artificial intelligence",
    "deep learning", "data", "research", "quant", "scientist", "computer vision", "nlp",
    "llm", "applied science", "algorithm",
]


def _title_re(keywords):
    return re.compile(r"\b(" + "|".join(re.escape(k) for k in keywords) + r")", re.I)


async def _fetch_simplify(client, cfg, state, cutoff):
    """Нові стажування зі SimplifyJobs listings.json (з date_posted > збереженого)."""
    repo = cfg["repo"]
    key = f"github:{repo}"
    url = RAW.format(repo=repo, branch=cfg.get("branch", "dev"),
                     path=".github/scripts/listings.json")
    resp = await client.get(url)
    resp.raise_for_status()
    listings = resp.json()

    last = state.get(key, {}).get("last_msg_id") or int(cutoff.timestamp())
    categories = set(cfg.get("categories") or [])
    title_ok = _title_re(cfg.get("title_keywords") or DEFAULT_TITLE_KEYWORDS)
    skip_us_ca = cfg.get("skip_us_canada", True)

    messages, max_posted, skipped_loc, skipped_local, skipped_title = [], last, 0, 0, 0
    for x in listings:
        posted = x.get("date_posted") or 0
        if posted <= last:
            continue
        max_posted = max(max_posted, posted)
        if not x.get("active") or not x.get("is_visible", True):
            continue
        if categories and x.get("category") not in categories:
            continue
        if LOCAL_ONLY_RE.search(x.get("title") or ""):
            skipped_local += 1
            continue
        if not title_ok.search(x.get("title") or ""):
            skipped_title += 1
            continue
        locations = x.get("locations") or []
        if skip_us_ca and locations and all(_is_us_or_canada(l) for l in locations):
            skipped_loc += 1
            continue
        text = (
            f"[Internship] {x.get('company_name')} — {x.get('title')}\n"
            f"Terms: {', '.join(x.get('terms') or []) or '—'}\n"
            f"Locations: {'; '.join(locations) or '—'}\n"
            f"Category: {x.get('category') or '—'}\n"
            f"Degrees: {', '.join(x.get('degrees') or []) or '—'}\n"
            f"Sponsorship: {x.get('sponsorship') or '—'}\n"
            f"Deadline: rolling — no fixed date, apply early "
            f"(posted {datetime.fromtimestamp(posted, timezone.utc).date().isoformat()})"
        )
        messages.append({
            "channel": key,
            "msg_id": x.get("id"),
            "date": datetime.fromtimestamp(posted, timezone.utc).isoformat(),
            "text": text,
            "links": [x["url"]] if x.get("url") else [],
        })

    log.info("%s: %d нових (відкинуто США/Канада: %d, placement/apprentice: %d, "
             "не по темі за назвою: %d), date_posted %s -> %s", key, len(messages),
             skipped_loc, skipped_local, skipped_title, last, max_posted)
    return messages, [], {"last_msg_id": max_posted}


_SECTION_RE = re.compile(r"^##\s+Summer Schools in (\d{4})\s*$")
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_MONTH_RE = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?", re.I)
_YEAR_RE = re.compile(r"\b(20\d{2})\b")


_DMY_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
    r"[a-z]*\.?,?\s*(20\d{2})?", re.I)
_MDY_RE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?!\d)"
    r"(?:st|nd|rd|th)?,?\s*(20\d{2})?", re.I)
_MY_RE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(20\d{2})\b", re.I)


def _deadline_dates(cell, default_year):
    """Усі дати з клітинки Deadline: «15 December 2026», «June 13, 2026», «Nov 2026»
    (місяць без дня → останній день місяця). Рік не вказано → default_year."""
    found = []
    for d, mon, y in _DMY_RE.findall(cell or ""):
        found.append((int(y or default_year), _MONTHS[mon[:3].lower()], int(d)))
    for mon, d, y in _MDY_RE.findall(cell or ""):
        found.append((int(y or default_year), _MONTHS[mon[:3].lower()], int(d)))
    if not found:
        for mon, y in _MY_RE.findall(cell or ""):
            m = _MONTHS[mon[:3].lower()]
            nxt = date(int(y) + (m == 12), m % 12 + 1, 1)
            found.append(((nxt - timedelta(days=1)).timetuple()[:3]))
    dates = []
    for y, m, d in found:
        try:
            dates.append(date(y, m, d))
        except ValueError:
            pass
    return dates


def _school_opportunity(s, key, today):
    """Рядок таблиці → (готовий пункт дайджесту | None, причина пропуску).

    deadline_date — найближча майбутня дата з клітинки Deadline (рання реєстрація,
    стипендія тощо). Усі дати в минулому → дедлайн минув, школу пропускаємо.
    Без дат (rolling, TBA, Check website) → дедлайн невідомий, школу лишаємо.
    """
    cells = dict(zip(COLUMNS, s["cells"]))
    if _already_held(cells.get("Date", ""), s["year"], today):
        return None, "held"
    deadline_cell = cells.get("Deadline", "")
    dates = _deadline_dates(deadline_cell, s["year"])
    upcoming = sorted(d for d in dates if d >= today)
    if dates and not upcoming:
        return None, "deadline"

    summary_parts = []
    for col, label in (("Fee", "💶 Вартість"), ("Scholarship", "🎓 Стипендія / підтримка"),
                       ("Organizers", "🏛 Організатори")):
        val = cells.get(col, "").strip().rstrip(".")
        if val and val.upper() not in ("N/A", "-", "—"):
            summary_parts.append(f"{label}: {val}")
    return {
        "title": s["name"],
        "type": "Школа",
        "summary": "\n".join(summary_parts) or None,
        "location": cells.get("Venue") or None,
        "dates": cells.get("Date") or None,
        "deadline": deadline_cell or None,
        "deadline_date": upcoming[0].isoformat() if upcoming else None,
        "link": s["url"],
        "eligibility": None,
        "relevance_score": SCHOOL_SCORE,
        "sources": [f"{key}:{s['url']}"],
    }, None


def _already_held(date_cell, section_year, today):
    """Чи школа вже пройшла: остання згадана в колонці Date дата (місяць/рік) раніше
    за поточний місяць. «7-9 July 2026» при грудні 2026 → True. Якщо місяць не
    розпізнано — False (хай вирішує LLM)."""
    months = _MONTH_RE.findall(date_cell or "")
    if not months:
        return False
    years = _YEAR_RE.findall(date_cell)
    year = int(years[-1]) if years else section_year
    return (year, _MONTHS[months[-1][:3].lower()]) < (today.year, today.month)
_LINK_RE = re.compile(r"\[(.+?)\]\((\S+?)\)")
COLUMNS = ["Name", "Venue", "Date", "Deadline", "Organizers", "Fee", "Scholarship"]
# Школи з курованого AI-списку тематично завжди релевантні; фіксований score, щоб
# пройти digest.min_score і конкурувати за top_n зі стажуваннями.
SCHOOL_SCORE = 8


def _parse_schools(readme, min_year):
    """Рядки таблиць із розділів «## Summer Schools in YYYY», де YYYY >= min_year."""
    schools, year = [], None
    for line in readme.splitlines():
        m = _SECTION_RE.match(line.strip())
        if m:
            year = int(m.group(1))
            continue
        if line.startswith("## "):
            year = None
            continue
        if year is None or year < min_year or "|" not in line:
            continue
        link = _LINK_RE.search(line)
        if not link:  # заголовок таблиці чи роздільник ------
            continue
        cells = [c.strip() for c in line.split("|")]
        schools.append({"year": year, "name": link.group(1), "url": link.group(2),
                        "cells": cells})
    return schools


async def _fetch_summer_schools(client, cfg, state):
    """Нові AI summer/winter schools з README (ще не бачені за url) → готові пункти."""
    repo = cfg["repo"]
    key = f"github:{repo}"
    url = RAW.format(repo=repo, branch=cfg.get("branch", "main"), path="README.md")
    resp = await client.get(url)
    resp.raise_for_status()

    seen = set(state.get(key, {}).get("seen") or [])
    today = datetime.now(timezone.utc).date()
    opps, skipped = [], {"held": 0, "deadline": 0}
    for s in _parse_schools(resp.text, today.year):
        if s["url"] in seen:
            continue
        seen.add(s["url"])
        opp, why = _school_opportunity(s, key, today)
        if opp:
            opps.append(opp)
        else:
            skipped[why] += 1

    log.info("%s: %d нових шкіл (уже відбулися: %d, дедлайн минув: %d)",
             key, len(opps), skipped["held"], skipped["deadline"])
    return [], opps, {"seen": sorted(seen)}


async def fetch_new(config, state):
    """Усі GitHub-джерела з config. Повертає (messages, opportunities, new_state).

    messages — пости для filter → llm; opportunities — готові пункти дайджесту.
    Стан НЕ зберігає.
    """
    sources = config.get("github_sources") or {}
    if not sources:
        return [], [], dict(state)

    cutoff = datetime.now(timezone.utc) - timedelta(days=config.get("backfill_days", 7))
    messages, opps, new_state = [], [], dict(state)
    fetchers = {
        "simplify": lambda c, cfg: _fetch_simplify(c, cfg, state, cutoff),
        "summer_schools": lambda c, cfg: _fetch_summer_schools(c, cfg, state),
    }

    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
        for name, cfg in sources.items():
            fetch = fetchers.get(name)
            if not fetch or not cfg.get("repo"):
                log.warning("github_sources.%s: невідоме джерело або нема repo — пропускаю", name)
                continue
            try:
                msgs, src_opps, src_state = await fetch(client, cfg)
            except Exception:
                log.exception("github:%s: помилка — пропускаю джерело", cfg.get("repo"))
                continue
            messages.extend(msgs)
            opps.extend(src_opps)
            new_state[f"github:{cfg['repo']}"] = src_state

    return messages, opps, new_state
