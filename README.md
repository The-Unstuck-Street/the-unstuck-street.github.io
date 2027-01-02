# The Unstuck Street — meet Newsy

**The Unstuck Street** finds where work gets stuck in businesses and builds the fix with
automation, data and AI. **Newsy** is its first agent: a weekly news reporter that reads
the week so you don't have to, writes a one-page newspaper, designs a set of LinkedIn
cards, and emails you the draft for approval before anything goes live.

- **Live site:** [the-unstuck-street.github.io](https://the-unstuck-street.github.io/)
- **Latest issue:** [`/news/`](https://the-unstuck-street.github.io/news/)
- **Archive:** [`/news/archive/`](https://the-unstuck-street.github.io/news/archive/)

> Two more agents are on the way. They are still classified — see **The crew** below.

---

## The crew

| Agent | Status | Role |
| --- | --- | --- |
| **Newsy** — Agent 01 | **Live** | Reporter. Scans feeds, picks the six stories that matter, writes the paper, draws the cards, waits for your nod. |
| **Agent 02** | *Revealing soon* | Classified. |
| **Agent 03** | *Revealing soon* | Classified. |

Newsy introduces itself on the site with a short voice note, and the two unrevealed
teammates sit alongside it as locked cards.

---

## What Newsy does every week

1. **Collect** — pulls RSS from BBC News, The Guardian and TechCrunch, cleans and
   de-duplicates the items, skips anything already published in a previous issue.
2. **Enrich** — downloads each article page and extracts the body text and image
   metadata (no model calls).
3. **Triage** — one Gemini call picks a lead story plus up to five more, keeping only
   stories that actually change how you work. No filler, no topic columns.
4. **Write** — one Gemini call writes the issue: plain headline, what happened,
   **How you can use it**, a "Try this week" list, card copy and the LinkedIn caption.
5. **Images + credits** — localises each story's image (JPEG, max 1600px) with a
   visible publisher credit and link to the source article.
6. **Build** — renders the one-page newspaper HTML and six 1080×1080 TLDR-style
   LinkedIn cards (plus a carousel PDF and post caption) into a draft bundle.
7. **Email for approval** — sends **you** the full newspaper inline with the cards
   attached. Nothing on the site changes yet.
8. **Publish (manual gate)** — only after you approve, the issue becomes
   `/news/index.html`; the previous latest issue moves to `/news/archive/<date>.html`;
   cards are published under `/news/cards/<date>/`; `seen.json` is updated so those
   stories are never reused; duplicate local card files are deleted.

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
    B --> D[send_draft.py<br/>approval email to you]
    D -->|you approve| P[publish.py]
    P --> S[/news/ latest + archive + cards/]
    P --> N[seen.json + published.json]
    B -.-> J[issue JSON + images<br/>committed to repo]
```

**Design principles**

- **Low token use** — exactly two Gemini calls per issue (triage + write); everything
  else is deterministic Python. Model choice lives in `newsy/config.yaml`.
- **Draft first** — the weekly job can never touch `/news/`. Publishing is a separate,
  manual GitHub Actions workflow.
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
    build_site.py             Draft newspaper HTML + cards + preview
    send_draft.py             Emails the draft for approval
    publish.py                Publishes approved issue, archives previous, updates seen
  templates/                  Jinja templates for newspaper + archive
  assets/fonts/               Montserrat + OFL licence (for cards)
  data/                       Issues, images, seen/published manifests, pool
.github/workflows/
  newsy-weekly.yml            Sunday 08:00 UTC: build draft + email you
  newsy-publish.yml           Manual approval: publish a chosen issue date
```

Detailed pipeline notes and commands live in [`newsy/README.md`](newsy/README.md).

---

## Automation (GitHub Actions)

| Workflow | Trigger | What it does |
| --- | --- | --- |
| **Newsy weekly draft** | Sunday 08:00 UTC (or manual) | collect → enrich → triage → write → images → build → commit draft data → email you the draft + cards. Never touches `/news/`. |
| **Publish Newsy issue** | Manual (`workflow_dispatch`, takes the issue date) | publishes the approved issue to `/news/`, archives the previous one, updates `seen.json`, commits and pushes. |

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
.venv/bin/python newsy/src/send_draft.py          # sends the approval email

# Publish only after approval
.venv/bin/python newsy/src/publish.py --date 2027-01-03
```

Built with Python, Jinja2, Pillow, Gemini and GitHub Pages. No agent framework.
