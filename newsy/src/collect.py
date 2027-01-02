#!/usr/bin/env python3
"""Newsy - collect.py (Milestone 1).

Fetches the RSS feeds in newsy/config.yaml, normalises each item, drops
already-seen URLs and near-duplicate headlines, keeps only items from the
last N days, and writes a clean candidate pool:

    newsy/data/pool/YYYY-MM-DD.json

It also prints a readable headline list. No LLM calls, no API keys needed.

Usage:
    python3 newsy/src/collect.py
    python3 newsy/src/collect.py --date 2027-01-04
    python3 newsy/src/collect.py --config newsy/config.yaml --out-dir newsy/data/pool
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import ssl
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import certifi
import feedparser
import yaml

SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())

SRC_DIR = Path(__file__).resolve().parent
NEWSY_DIR = SRC_DIR.parent
DEFAULT_CONFIG = NEWSY_DIR / "config.yaml"
SEEN_PATH = NEWSY_DIR / "data" / "seen.json"
REJECTED_PATH = NEWSY_DIR / "data" / "rejected.json"

USER_AGENT = "Newsy/0.1 (+https://the-unstuck-street.github.io)"
SUMMARY_CHARS = 320
NEAR_DUP_THRESHOLD = 0.88

# Query parameters that never change which article a URL points to.
TRACKING_PARAMS = {
    "fbclid", "gclid", "dclid", "msclkid", "igshid", "mc_cid", "mc_eid",
    "ref", "ref_src", "ref_url", "cmpid", "CMP", "guccounter", "guce_referrer",
    "guce_referrer_sig", "spm", "at_medium", "at_campaign", "at_custom1",
    "at_custom2", "at_custom3", "at_custom4", "ocid", "smid", "smtyp",
}
TITLE_SUFFIX_SPLIT = re.compile(r"\s+(?:\||-|–|—)\s+")
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def canonical_url(url: str) -> str:
    """Normalise a URL so the same article from two feeds matches."""
    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url)
    netloc = parts.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    scheme = (parts.scheme or "https").lower()
    path = parts.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS
        and not k.lower().startswith("utm_")
    ]
    return urlunsplit((scheme, netloc, path, urlencode(query, doseq=True), ""))


def clean_text(raw: str) -> str:
    """Strip HTML tags/entities and collapse whitespace."""
    if not raw:
        return ""
    text = TAG_RE.sub("", raw)
    text = html.unescape(text)
    return WS_RE.sub(" ", text).strip()


def truncate(text: str, limit: int = SUMMARY_CHARS) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(",.;:—-")
    return cut + "…"


def normalize_title(title: str) -> str:
    """Lowercase, strip accents/punctuation, collapse spaces."""
    text = unicodedata.normalize("NFKD", title or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return WS_RE.sub(" ", text).strip()


def title_key(title: str) -> str:
    """Title with a trailing source label removed ("Story - BBC News")."""
    text = WS_RE.sub(" ", (title or "").strip())
    parts = TITLE_SUFFIX_SPLIT.split(text)
    if len(parts) > 1 and len(parts[-1]) <= 28:
        text = WS_RE.sub(" ", " ".join(parts[:-1]))
    return normalize_title(text)


def is_near_duplicate(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if SequenceMatcher(None, a, b).ratio() >= NEAR_DUP_THRESHOLD:
        return True
    # Also compare with source suffixes stripped.
    ka, kb = title_key(a), title_key(b)
    return ka == kb or SequenceMatcher(None, ka, kb).ratio() >= NEAR_DUP_THRESHOLD


def item_id(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]


def parse_published(entry) -> datetime | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed = entry.get(key)
        if parsed:
            try:
                return datetime(*parsed[:6], tzinfo=timezone.utc)
            except (TypeError, ValueError):
                continue
    return None


def load_seen(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log(f"warning: could not read {path}: {exc}")
        return set()
    urls = data.get("urls", []) if isinstance(data, dict) else data
    return {canonical_url(u) for u in urls if isinstance(u, str) and u.strip()}


def load_rejected(path: Path) -> set[str]:
    """URLs the reader said No to. Excluded like seen URLs until the story passes."""
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log(f"warning: could not read {path}: {exc}")
        return set()
    urls = data.get("urls", []) if isinstance(data, dict) else data
    return {canonical_url(u) for u in urls if isinstance(u, str) and u.strip()}


# --------------------------------------------------------------------------
# Fetch + normalise
# --------------------------------------------------------------------------

def fetch_feed(name: str, url: str, timeout: int) -> tuple[list, str | None]:
    """Return (entries, error). Raises nothing for per-feed failures."""
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5"})
    try:
        with urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
            body = resp.read()
    except Exception as exc:  # network/HTTP errors are reported, never fatal per feed
        return [], f"{type(exc).__name__}: {exc}"
    parsed = feedparser.parse(body)
    entries = list(parsed.entries or [])
    if not entries and getattr(parsed, "bozo", False):
        return [], f"unparseable feed: {parsed.bozo_exception}"
    return entries, None


def build_item(entry, feed_name: str) -> dict | None:
    url = canonical_url(entry.get("link") or "")
    title = clean_text(entry.get("title") or "")
    if not url or not title:
        return None
    published = parse_published(entry)
    summary_raw = entry.get("summary") or ""
    if not summary_raw and entry.get("content"):
        summary_raw = entry["content"][0].get("value", "")
    source = clean_text((entry.get("source") or {}).get("title") or "") if isinstance(entry.get("source"), dict) else ""
    return {
        "id": item_id(url),
        "title": title,
        "url": url,
        "source": source or feed_name,
        "feed": feed_name,
        "published": published.isoformat() if published else None,
        "summary": truncate(clean_text(summary_raw)),
    }


def collect(config: dict, seen: set[str], now: datetime, max_pool: int | None = None) -> dict:
    window_days = int(config.get("window_days", 7))
    max_per_feed = int(config.get("max_per_feed", 40))
    pool_cap = int(max_pool if max_pool is not None else config.get("max_pool", 80))
    timeout = int(config.get("request_timeout_seconds", 20))
    cutoff = now - timedelta(days=window_days)

    feeds = config.get("feeds") or []
    if not feeds:
        raise SystemExit("config error: no feeds defined in config.yaml")

    report = {"generated_at": now.isoformat(timespec="seconds"), "window_days": window_days, "feeds": []}
    candidates: list[dict] = []

    for feed in feeds:
        name = feed.get("name") or feed.get("url", "feed")
        url = feed.get("url", "")
        entries, error = fetch_feed(name, url, timeout)
        kept = 0
        if error is None:
            per_feed = 0
            for entry in entries:
                if per_feed >= max_per_feed:
                    break
                item = build_item(entry, name)
                if item is None:
                    continue
                per_feed += 1
                published = datetime.fromisoformat(item["published"]) if item["published"] else None
                if published is not None and published < cutoff:
                    continue
                if published is None and config.get("require_date", True):
                    continue
                if item["url"] in seen:
                    continue
                candidates.append({**item, "_published": published})
                kept += 1
        report["feeds"].append({
            "name": name, "url": url, "status": "ok" if error is None else "error",
            "entries": len(entries), "kept": kept, "error": error,
        })
        if error:
            log(f"warning: {name} failed: {error}")

    # Newest first, then URL dedupe and near-duplicate title dedupe.
    candidates.sort(key=lambda it: it["_published"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    accepted: list[dict] = []
    accepted_urls: set[str] = set()
    for item in candidates:
        if item["url"] in accepted_urls:
            continue
        if any(is_near_duplicate(item["title"], other["title"]) for other in accepted):
            continue
        accepted_urls.add(item["url"])
        accepted.append(item)
        if len(accepted) >= pool_cap:
            break

    for item in accepted:
        item.pop("_published", None)

    report["count"] = len(accepted)
    report["items"] = accepted
    return report


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Newsy: collect and clean RSS candidates (no tokens).")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="path to config.yaml")
    parser.add_argument("--out-dir", type=Path, default=NEWSY_DIR / "data" / "pool", help="where the pool JSON is written")
    parser.add_argument("--date", default=None, help="pool file date, YYYY-MM-DD (default: today in config timezone)")
    parser.add_argument("--max-pool", type=int, default=None, help="override config max_pool")
    parser.add_argument("--no-write", action="store_true", help="print the list only; do not write a file")
    args = parser.parse_args(argv)

    try:
        config = yaml.safe_load(args.config.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        log(f"error: config not found: {args.config}")
        return 2
    except yaml.YAMLError as exc:
        log(f"error: invalid YAML in {args.config}: {exc}")
        return 2

    tz_name = config.get("timezone", "UTC")
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        log(f"warning: unknown timezone {tz_name!r}; using UTC")
        tz = timezone.utc
    now = datetime.now(timezone.utc)
    issue_date = args.date or now.astimezone(tz).date().isoformat()

    seen = load_seen(SEEN_PATH)
    rejected = load_rejected(REJECTED_PATH)
    if rejected:
        log(f"Excluding {len(rejected)} rejected story URL(s)")
    report = collect(config, seen | rejected, now, max_pool=args.max_pool)
    report["issue_date"] = issue_date

    failed = [f for f in report["feeds"] if f["status"] == "error"]
    if len(failed) == len(report["feeds"]):
        log("error: every feed failed; nothing collected")
        return 1

    items = report["items"]
    print(f"Newsy pool {issue_date} — {len(items)} item(s), last {report['window_days']} days")
    print("Feeds: " + " | ".join(f"{f['name']}: {f['kept']}" + (" (failed)" if f["status"] == "error" else "") for f in report["feeds"]))
    print()
    for i, item in enumerate(items, 1):
        stamp = (item["published"] or "")[:16].replace("T", " ")
        print(f"{i:>2}. [{item['feed']}] {stamp}  {item['title']}")
        print(f"    {item['url']}")

    if not args.no_write:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        out_path = args.out_dir / f"{issue_date}.json"
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print()
        try:
            shown = out_path.resolve().relative_to(Path.cwd().resolve())
        except ValueError:
            shown = out_path
        print(f"Wrote {shown}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
