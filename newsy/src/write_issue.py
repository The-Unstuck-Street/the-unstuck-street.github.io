#!/usr/bin/env python3
"""Newsy - write_issue.py (Milestone 3, one Gemini write call).

Reads the triaged picks (newsy/data/triaged/YYYY-MM-DD.json) and writes the
issue JSON (newsy/data/issues/YYYY-MM-DD.json):

  - newspaper copy per story: headline, summary paragraphs, "How you can use it"
  - TLDR-style social card copy per story: card_headline + card_highlight
  - "Try this week" (3 small actions)
  - a LinkedIn post caption for the issue

Usage:
    python3 newsy/src/write_issue.py
    python3 newsy/src/write_issue.py --date 2027-01-03
    python3 newsy/src/write_issue.py --date 2027-01-01 --issue-date 2027-01-03
"""
from __future__ import annotations

import argparse
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from common import (
    DATA_DIR,
    DEFAULT_CONFIG,
    load_config,
    load_env,
    log,
    read_json,
    resolve_input,
    show_path,
    write_json,
    call_gemini_json,
)

DEFAULTS = {
    "temperature": 0.4,
    "max_output_tokens": 8192,
    "max_attempts": 3,
    "body_chars": 2800,
}

ISSUE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "stories": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "id": {"type": "STRING"},
                    "headline": {"type": "STRING"},
                    "summary": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "how_to_use": {"type": "STRING"},
                    "card_headline": {"type": "STRING"},
                    "card_highlight": {"type": "STRING"},
                },
                "required": ["id", "headline", "summary", "how_to_use", "card_headline", "card_highlight"],
            },
        },
        "try_this_week": {"type": "ARRAY", "items": {"type": "STRING"}},
        "linkedin_post": {"type": "STRING"},
    },
    "required": ["stories", "try_this_week", "linkedin_post"],
}

SYSTEM_PROMPT = (
    "You are the writer for Newsy, the weekly newspaper of The Unstuck Street. "
    "Readers are working people, freelancers and small-business owners. "
    "Voice: plain, calm, concrete, British English. Short sentences. No hype, no filler, no clichés, "
    "no exclamation marks, no emoji. Write numbers as digits with symbols (26%, £19, 10,000), "
    "never spell out 'percent'. Use ONLY the facts in the supplied material: never invent numbers, "
    "quotes, dates, names or predictions. If the material is thin, say less rather than guessing. "
    "Rules for the fields:\n"
    "- headline: clear, specific, useful newspaper headline, max 70 characters, no source suffix, no clickbait.\n"
    "- summary: array of paragraphs. Lead story (first id): 2 paragraphs, 45-80 words total. "
    "Every other story: 1 paragraph, 25-50 words. Lead with what happened, include the key number, "
    "name or change, then why it matters. Attributions go in plain words (\"according to...\", \"the regulator said\").\n"
    "- how_to_use: one concrete action or lesson for the reader, 12-35 words, imperative and practical. "
    "Never repeat the summary; tell the reader what to do, check, try or avoid.\n"
    "- card_headline: TLDR-style social card line, max 90 characters. It must make sense on its own as a "
    "complete, plain sentence about the news (no clickbait, no ellipsis, no hashtags).\n"
    "- card_highlight: the single most important 2-6 word phrase copied EXACTLY and contiguously from "
    "card_headline (usually the number, change or key name) to colour on the card.\n"
    "- try_this_week: exactly 3 distinct, small practical actions a reader could do in 10-30 minutes, "
    "each 12-30 words, grounded in this week's stories.\n"
    "- linkedin_post: 90-160 words of plain text (no markdown bold), a strong first line, 3-6 short "
    "bullet points (use '- ') covering the stories, one closing question or call to action, then 3-5 hashtags. "
    "No URLs and no 'link in comments' placeholder.\n"
    "The issue always includes at least two technology stories; keep them in the given order "
    "and mention them in the LinkedIn post and try_this_week where natural.\n"
    "Return only JSON matching the schema, with stories in the SAME order as given (lead first)."
)


def build_user_prompt(triaged: dict, issue_date: str, cfg: dict) -> str:
    limit = int(cfg["body_chars"])
    items = [triaged["lead"], *triaged.get("stories", [])]
    lines = [
        f"Issue date: {issue_date}. Number of stories: {len(items)}.",
        f"Editor's note: {triaged.get('editor_note', '')}",
        "",
        "Write the issue from these selected stories (lead is first; keep the same order):",
        "",
    ]
    for n, item in enumerate(items, 1):
        body = re.sub(r"\s+", " ", item.get("body") or item.get("summary") or "").strip()
        if len(body) > limit:
            body = body[:limit].rsplit(" ", 1)[0] + "…"
        tri = item.get("triage") or {}
        role = "LEAD" if n == 1 else f"Story {n}"
        lines += [
            f"--- {role} ---",
            f"id={item['id']} | source={item.get('source') or item.get('feed')} | published={(item.get('published') or '')[:10]}",
            f"Original title: {item.get('title', '')}",
            f"Editor's angle: {tri.get('topic', '')} — {tri.get('why_it_matters', '')}",
            f"Material: {body}",
            "",
        ]
    return "\n".join(lines).strip()


def next_issue_number(issues_dir: Path, target_path: Path) -> int:
    if target_path.exists():
        try:
            existing = json.loads(target_path.read_text(encoding="utf-8"))
            if isinstance(existing.get("issue_number"), int):
                return existing["issue_number"]
        except (OSError, json.JSONDecodeError):
            pass
    highest = 0
    if issues_dir.exists():
        for path in issues_dir.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                highest = max(highest, int(data.get("issue_number", 0) or 0))
            except (OSError, ValueError, json.JSONDecodeError):
                continue
    return highest + 1


def clean_paragraphs(value) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out = []
    for para in value:
        text = re.sub(r"\s+", " ", str(para or "")).strip()
        if text:
            out.append(text)
    return out


def normalize_issue(raw: dict, triaged: dict, issue_date: str) -> tuple[list[dict], list[str], str]:
    items = [triaged["lead"], *triaged.get("stories", [])]
    by_id = {it["id"]: it for it in items}
    written = {}
    for entry in raw.get("stories") or []:
        if not isinstance(entry, dict):
            continue
        sid = str(entry.get("id", "")).strip()
        if sid in by_id and sid not in written:
            written[sid] = entry
    missing = [it["id"] for it in items if it["id"] not in written]
    if missing:
        raise SystemExit(f"error: writer skipped story id(s): {', '.join(missing)}")

    stories: list[dict] = []
    for n, item in enumerate(items):
        entry = written[item["id"]]
        tri = item.get("triage") or {}
        paragraphs = clean_paragraphs(entry.get("summary"))
        if not paragraphs:
            raise SystemExit(f"error: writer returned no summary for {item['id']}")
        if n == 0 and len(paragraphs) == 1:
            log("warning: lead summary has only one paragraph")
        card_headline = re.sub(r"\s+", " ", str(entry.get("card_headline", ""))).strip()
        card_highlight = re.sub(r"\s+", " ", str(entry.get("card_highlight", ""))).strip()
        if card_highlight and card_highlight.lower() not in card_headline.lower():
            log(f"warning: card_highlight not found in card_headline for {item['id']}; clearing highlight")
            card_highlight = ""
        stories.append({
            "id": item["id"],
            "role": "lead" if n == 0 else "story",
            "source": item.get("source") or item.get("feed") or "",
            "feed": item.get("feed") or "",
            "url": item.get("url", ""),
            "original_title": item.get("title", ""),
            "published": item.get("published"),
            "headline": re.sub(r"\s+", " ", str(entry.get("headline", ""))).strip()[:140],
            "summary": paragraphs[:4],
            "how_to_use": re.sub(r"\s+", " ", str(entry.get("how_to_use", ""))).strip(),
            "card_headline": card_headline[:160],
            "card_highlight": card_highlight[:80],
            "topic": tri.get("topic", ""),
            "why_it_matters": tri.get("why_it_matters", ""),
            "usefulness": tri.get("usefulness"),
            "image_url": item.get("image_url", ""),
            "image_alt": item.get("image_alt", ""),
            "image_credit": None,  # filled in M4 (open-licensed images + credits)
        })

    try_this = [re.sub(r"\s+", " ", str(t or "")).strip() for t in (raw.get("try_this_week") or [])]
    try_this = [t for t in try_this if t]
    if not try_this:
        raise SystemExit("error: writer returned no try_this_week items")
    if len(try_this) < 3:
        log(f"warning: writer returned {len(try_this)} try_this_week item(s), wanted 3")
    linkedin = str(raw.get("linkedin_post", "")).strip()
    if not linkedin:
        raise SystemExit("error: writer returned an empty linkedin_post")
    return stories, try_this[:3], linkedin


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Newsy: write the issue JSON with Gemini.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--date", default=None, help="triaged date YYYY-MM-DD (default: today or newest)")
    parser.add_argument("--issue-date", default=None, help="issue date YYYY-MM-DD (default: same as --date)")
    parser.add_argument("--triaged", type=Path, default=None, help="explicit triaged JSON path")
    parser.add_argument("--out-dir", type=Path, default=DATA_DIR / "issues")
    parser.add_argument("--model", default=None, help="override llm.write_model")
    parser.add_argument("--no-write", action="store_true")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    cfg = {**DEFAULTS, **(config.get("write") or {})}
    triaged_path = args.triaged or resolve_input(args.date, DATA_DIR / "triaged", config, "triaged")
    triaged = read_json(triaged_path)
    source_date = triaged.get("issue_date") or triaged_path.stem
    issue_date = args.issue_date or source_date
    try:
        issue_day = date.fromisoformat(issue_date)
    except ValueError:
        log(f"error: invalid issue date {issue_date!r} (need YYYY-MM-DD)")
        return 1
    next_issue = (issue_day + timedelta(days=7)).isoformat()

    out_path = args.out_dir / f"{issue_date}.json"
    issue_number = next_issue_number(args.out_dir, out_path)

    load_env()
    api_key = os.environ.get("GOOGLE_API_KEY", "").strip()
    if not api_key:
        log("error: GOOGLE_API_KEY is not set (put it in newsy/.env or the environment)")
        return 1
    model = args.model or (config.get("llm") or {}).get("write_model", "gemini-3.5-flash")
    user_prompt = build_user_prompt(triaged, issue_date, cfg)
    log(f"Write: {len(triaged.get('stories', [])) + 1} stories, prompt {len(user_prompt)} chars, model {model}")

    raw, usage = call_gemini_json(
        model, api_key, SYSTEM_PROMPT, user_prompt, ISSUE_SCHEMA,
        temperature=float(cfg["temperature"]),
        max_output_tokens=int(cfg["max_output_tokens"]),
        max_attempts=int(cfg["max_attempts"]),
    )
    stories, try_this, linkedin = normalize_issue(raw, triaged, issue_date)

    issue = {
        "issue_date": issue_date,
        "issue_number": issue_number,
        "next_issue_date": next_issue,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": model,
        "source_triaged": show_path(triaged_path),
        "editor_note": triaged.get("editor_note", ""),
        "story_count": len(stories),
        "lead": stories[0],
        "stories": stories[1:],
        "try_this_week": try_this,
        "linkedin_post": linkedin,
        "usage": usage,
    }

    print(f"Newsy issue {issue_number:03d} — {issue_date} (next {next_issue}), {len(stories)} stories ({model})")
    print()
    for n, story in enumerate(stories, 1):
        role = "LEAD" if n == 1 else f"  {n}."
        print(f"{role} [{story['source']}] {story['headline']}")
        print(f"      summary: {len(story['summary'])} para(s) · card: {story['card_headline']} · highlight: {story['card_highlight']!r}")
    print()
    print("Try this week:")
    for t in try_this:
        print(f"  - {t}")
    print()
    print("LinkedIn post:")
    print(linkedin)
    if usage:
        print()
        print(f"Tokens: prompt={usage.get('promptTokenCount', '?')} "
              f"output={usage.get('candidatesTokenCount', '?')} "
              f"total={usage.get('totalTokenCount', '?')}")

    if not args.no_write:
        written = write_json(out_path, issue)
        print(f"\nWrote {show_path(written)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
