# Newsy

Weekly news newspaper for **The Unstuck Street**. It collects news candidates,
picks the most useful stories, writes a short issue, and renders it in the site's
theme. Python + GitHub Actions; no agent framework.

## Status

- **M0 — Scaffold:** done (this folder, config, requirements, template).
- **M1 — Collect:** done (`src/collect.py`, no tokens).
- M2 — Triage + enrich (Gemini Flash, small call) — next.
- M3 — Write issue JSON (stronger Gemini model).
- M4 — Open-licensed images + credits.
- M5 — Render responsive HTML, review-first publish.
- M6 — GitHub Actions workflows + run report.

## Quickstart (M1)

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

## Locked decisions

- Newsy only for now; no Casey case section.
- Weekly issue dated Sunday; dateline shows issue date and next Sunday.
- Every story: image + credit, source link, what happened, **How you can use it**.
- No fixed topic columns and no filler; the page grows/shrinks with the week.
- LLM provider: **Gemini** (`GOOGLE_API_KEY`, rotated; stored in `newsy/.env` locally
  and as a GitHub Actions secret — never committed).
- Low-token design: LLM only for triage and writing. Collection, enrichment,
  images, rendering, checks and scheduling use no model calls.
- Draft-first: the Sunday job produces a draft for review before publishing to `/news/`.
- Outputs: responsive `index.html` for phones/desktop, plus `newsy.pdf` for print/email.

## Layout

```
newsy/
  config.yaml             # feeds, limits, timezone, model names
  requirements.txt
  .env.example            # GOOGLE_API_KEY=
  README.md
  src/
    collect.py            # M1: RSS -> clean pool (no tokens)
  templates/
    newspaper.html.j2     # site-themed newspaper template (Jinja wiring in M5)
  data/
    seen.json             # URLs already published (read by collect)
    pool/                 # daily candidate pools: YYYY-MM-DD.json
    issues/               # final issue JSON: YYYY-MM-DD.json
```
