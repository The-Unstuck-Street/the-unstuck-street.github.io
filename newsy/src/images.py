#!/usr/bin/env python3
"""Newsy - images.py (Milestone 4, no model calls).

For every story in an issue JSON:
  - downloads the publisher's article image (og:image captured during enrich)
  - normalises it to a reasonable-size JPEG under newsy/data/images/<issue-date>/
  - records local_image + structured image_credit on the story

Credit policy: publisher image, credited to the publisher and linked to the
source article (same as TLDR-style cards). Swap in an open-licence search here
later if wanted; the issue schema (local_image + image_credit) stays the same.

Usage:
    python3 newsy/src/images.py
    python3 newsy/src/images.py --date 2027-01-03 --force
"""
from __future__ import annotations

import argparse
import io
import ssl
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import certifi
from PIL import Image

from common import (
    DATA_DIR,
    DEFAULT_CONFIG,
    NEWSY_DIR,
    load_config,
    log,
    read_json,
    resolve_input,
    show_path,
    write_json,
)

SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
USER_AGENT = "Mozilla/5.0 (compatible; Newsy/0.4; +https://the-unstuck-street.github.io)"
MAX_WIDTH = 1600
JPEG_QUALITY = 86


def publisher_name(source: str) -> str:
    """Turn a feed name like 'BBC Business' into the image credit name."""
    s = (source or "").strip()
    low = s.lower()
    if low.startswith("bbc"):
        return "BBC News"
    if "guardian" in low:
        return "The Guardian"
    if low.startswith("techcrunch"):
        return "TechCrunch"
    return s or "Source"


def download_bytes(url: str, timeout: int) -> tuple[bytes | None, str | None]:
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/*,*/*;q=0.5"})
    try:
        with urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
            return resp.read(8_000_000), None
    except HTTPError as exc:
        return None, f"HTTP {exc.code}"
    except (URLError, TimeoutError, OSError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def save_jpeg(data: bytes, dest: Path) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as im:
        im.load()
        if im.mode in ("RGBA", "LA", "P"):
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        if im.width > MAX_WIDTH:
            height = round(im.height * MAX_WIDTH / im.width)
            im = im.resize((MAX_WIDTH, height), Image.LANCZOS)
        dest.parent.mkdir(parents=True, exist_ok=True)
        im.save(dest, "JPEG", quality=JPEG_QUALITY, optimize=True)
        return im.size


def process_story(story: dict, issue_date: str, out_dir: Path, timeout: int, force: bool) -> tuple[dict, str]:
    """Download and normalise one story's image. Mutates a copy of story."""
    story = dict(story)
    credit = story.get("image_credit") or {}
    publisher = credit.get("source") or publisher_name(story.get("source", ""))
    dest = out_dir / issue_date / f"{story['id']}.jpg"
    rel = dest.relative_to(NEWSY_DIR).as_posix()

    if dest.exists() and not force and story.get("local_image"):
        story["image_credit"] = {
            **credit,
            "source": publisher,
            "license": credit.get("license") or "Publisher image (all rights reserved)",
            "page_url": story.get("url", ""),
        }
        return story, "cached"

    url = story.get("image_url") or ""
    error = None
    size = None
    if url:
        data, error = download_bytes(url, timeout)
        if data:
            try:
                size = save_jpeg(data, dest)
            except Exception as exc:  # corrupt/non-image payload
                error = f"bad image: {exc}"
                dest.unlink(missing_ok=True)
    else:
        error = "no image_url"

    if size:
        story["local_image"] = rel
        story["image_width"], story["image_height"] = size
        story["image_credit"] = {
            "source": publisher,
            "license": "Publisher image (all rights reserved)",
            "page_url": story.get("url", ""),
            "note": "Image from the publisher's article preview",
        }
        return story, "ok"
    story["local_image"] = None
    story["image_credit"] = {
        "source": publisher,
        "license": "Publisher image (all rights reserved)",
        "page_url": story.get("url", ""),
        "note": f"image unavailable ({error})",
    }
    return story, f"failed: {error}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Newsy: download story images and attach credits.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--date", default=None, help="issue date YYYY-MM-DD (default: today or newest)")
    parser.add_argument("--issue", type=Path, default=None, help="explicit issue JSON path")
    parser.add_argument("--out-dir", type=Path, default=DATA_DIR / "images")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--timeout", type=int, default=25)
    parser.add_argument("--force", action="store_true", help="re-download even if cached")
    parser.add_argument("--no-write", action="store_true", help="download files but do not update issue JSON")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    issue_path = args.issue or resolve_input(args.date, DATA_DIR / "issues", config, "issue")
    issue = read_json(issue_path)
    issue_date = issue.get("issue_date") or issue_path.stem

    all_stories = [issue["lead"], *issue.get("stories", [])]
    results: dict[str, dict] = {}
    statuses: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {
            pool.submit(process_story, story, issue_date, args.out_dir, args.timeout, args.force): story["id"]
            for story in all_stories
        }
        for future in as_completed(futures):
            sid = futures[future]
            updated, status = future.result()
            results[sid] = updated
            statuses[sid] = status
            log(f"image {story_status_label(status)} {sid}")

    ordered = [results[s["id"]] for s in all_stories]
    issue["lead"] = ordered[0]
    issue["stories"] = ordered[1:]
    issue["images_updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

    ok = sum(1 for s in statuses.values() if s in ("ok", "cached"))
    failed = len(statuses) - ok
    print(f"Images for issue {issue.get('issue_number', '?')} ({issue_date}): {ok} ready, {failed} failed")
    for story in ordered:
        mark = "OK " if story.get("local_image") else "-- "
        print(f"  {mark}[{story.get('image_credit', {}).get('source')}] {story['id']}  {story.get('local_image') or 'no image'}")

    if not args.no_write:
        write_json(issue_path, issue)
        print(f"Updated {show_path(issue_path)}")
    return 0


def story_status_label(status: str) -> str:
    return {"ok": "downloaded", "cached": "cached   ", "failed": "FAILED   "}.get(status, status)


if __name__ == "__main__":
    raise SystemExit(main())
