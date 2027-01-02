#!/usr/bin/env python3
"""Newsy - publish.py (Milestone 5/6, no model calls).

Publishes an APPROVED issue to the static site:
  - /news/index.html                  latest issue (newspaper)
  - /news/archive/<date>.html         previous issues (newspaper, full page)
  - /news/archive/index.html          archive list, newest first
  - /news/assets/<date>/*.jpg         story images for every published issue
  - /news/cards/<date>/NN-*.png       LinkedIn cards for easy download
  - newsy/data/published.json         manifest of published issue dates
  - newsy/data/seen.json              story URLs appended so collect.py skips them

Run ONLY after the draft email has been approved.

Usage:
    python3 newsy/src/publish.py --date 2027-01-03
"""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from common import (
    DATA_DIR,
    DEFAULT_CONFIG,
    NEWSY_DIR,
    load_config,
    log,
    read_json,
    show_path,
    write_json,
)
from build_site import (
    copy_issue_images,
    ensure_images,
    long_date,
    make_env,
    render_issue,
)
from cards import make_card
from collect import canonical_url

REPO_ROOT = NEWSY_DIR.parent
SITE_DIR = REPO_ROOT / "news"
MANIFEST_PATH = DATA_DIR / "published.json"
SEEN_PATH = DATA_DIR / "seen.json"
ISSUES_DIR = DATA_DIR / "issues"


def load_manifest() -> list[dict]:
    if not MANIFEST_PATH.exists():
        return []
    try:
        data = read_json(MANIFEST_PATH)
    except SystemExit:
        return []
    entries = data.get("issues", []) if isinstance(data, dict) else []
    cleaned = []
    for e in entries:
        if isinstance(e, dict) and e.get("date"):
            cleaned.append({"date": str(e["date"]), "issue_number": int(e.get("issue_number") or 0)})
    return cleaned


def save_manifest(entries: list[dict]) -> None:
    entries = sorted(entries, key=lambda e: e["date"], reverse=True)
    write_json(MANIFEST_PATH, {"issues": entries})


def add_seen_urls(issue: dict) -> int:
    seen = {"urls": []}
    if SEEN_PATH.exists():
        try:
            raw = read_json(SEEN_PATH)
            if isinstance(raw, dict):
                seen["urls"] = list(raw.get("urls", []))
            elif isinstance(raw, list):
                seen["urls"] = list(raw)
        except SystemExit:
            pass
    existing = {canonical_url(u) for u in seen["urls"] if isinstance(u, str)}
    added = 0
    for story in [issue["lead"], *issue.get("stories", [])]:
        url = canonical_url(story.get("url", ""))
        if url and url not in existing:
            seen["urls"].append(url)
            existing.add(url)
            added += 1
    seen["urls"] = sorted(set(seen["urls"]))
    write_json(SEEN_PATH, seen)
    return added


def cleanup_local_cards(issue_date: str) -> list[str]:
    """Remove local card copies once they are safely published under /news/cards/.

    Keeps the published copies in the site folder (news/cards/<date>/), deletes the
    duplicate local build/output card files so they do not linger on this device.
    """
    removed = []
    targets = [
        NEWSY_DIR / "out" / "cards" / issue_date,                # standalone cards.py output
        NEWSY_DIR / "out" / "build" / issue_date / "cards",      # draft bundle cards + pdf
    ]
    for target in targets:
        if not target.exists():
            continue
        for path in sorted(target.rglob("*")):
            if path.is_file():
                removed.append(show_path(path))
                path.unlink()
        # Remove now-empty directories bottom-up, including the target itself.
        for directory in sorted([p for p in target.rglob("*") if p.is_dir()], reverse=True):
            try:
                directory.rmdir()
            except OSError:
                pass
        try:
            target.rmdir()
        except OSError:
            pass
    return removed


def publish(date: str, site_dir: Path = SITE_DIR, keep_local_cards: bool = False) -> int:
    issue_path = ISSUES_DIR / f"{date}.json"
    if not issue_path.exists():
        raise SystemExit(f"error: issue not found: {issue_path}")
    issue = ensure_images(issue_path, read_json(issue_path))

    manifest = load_manifest()
    if not any(e["date"] == date for e in manifest):
        manifest.append({"date": date, "issue_number": int(issue.get("issue_number") or 0)})
    manifest.sort(key=lambda e: e["date"], reverse=True)

    env = make_env()
    site_dir.mkdir(parents=True, exist_ok=True)
    archive_dir = site_dir / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)

    archive_entries = []
    for idx, entry in enumerate(manifest):
        d = entry["date"]
        path = ISSUES_DIR / f"{d}.json"
        if not path.exists():
            log(f"warning: published issue {d} has no issue JSON; skipping")
            continue
        issue_d = ensure_images(path, read_json(path))
        stories = [issue_d["lead"], *issue_d.get("stories", [])]
        copy_issue_images(stories, d, site_dir)
        is_latest = idx == 0
        if is_latest:
            render_issue(
                env, issue_d, site_dir / "index.html",
                asset_prefix="", archive_href="archive/index.html", home_href="../",
            )
        else:
            render_issue(
                env, issue_d, archive_dir / f"{d}.html",
                asset_prefix="../", archive_href="index.html", home_href="../../",
            )
        archive_entries.append({
            "date": d,
            "issue_number": int(issue_d.get("issue_number") or 0),
            "lead_headline": issue_d["lead"].get("headline", ""),
            "issue_date_long": long_date(d),
            "href": "../index.html" if is_latest else f"{d}.html",
            "is_latest": is_latest,
        })

    archive_html = env.get_template("archive.html.j2").render(
        issues=archive_entries,
        home_href="../../",
        latest_href="../index.html",
    )
    (archive_dir / "index.html").write_text(archive_html, encoding="utf-8")

    # Cards for the newly published issue.
    stories = [issue["lead"], *issue.get("stories", [])]
    cards_out = site_dir / "cards" / date
    if cards_out.exists():
        shutil.rmtree(cards_out)
    cards_out.mkdir(parents=True, exist_ok=True)
    card_paths = []
    for n, story in enumerate(stories, 1):
        card_path = cards_out / f"{n:02d}-{story['id']}.png"
        make_card(story, n, issue, card_path)
        card_paths.append(card_path)
    if card_paths:
        from PIL import Image as PILImage
        opened = [PILImage.open(p).convert("RGB") for p in card_paths]
        opened[0].save(cards_out / "newsy-cards.pdf", save_all=True,
                       append_images=opened[1:], resolution=72)

    added = add_seen_urls(issue)
    save_manifest(manifest)

    print(f"Published Issue {int(issue.get('issue_number') or 0):03d} ({date}) to {show_path(site_dir)}")
    print(f"  latest page : {show_path(site_dir / 'index.html')}")
    print(f"  archive     : {show_path(archive_dir / 'index.html')} ({len(archive_entries)} issue(s))")
    print(f"  cards       : {show_path(cards_out)} ({len(stories)} card(s))")
    print(f"  seen.json   : +{added} URL(s)")

    if not keep_local_cards:
        removed = cleanup_local_cards(date)
        if removed:
            print(f"  local card copies deleted: {len(removed)} file(s) (site copies kept in {show_path(cards_out)})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Newsy: publish an approved issue to /news/ and archive older ones.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--date", required=True, help="issue date YYYY-MM-DD to publish")
    parser.add_argument("--site-dir", type=Path, default=SITE_DIR, help="public news directory (default: repo/news)")
    parser.add_argument("--keep-cards", action="store_true",
                        help="keep local card copies in newsy/out after publishing (default: delete them)")
    args = parser.parse_args(argv)
    load_config(args.config)
    return publish(args.date, args.site_dir, keep_local_cards=args.keep_cards)


if __name__ == "__main__":
    raise SystemExit(main())
