#!/usr/bin/env python3
"""Newsy - enrich.py (Milestone 2, no model calls).

Takes a daily candidate pool (newsy/data/pool/YYYY-MM-DD.json), fetches each
article page, extracts the main body text, and records image metadata for
later steps. Failures never drop an item: they fall back to the RSS summary.

    newsy/data/pool/YYYY-MM-DD.json  ->  newsy/data/enriched/YYYY-MM-DD.json

Usage:
    python3 newsy/src/enrich.py
    python3 newsy/src/enrich.py --date 2027-01-04
    python3 newsy/src/enrich.py --limit 5 --no-write   # quick trial
"""
from __future__ import annotations

import argparse
import html
import re
import ssl
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import certifi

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
USER_AGENT = "Mozilla/5.0 (compatible; Newsy/0.2; +https://the-unstuck-street.github.io)"
WS_RE = re.compile(r"\s+")
SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form", "figure", "figcaption"}
BLOCK_TAGS = {"p", "li", "blockquote", "h2", "h3"}

DEFAULTS = {
    "max_workers": 8,
    "extract_chars": 2400,
    "min_paragraph_chars": 60,
    "request_timeout_seconds": 20,
    "retry_after_seconds": 0.5,
}


class ArticleParser(HTMLParser):
    """Collect readable paragraphs plus Open Graph/meta fields."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._skip_stack: list[str] = []
        self._in_paragraph = False
        self._para_parts: list[str] = []
        self.paragraphs: list[str] = []
        self.meta: dict[str, str] = {}
        self.title = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_map = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = (attrs_map.get("property") or attrs_map.get("name") or "").lower()
            content = attrs_map.get("content", "").strip()
            if key and content and key not in self.meta:
                self.meta[key] = content
        elif tag == "title":
            self._in_paragraph = False
        if tag in SKIP_TAGS:
            self._skip_stack.append(tag)
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag in BLOCK_TAGS:
            self._in_paragraph = True
            self._para_parts = []

    def handle_endtag(self, tag: str) -> None:
        if self._skip_stack:
            if tag == self._skip_stack[-1]:
                self._skip_stack.pop()
                self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag in BLOCK_TAGS and self._in_paragraph:
            text = WS_RE.sub(" ", "".join(self._para_parts)).strip()
            if text:
                self.paragraphs.append(text)
            self._in_paragraph = False
            self._para_parts = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._in_paragraph:
            self._para_parts.append(data)


def fetch_html(url: str, timeout: int) -> tuple[str | None, str | None]:
    req = Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.5",
        "Accept-Language": "en-GB,en;q=0.8",
    })
    try:
        with urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
            content_type = resp.headers.get("Content-Type", "")
            if content_type and "html" not in content_type.lower():
                return None, f"not HTML ({content_type.split(';')[0]})"
            charset = resp.headers.get_content_charset() or "utf-8"
            body = resp.read(1_500_000).decode(charset, errors="replace")
            return body, None
    except HTTPError as exc:
        return None, f"HTTP {exc.code}"
    except (URLError, TimeoutError, OSError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def truncate_words(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(",.;:—-")
    return cut + "…"


def extract_article(html_text: str, cfg: dict) -> dict:
    parser = ArticleParser()
    try:
        parser.feed(html_text)
    except Exception:  # malformed markup: keep whatever was parsed
        pass

    min_chars = int(cfg["min_paragraph_chars"])
    seen: set[str] = set()
    paragraphs: list[str] = []
    for para in parser.paragraphs:
        if len(para) < min_chars:
            continue
        key = para[:120].lower()
        if key in seen:
            continue
        seen.add(key)
        paragraphs.append(html.unescape(para))

    # Drop obvious boilerplate paragraphs (cookie/consent/subscribe prompts).
    junk = re.compile(r"\b(sign up|cookie|newsletter|subscribe|all rights reserved|terms of (use|service)|privacy policy)\b", re.I)
    cleaned = [p for p in paragraphs if not (len(p) < 180 and junk.search(p))]
    body = " ".join(cleaned) if cleaned else ""
    body = truncate_words(WS_RE.sub(" ", body).strip(), int(cfg["extract_chars"]))

    meta = parser.meta
    image = meta.get("og:image") or meta.get("twitter:image") or meta.get("thumbnail") or meta.get("image") or ""
    return {
        "body": body,
        "title": meta.get("og:title") or meta.get("twitter:title") or "",
        "description": meta.get("og:description") or meta.get("description") or "",
        "image_url": image.strip(),
        "image_alt": meta.get("og:image:alt") or meta.get("twitter:image:alt") or "",
        "site_name": meta.get("og:site_name") or "",
        "published_meta": meta.get("article:published_time") or "",
    }


def enrich_item(item: dict, cfg: dict, timeout: int) -> dict:
    html_text, error = fetch_html(item["url"], timeout)
    result = dict(item)
    extracted = {"body": "", "image_url": "", "image_alt": "", "site_name": "", "description": ""}
    fetch_status = "error"
    if html_text:
        extracted = extract_article(html_text, cfg)
        fetch_status = "ok" if extracted["body"] else "empty"

    summary = (item.get("summary") or "").strip()
    if len(extracted["body"]) >= 200:
        body = extracted["body"]
        text_source = "article"
    else:
        body = summary
        text_source = "summary"
    result.update({
        "body": body,
        "text_source": text_source,
        "fetch_status": fetch_status,
        "fetch_error": error,
        "image_url": extracted.get("image_url", ""),
        "image_alt": extracted.get("image_alt", ""),
        "site_name": extracted.get("site_name", ""),
        "published_meta": extracted.get("published_meta", ""),
    })
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Newsy: enrich pool items with article text (no model calls).")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--date", default=None, help="pool date YYYY-MM-DD (default: today or newest)")
    parser.add_argument("--pool", type=Path, default=None, help="explicit pool JSON path")
    parser.add_argument("--out-dir", type=Path, default=DATA_DIR / "enriched")
    parser.add_argument("--limit", type=int, default=None, help="only enrich the first N items (trial runs)")
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--no-write", action="store_true")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    pool_path = args.pool or resolve_input(args.date, DATA_DIR / "pool", config, "pool")
    pool = read_json(pool_path)
    issue_date = pool.get("issue_date") or pool_path.stem

    cfg = {**DEFAULTS, **(config.get("enrich") or {})}
    if args.workers:
        cfg["max_workers"] = args.workers
    timeout = int(config.get("request_timeout_seconds", cfg["request_timeout_seconds"]))
    items = pool.get("items", [])
    if args.limit:
        items = items[:args.limit]

    started = time.time()
    results: list[dict | None] = [None] * len(items)
    workers = max(1, int(cfg["max_workers"]))

    def task(idx: int, item: dict) -> tuple[int, dict]:
        return idx, enrich_item(item, cfg, timeout)

    with ThreadPoolExecutor(max_workers=workers) as pool_exec:
        futures = [pool_exec.submit(task, i, it) for i, it in enumerate(items)]
        for future in as_completed(futures):
            idx, enriched = future.result()
            results[idx] = enriched
            status = enriched["text_source"]
            marker = "ok" if status == "article" else "fallback"
            log(f"[{idx + 1}/{len(items)}] {marker:<8} {len(enriched['body']):>4} chars  {enriched['title'][:70]}")

    enriched_items = [r for r in results if r is not None]
    counts = {
        "article": sum(1 for r in enriched_items if r["text_source"] == "article"),
        "summary": sum(1 for r in enriched_items if r["text_source"] == "summary"),
        "with_image": sum(1 for r in enriched_items if r.get("image_url")),
    }
    report = {
        "issue_date": issue_date,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
        "source_pool": show_path(pool_path),
        "elapsed_seconds": round(time.time() - started, 1),
        "counts": {"total": len(enriched_items), **counts},
        "items": enriched_items,
    }

    print(f"Enriched {len(enriched_items)} item(s) for {issue_date}: "
          f"{counts['article']} with article text, {counts['summary']} using RSS summary, "
          f"{counts['with_image']} with image metadata.")
    for i, it in enumerate(enriched_items[:10], 1):
        print(f"{i:>2}. [{it['text_source']}] {it['title'][:80]}")

    if not args.no_write:
        out_path = write_json(args.out_dir / f"{issue_date}.json", report)
        print(f"Wrote {show_path(out_path)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
