#!/usr/bin/env python3
"""Newsy - build_site.py (Milestone 5, no model calls).

Builds an issue bundle from newsy/data/issues/YYYY-MM-DD.json:

    newsy/out/build/<issue-date>/
      news/index.html              # one-page newspaper, ready to preview/publish
      news/assets/<date>/*.jpg     # localised story images
      cards/<date>/NN-<id>.png     # TLDR-style 1080x1080 LinkedIn cards
      issue.json                   # copy of the issue data
      preview.txt                  # quick text summary for email/CLI

Nothing here touches the public /news/ site. publish.py handles that.

Usage:
    python3 newsy/src/build_site.py --date 2027-01-03
    python3 newsy/src/build_site.py --date 2027-01-03 --out-dir newsy/out/build/2027-01-03
"""
from __future__ import annotations

import argparse
import math
import shutil
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse

from jinja2 import Environment, FileSystemLoader, select_autoescape

from common import (
    DEFAULT_CONFIG,
    NEWSY_DIR,
    load_config,
    log,
    read_json,
    resolve_input,
    show_path,
)
from cards import make_card
from images import publisher_name

TEMPLATE_DIR = NEWSY_DIR / "templates"


def parse_date(iso: str) -> date | None:
    try:
        return date.fromisoformat(str(iso)[:10])
    except (TypeError, ValueError):
        return None


def long_date(iso: str) -> str:
    d = parse_date(iso)
    if not d:
        return str(iso or "")
    return f"{d.strftime('%A')}, {d.day} {d.strftime('%B %Y')}"


def story_date(iso: str | None) -> str:
    d = parse_date(iso or "")
    if not d:
        return ""
    return f"{d.day} {d.strftime('%b %Y')}"


def safe_url(value: object) -> str:
    """Only allow absolute http(s) URLs in generated links (blocks javascript:, data:, etc.)."""
    try:
        parsed = urlparse(str(value or "").strip())
    except ValueError:
        return ""
    if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
        return parsed.geturl()
    return ""


def make_env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(["html", "htm", "xml", "j2"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["longdate"] = long_date
    env.filters["storydate"] = story_date
    env.filters["safe_url"] = safe_url
    return env


def prepare_stories(issue: dict) -> list[dict]:
    raw_stories = [issue["lead"], *issue.get("stories", [])]
    prepared = []
    for story in raw_stories:
        story = dict(story)
        credit = story.get("image_credit") or {}
        credit_source = credit.get("source") or publisher_name(story.get("source", ""))
        credit_license = credit.get("license") or "Publisher image (all rights reserved)"
        local = story.get("local_image")
        has_image = bool(local and (NEWSY_DIR / local).exists())
        story["credit_source"] = credit_source
        story["credit_license"] = credit_license
        story["has_image"] = has_image
        kicker = credit_source
        when = story_date(story.get("published"))
        if when:
            kicker += f" · {when}"
        story["kicker"] = kicker
        prepared.append(story)
    return prepared


def estimate_read_time(stories: list[dict], try_this: list[str]) -> int:
    words = 0
    for s in stories:
        words += len(str(s.get("headline", "")).split())
        words += sum(len(str(p).split()) for p in s.get("summary", []))
        words += len(str(s.get("how_to_use", "")).split())
    words += sum(len(str(t).split()) for t in try_this)
    return max(1, math.ceil(words / 200))


def render_issue(env: Environment, issue: dict, dest: Path, *, asset_prefix: str,
                 archive_href: str, home_href: str) -> None:
    stories = prepare_stories(issue)
    try_this = list(issue.get("try_this_week") or [])
    html = env.get_template("newspaper.html.j2").render(
        issue=issue,
        stories=stories,
        try_this_week=try_this,
        read_time=estimate_read_time(stories, try_this),
        issue_date_long=long_date(issue["issue_date"]),
        next_issue_long=long_date(issue.get("next_issue_date", "")),
        asset_prefix=asset_prefix,
        archive_href=archive_href,
        home_href=home_href,
        meta_description=(
            f"Newsy Issue {int(issue.get('issue_number', 1)):03d} — the week, made useful. "
            f"Lead: {stories[0]['headline']}"
        ),
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(html, encoding="utf-8")


def ensure_images(issue_path: Path, issue: dict) -> dict:
    """Download any missing local images (so the build is self-contained)."""
    stories = [issue["lead"], *issue.get("stories", [])]
    missing = [
        s for s in stories
        if not (s.get("local_image") and (NEWSY_DIR / s["local_image"]).exists())
    ]
    if not missing:
        return issue
    log(f"note: {len(missing)} story image(s) missing locally; running images.py")
    import images
    images.main(["--issue", str(issue_path)])
    return read_json(issue_path)


def copy_issue_images(stories: list[dict], issue_date: str, news_root: Path) -> int:
    copied = 0
    dest_dir = news_root / "assets" / issue_date
    for story in stories:
        local = story.get("local_image")
        if not local:
            continue
        src = NEWSY_DIR / local
        if not src.exists():
            continue
        dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest_dir / f"{story['id']}.jpg")
        copied += 1
    return copied


def write_preview(issue: dict, cards: list[Path], preview_path: Path) -> None:
    stories = [issue["lead"], *issue.get("stories", [])]
    lines = [
        f"NEWSY — Issue {int(issue['issue_number']):03d} — {long_date(issue['issue_date'])}",
        f"Next issue: {long_date(issue.get('next_issue_date', ''))}",
        "",
        "STORIES",
    ]
    for n, s in enumerate(stories, 1):
        lines.append(f"{n}. [{s.get('source', '')}] {s.get('headline', '')}")
        lines.append(f"   How you can use it: {s.get('how_to_use', '')}")
    lines += ["", "TRY THIS WEEK"]
    for t in issue.get("try_this_week", []):
        lines.append(f"- {t}")
    lines += ["", "LINKEDIN POST", issue.get("linkedin_post", ""), "", "CARDS"]
    for card in cards:
        lines.append(f"- {show_path(card)}")
    preview_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_draft(issue_path: Path, out_dir: Path, config: dict | None = None) -> Path:
    issue = read_json(issue_path)
    issue = ensure_images(issue_path, issue)
    issue_date = issue["issue_date"]

    if out_dir.exists():
        shutil.rmtree(out_dir)
    news_root = out_dir / "news"
    news_root.mkdir(parents=True, exist_ok=True)

    stories = [issue["lead"], *issue.get("stories", [])]
    copied = copy_issue_images(stories, issue_date, news_root)

    env = make_env()
    render_issue(
        env, issue, news_root / "index.html",
        asset_prefix="", archive_href="archive/index.html", home_href="../",
    )

    cards_dir = out_dir / "cards" / issue_date
    cards = []
    for n, story in enumerate(stories, 1):
        card_path = cards_dir / f"{n:02d}-{story['id']}.png"
        make_card(story, n, issue, card_path)
        cards.append(card_path)

    # LinkedIn carousel PDF (upload as a document post) + post caption.
    if cards:
        from PIL import Image as PILImage
        opened = [PILImage.open(p).convert("RGB") for p in cards]
        opened[0].save(cards_dir / "newsy-cards.pdf", save_all=True,
                       append_images=opened[1:], resolution=72)
    (out_dir / "linkedin-post.txt").write_text(issue.get("linkedin_post", "") + "\n", encoding="utf-8")

    shutil.copy2(issue_path, out_dir / "issue.json")
    write_preview(issue, cards, out_dir / "preview.txt")
    log(f"built draft: {copied} image(s), {len(cards)} card(s) -> {show_path(out_dir)}")
    return out_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Newsy: build the draft site bundle (newspaper + cards).")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--date", default=None, help="issue date YYYY-MM-DD (default: today or newest)")
    parser.add_argument("--issue", type=Path, default=None, help="explicit issue JSON path")
    parser.add_argument("--out-dir", type=Path, default=None, help="default: newsy/out/build/<issue-date>")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    issue_path = args.issue or resolve_input(args.date, NEWSY_DIR / "data" / "issues", config, "issue")
    issue = read_json(issue_path)
    issue_date = issue["issue_date"]
    out_dir = args.out_dir or (NEWSY_DIR / "out" / "build" / issue_date)
    build_draft(issue_path, out_dir, config)

    issue = read_json(issue_path)
    stories = [issue["lead"], *issue.get("stories", [])]
    print(f"Newsy draft — Issue {int(issue['issue_number']):03d} — {long_date(issue_date)}")
    for n, s in enumerate(stories, 1):
        role = "LEAD" if n == 1 else f"  {n}."
        print(f"{role} {s['headline']}")
    print()
    for rel in ("news/index.html", "preview.txt", f"cards/{issue_date}"):
        print(f"  {show_path(out_dir / rel)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
