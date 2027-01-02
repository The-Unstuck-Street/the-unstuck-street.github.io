# Newsy

Weekly news newspaper for **The Unstuck Street**. It collects news candidates,
picks the most useful stories, writes a short issue, and renders it in the site's
theme. Python + GitHub Actions; no agent framework.

## Status

- **M0 — Scaffold:** done (this folder, config, requirements, template).
- **M1 — Collect:** done (`src/collect.py`, no tokens).
- **M2 — Triage + enrich:** done (`src/enrich.py` no tokens; `src/triage.py` one Gemini Flash call).
- **M3 — Write issue JSON:** done (`src/write_issue.py`, one Gemini call; newspaper + card + LinkedIn copy).
- **M4 — Images + credits:** done (`src/images.py`; publisher images downloaded + localised, credited + linked; open-licence swap-in is a one-function change later).
- **M5 — Render + email + publish:** done (`src/build_site.py`, `src/cards.py`, `src/publish.py`, `src/send_draft.py`; newspaper + archive + TLDR cards + issue email).
- **M6 — GitHub Actions:** done (`.github/workflows/newsy-weekly.yml` weekly issue + email, `.github/workflows/newsy-publish.yml` publishes the chosen issue date).

## Quickstart

From the repo root:

```bash
python3 -m venv .venv
.venv/bin/pip install -r newsy/requirements.txt

# Fetch feeds, clean + dedupe, write newsy/data/pool/YYYY-MM-DD.json and print headlines
.venv/bin/python newsy/src/collect.py

# Print only (no file write)
.venv/bin/python newsy/src/collect.py --no-write
```

Edit feeds and limits in `newsy/config.yaml`.

### What `collect.py` does

- Fetches every RSS feed in `config.yaml` (failures are reported per feed, not fatal).
- Keeps items from the last `window_days` days (undated items are skipped).
- Normalises: canonical URL (tracking params stripped), plain-text summary, UTC date, stable ID.
- Skips URLs already in `newsy/data/seen.json`.
- De-duplicates by canonical URL and near-identical headlines across sources.
- Sorts newest first, caps at `max_pool`, writes the pool JSON.

`seen.json` is only *read* at harvest time. It should be updated when an issue is
published, so the same story is not reused in a later issue:

```json
{ "urls": ["https://example.com/story-from-issue-001"] }
```

### M2 — Enrich then triage

```bash
# 1) Enrich: fetch each article, extract body text + image metadata (no tokens)
.venv/bin/python newsy/src/enrich.py
.venv/bin/python newsy/src/enrich.py --date 2027-01-01 --limit 5 --no-write

# 2) Triage: one Gemini Flash call picks lead + up to 5 stories
#    Key from env or newsy/.env (copy .env.example to .env and set GOOGLE_API_KEY).
.venv/bin/python newsy/src/triage.py
.venv/bin/python newsy/src/triage.py --no-llm   # keyless heuristic test run
```

- `enrich.py` writes `data/enriched/YYYY-MM-DD.json`: keeps up to `enrich.extract_chars`
  of article text per item, falls back to the RSS summary if the page fails, and stores
  `image_url`/`image_alt` for M4. Progress is logged per item.
- `triage.py` writes `data/triaged/YYYY-MM-DD.json` with `lead` + `stories[]` (full enriched
  items plus `triage.topic`, `why_it_matters`, `usefulness`), `editor_note`, skipped count
  and token usage. Only `triage.prompt_chars` of each candidate is sent; unknown or
  duplicate IDs returned by the model are dropped, and the lead is forced to be in the list.
  Tech is a main section: the prompt asks for at least two tech stories and
  `min_tech_stories` (default 2 in `config.yaml`) is enforced by swapping in the best tech
  candidates and featuring them right after the lead if the model returns fewer.
- `--no-llm` is a keyword/recency fallback for local testing without a key; it cannot
  tell that two headlines are the same story, so do not publish its picks.

Defaults live in `config.yaml` under `enrich:` and `triage:`. Both scripts accept
`--date YYYY-MM-DD` (default: today; falls back to the newest file) and `--no-write`.

### M3 — Write the issue

```bash
# Reads triaged/YYYY-MM-DD.json, writes issues/YYYY-MM-DD.json
.venv/bin/python newsy/src/write_issue.py
# Use Friday's triaged picks for Sunday's issue:
.venv/bin/python newsy/src/write_issue.py --date 2027-01-01 --issue-date 2027-01-03
```

Each story in the issue JSON has newspaper copy (`headline`, `summary[]`, `how_to_use`),
social card copy (`card_headline`, `card_highlight` — an exact phrase from the card
headline to colour), source/image metadata, and the issue carries `try_this_week` (3
actions) and `linkedin_post`. `issue_number` auto-increments from existing files and
`next_issue_date` is +7 days. Writer output is checked: every selected story must be
present, in order, and the highlight must appear in the card headline.

Model choice lives in `llm.write_model` (currently `gemini-3.5-flash-lite`, because
`gemini-3.5-flash`/pro return 503/429 on the current key; override with `--model`).

### M4 — Images and credits

```bash
# Downloads each story image into newsy/data/images/<date>/<id>.jpg,
# normalises to JPEG (max 1600px), and adds local_image + image_credit to the issue JSON.
.venv/bin/python newsy/src/images.py --date 2027-01-03
```

Current policy: publisher image, credited `Image: BBC News · Publisher image (all rights
reserved) · source article` and linked to the article (same approach as TLDR-style cards).
To switch to open-licensed images later, replace the lookup in `images.py`; the issue
schema (`local_image`, `image_credit`) and everything downstream stay the same.

### M5 — Build, cards, email, publish

```bash
# Issue bundle (nothing public changes): newspaper + local images + cards + preview
.venv/bin/python newsy/src/build_site.py --date 2027-01-03

# Preview / send the issue email (attach cards, inline newspaper images)
.venv/bin/python newsy/src/send_draft.py --date 2027-01-03 --dry-run
.venv/bin/python newsy/src/send_draft.py --date 2027-01-03

# Publish the issue: latest -> /news/index.html, older -> /news/archive/
.venv/bin/python newsy/src/publish.py --date 2027-01-03
```

- Build bundle: `newsy/out/build/<date>/` (`news/index.html`, `cards/<date>/*.png`, `preview.txt`, `email-preview.html`).
- `cards.py` draws 1080×1080 TLDR-style cards with Montserrat (fonts + OFL in `newsy/assets/fonts/`).
- `publish.py` maintains `newsy/data/published.json`; the newest published date becomes
  `/news/index.html`, every older date is rendered to `/news/archive/<date>.html`, plus
  `/news/archive/index.html`, `/news/assets/<date>/`, `/news/cards/<date>/`. It also appends
  published story URLs to `newsy/data/seen.json`.
- After publishing, `publish.py` **deletes the duplicate local card files** in
  `newsy/out/` (cards, PDF, contact sheet) so they don't linger on the device; the
  published copies stay in `/news/cards/<date>/`. Pass `--keep-cards` to skip cleanup.

### M6 — GitHub Actions

Add repository secrets:

| Secret | Purpose |
| --- | --- |
| `GOOGLE_API_KEY` | Gemini triage + write |
| `EMAIL_TO`, `EMAIL_FROM` | issue recipient / sender |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS` | SMTP sending (Gmail app password works: `smtp.gmail.com`, `587`) |

1. **Newsy weekly** (`.github/workflows/newsy-weekly.yml`) runs every Sunday
   11:00 UTC (or manually): collect → enrich → triage → write → images → build → saves
   issue data to the repo → emails the newspaper issue + card attachments.
   It does **not** touch `/news/`.
2. **Publish Newsy issue** (`.github/workflows/newsy-publish.yml`) is dispatched with the
   issue date. It publishes the issue, moves the previous one to the archive, copies the
   cards, updates `seen.json`, and commits/pushes — GitHub Pages serves the update.

## Locked decisions

- Newsy only for now; no Casey case section.
- Weekly issue dated Sunday; dateline shows issue date and next Sunday.
- Every story: image + credit, source link, what happened, **How you can use it**.
- Tech is a main section: at least two tech stories every issue, featured right after the lead.
- No fixed topic columns and no filler; the page grows/shrinks with the week.
- LLM provider: **Gemini** (`GOOGLE_API_KEY`, rotated; stored in `newsy/.env` locally
  and as a GitHub Actions secret — never committed).
- Low-token design: LLM only for triage and writing. Collection, enrichment,
  images, rendering, checks and scheduling use no model calls.
- Safe publishing: the Sunday job builds and emails the issue; `publish.py` updates `/news/`.
- Outputs: responsive `index.html` for phones/desktop, plus `newsy.pdf` for print/email.
- News section on the site: one-page newspaper per issue. Latest issue at `/news/`;
  previous issues move to `/news/archive/` automatically.
- LinkedIn: TLDR-style story cards (image + bold headline with highlighted phrase + source)
  generated from each issue, plus the `linkedin_post` caption. Different look from the site.

## Layout

```
newsy/
  config.yaml             # feeds, limits, timezone, model names
  requirements.txt
  .env.example            # GOOGLE_API_KEY=
  README.md
  src/
    common.py             # shared paths/config/.env helpers
    collect.py            # M1: RSS -> clean pool (no tokens)
    enrich.py             # M2: pool -> enriched pool (no tokens)
    triage.py             # M2: enriched -> triaged picks (Gemini Flash)
    write_issue.py        # M3: triaged -> issue JSON (Gemini)
    images.py             # M4: download/localise story images + credits
    build_site.py         # M5: issue bundle (newspaper HTML + cards + preview)
    cards.py              # M5: TLDR-style 1080x1080 social cards (Pillow)
    send_draft.py         # M5: email the issue + cards
    publish.py            # M5/M6: publish issue to /news/, archive old ones, update seen
  assets/fonts/           # Montserrat TTFs + OFL licence for cards
  templates/
    newspaper.html.j2     # site-themed newspaper template (Jinja)
    archive.html.j2       # /news/archive/ index page
  data/
    seen.json             # URLs already published (read by collect)
    pool/                 # daily candidate pools: YYYY-MM-DD.json
    enriched/             # pools + article text/image metadata: YYYY-MM-DD.json
    triaged/              # lead + selected stories for the issue: YYYY-MM-DD.json
    issues/               # final issue JSON: YYYY-MM-DD.json
```
