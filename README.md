# The Unstuck Street — meet Newsy

**The Unstuck Street** finds where work gets stuck in businesses and builds the fix with
automation, data and AI. **Newsy** is its first agent: a weekly news reporter that reads
the week so you don't have to, writes a one-page newspaper, designs a set of LinkedIn
cards, and publishes a fresh issue to the site every Sunday. Tech is a main section —
every issue carries at least two tech stories.

- **Live site:** [the-unstuck-street.github.io](https://the-unstuck-street.github.io/)
- **Latest issue:** [`/news/`](https://the-unstuck-street.github.io/news/)
- **Archive:** [`/news/archive/`](https://the-unstuck-street.github.io/news/archive/)

> **Next drop: Sunday 10 January 2027** — the next Newsy issue, Case 001, and the reveal of
> two more agents, all on the same day. They are still classified — see **The crew** below.

---

## The crew

| Agent | Status | Role |
| --- | --- | --- |
| **Newsy** — Agent 01 | **Live** | Reporter. Scans feeds, picks the six stories that matter (at least two tech), writes the paper, draws the cards, publishes the issue. |
| **Agent 02** | *Revealed Sunday 10 Jan* | Classified. |
| **Agent 03** | *Revealed Sunday 10 Jan* | Classified. |

Newsy introduces itself on the site with a short voice note, and the two unrevealed
teammates sit alongside it as locked cards.

---

## What Newsy does every week

1. **Collect** — pulls RSS from BBC News, The Guardian and TechCrunch, cleans and
   de-duplicates the items, skips anything already published in a previous issue.
2. **Enrich** — downloads each article page and extracts the body text and image
   metadata (no model calls).
3. **Triage** — one Gemini call picks a lead story plus up to five more, keeping only
   stories that actually change how you work. Tech is a main section: every issue is
   guaranteed at least two tech stories, featured right after the lead. No filler.
4. **Write** — one Gemini call writes the issue: plain headline, what happened,
   **How you can use it**, a "Try this week" list, card copy and the LinkedIn caption.
5. **Images + credits** — localises each story's image (JPEG, max 1600px) with a
   visible publisher credit and link to the source article.
6. **Build** — renders the one-page newspaper HTML and six 1080×1080 TLDR-style
   LinkedIn cards (plus a carousel PDF and post caption) into an issue bundle.
7. **Publish** — puts the new issue live at `/news/index.html`; the previous latest
   issue moves to `/news/archive/<date>.html`; cards are published under
   `/news/cards/<date>/`; `seen.json` is updated so those stories are never reused;
   duplicate local card files are deleted.

---

## Architecture

![Newsy architecture diagram](assets/newsy-architecture.svg)

```mermaid
flowchart LR
    RSS[RSS feeds<br/>BBC · Guardian · TechCrunch] --> C[collect.py<br/>pool + dedupe]
    C --> E[enrich.py<br/>article text + metadata]
    E --> T[triage.py<br/>1 Gemini call]
    T --> W[write_issue.py<br/>1 Gemini call]
    W --> I[images.py<br/>photos + credits]
    I --> B[build_site.py + cards.py<br/>newspaper HTML + cards]
    B --> D[send_draft.py<br/>issue email]
    D --> P[publish.py]
    P --> S[/news/ latest + archive + cards/]
    P --> N[seen.json + published.json]
    B -.-> J[issue JSON + images<br/>committed to repo]
```

**Design principles**

- **Low token use** — exactly two Gemini calls per issue (triage + write); everything
  else is deterministic Python. Model choice lives in `newsy/config.yaml`.
- **Tech is a main section** — `triage.py` prompts for tech on every run and enforces
  `min_tech_stories: 2` even if the model returns fewer.
- **Safe publishing** — the weekly job builds the bundle; only `publish.py` updates
  `/news/` and archives the previous issue.
- **No secrets in the repo** — API keys and SMTP credentials live in `newsy/.env`
  locally (gitignored) and in GitHub Actions secrets remotely.
- **One source of truth** — each issue is a JSON file in `newsy/data/issues/`; the
  newspaper, archive page, cards, email and LinkedIn caption are all built from it.

---

## Repository layout

```
index.html                    The Unstuck Street landing page (+ Newsy section)
assets/                       Newsy avatar, teaser agents, architecture diagram, voice note
news/                         Published site: latest issue, archive/, cards/, assets/
newsy/
  config.yaml                 Feeds, window, model choices, limits
  src/
    common.py                 Shared config, .env, JSON and Gemini helpers
    collect.py                RSS → pool (no tokens)
    enrich.py                 Article text + image metadata (no tokens)
    triage.py                 Picks lead + 5 stories (1 Gemini call)
    write_issue.py            Writes issue JSON (1 Gemini call)
    images.py                 Downloads/localises images + credits
    cards.py                  Renders 1080×1080 LinkedIn cards (Pillow)
    build_site.py             Builds newspaper HTML + cards + preview bundle
    send_draft.py             Builds/sends the issue email with cards attached
    publish.py                Publishes issue, archives previous, updates seen
  templates/                  Jinja templates for newspaper + archive
  assets/fonts/               Montserrat + OFL licence (for cards)
  data/                       Issues, images, seen/published manifests, pool
.github/workflows/
  newsy-weekly.yml            Sunday 08:00 UTC: collect → build → email the issue
  newsy-publish.yml           Publish a chosen issue date to /news/
```

Detailed pipeline notes and commands live in [`newsy/README.md`](newsy/README.md).

---

## Automation (GitHub Actions)

| Workflow | Trigger | What it does |
| --- | --- | --- |
| **Newsy weekly** | Sunday 08:00 UTC (or manual) | collect → enrich → triage → write → images → build → commit issue data → email the issue + cards. Never touches `/news/`. |
| **Publish Newsy issue** | Manual (`workflow_dispatch`, takes the issue date) | publishes the issue to `/news/`, archives the previous one, updates `seen.json`, commits and pushes. |

Required repository secrets: `GOOGLE_API_KEY`, `SMTP_HOST`, `SMTP_PORT`,
`SMTP_USER`, `SMTP_PASS`, `EMAIL_TO`, `EMAIL_FROM`.

---

## Local development

```bash
python3 -m venv .venv
.venv/bin/pip install -r newsy/requirements.txt

# Full weekly pipeline (needs GOOGLE_API_KEY in newsy/.env)
.venv/bin/python newsy/src/collect.py
.venv/bin/python newsy/src/enrich.py
.venv/bin/python newsy/src/triage.py
.venv/bin/python newsy/src/write_issue.py
.venv/bin/python newsy/src/images.py
.venv/bin/python newsy/src/build_site.py
.venv/bin/python newsy/src/send_draft.py --dry-run
.venv/bin/python newsy/src/send_draft.py          # emails the issue copy

# Publish the issue to /news/
.venv/bin/python newsy/src/publish.py --date 2027-01-03
```

Built with Python, Jinja2, Pillow, Gemini and GitHub Pages. No agent framework.
