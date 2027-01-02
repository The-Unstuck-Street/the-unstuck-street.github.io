#!/usr/bin/env python3
"""Newsy - triage.py (Milestone 2, one small Gemini Flash call).

Reads the enriched pool (newsy/data/enriched/YYYY-MM-DD.json), asks Gemini
Flash to pick the lead story plus a few useful stories, and writes the
triage result for the writer step:

    newsy/data/triaged/YYYY-MM-DD.json

The model only sees short excerpts (config: triage.prompt_chars) to keep the
call small. No writing happens here.

Usage:
    python3 newsy/src/triage.py                 # uses GOOGLE_API_KEY from env or newsy/.env
    python3 newsy/src/triage.py --date 2027-01-04
    python3 newsy/src/triage.py --no-llm        # keyless heuristic test run
"""
from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import certifi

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
)

GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())

DEFAULTS = {
    "max_stories": 6,
    "min_stories": 3,
    "min_tech_stories": 2,   # every issue must feature at least this many tech stories
    "prompt_chars": 650,
    "temperature": 0.2,
    "max_output_tokens": 4096,
    "thinking_budget": None,
    "max_attempts": 3,
}

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "lead_id": {"type": "STRING"},
        "editor_note": {"type": "STRING"},
        "stories": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "id": {"type": "STRING"},
                    "topic": {"type": "STRING"},
                    "why_it_matters": {"type": "STRING"},
                    "usefulness": {"type": "INTEGER"},
                },
                "required": ["id", "topic", "why_it_matters", "usefulness"],
            },
        },
    },
    "required": ["lead_id", "stories", "editor_note"],
}

SYSTEM_PROMPT = (
    "You are the editor of Newsy, the weekly newspaper for The Unstuck Street. "
    "Readers are working people, freelancers and small-business owners who want to know "
    "what changed this week and what they can do about it. You pick stories; you do not write them. "
    "Judge usefulness strictly: prefer stories with a concrete change, number, rule, tool, price or "
    "deadline that affects work, money, technology or business. Prefer practical impact for small "
    "businesses and ordinary workers over celebrity, sport, generic crime, political theatre and "
    "minor gadget reviews. Pick one story per underlying event, never two items about the same "
    "announcement. The lead is the story with the widest practical impact this week; include the "
    "lead as the FIRST entry in stories and set lead_id to that same id. "
    "Technology is a main section: every issue MUST include at least TWO technology stories "
    "(AI, software, hardware, chips, cybersecurity, internet platforms, startups or consumer "
    "technology with practical impact), featured right after the lead — and a tech story should "
    "be the lead when it has the widest practical impact. "
    "Only use candidate IDs from the list. Never invent an ID."
)

# Words that signal practical relevance when running the keyless heuristic fallback.
PRACTICAL_WORDS = {
    "business": 2, "small": 1, "worker": 2, "workers": 2, "pay": 2, "wage": 2, "wages": 2,
    "salary": 2, "prices": 2, "inflation": 2, "tax": 2, "taxes": 2, "bill": 1, "bills": 2,
    "energy": 2, "rent": 2, "housing": 2, "bank": 1, "banks": 1, "interest": 1, "loan": 1,
    "mortgage": 2, "pension": 2, "job": 1, "jobs": 2, "hiring": 2, "redundancy": 2, "strike": 1,
    "rule": 2, "rules": 2, "regulation": 2, "ban": 2, "law": 1, "fine": 2, "fines": 2,
    "ai": 2, "artificial": 1, "tool": 1, "tools": 1, "app": 1, "software": 1, "security": 1,
    "data": 1, "privacy": 2, "scam": 2, "fraud": 1, "energy": 2, "climate": 1, "supply": 1,
    "price": 2, "cost": 2, "costs": 2, "fees": 2, "consumer": 2, "customers": 1, "company": 1,
    "companies": 1, "startup": 1, "trade": 1, "tariff": 2, "tariffs": 2, "export": 1, "import": 1,
}
FILLER_WORDS = {
    "celebrity": 3, "football": 3, "sport": 2, "match": 2, "film": 1, "movie": 1, "music": 1,
    "gadget": 1, "review": 1, "horoscope": 3, "weather": 1, "royal": 2, "murder": 2, "trial": 1,
    "arrested": 2, "police": 1, "man": 0, "woman": 0,
}

# Signals that a candidate is a technology story (also used to enforce the tech minimum).
TECH_RE = re.compile(
    r"\b(ai|artificial intelligence|openai|chatgpt|gemini|google|apple|iphone|ipad|mac|microsoft|"
    r"windows|meta|facebook|instagram|whatsapp|amazon|nvidia|intel|amd|samsung|tesla|tiktok|"
    r"snapchat|spotify|netflix|techcrunch|tech|technology|software|hardware|chip|chips|"
    r"semiconductor|app|apps|cyber|cyberattack|cybersecurity|hack|hacked|hacker|breach|cloud|"
    r"saas|platform|startup|startups|fintech|robot|robots|robotics|smartphone|smartphones|"
    r"gadget|gadgets|internet|broadband|streaming|social media|crypto|cryptocurrency|quantum|"
    r"algorithm|algorithms|chatbot|chatbots|ev|evs|electric vehicle|electric vehicles|vr)\b",
    re.I,
)


def is_tech_story(item: dict) -> bool:
    source = " ".join(str(item.get(k, "")) for k in ("source", "feed", "site_name")).lower()
    if "technology" in source or "techcrunch" in source:
        return True
    text = " ".join(str(item.get(k, "")) for k in ("title", "summary"))
    return bool(TECH_RE.search(text))


def _is_tech_pick(pick: dict) -> bool:
    meta = pick.get("triage") or {}
    return is_tech_story(pick) or "tech" in str(meta.get("topic", "")).lower()


def load_rejected(path: Path | None = None) -> tuple[set[str], list[str]]:
    """Return rejected story URLs and titles (reader said No to an earlier draft)."""
    path = path or (DATA_DIR / "rejected.json")
    if not path.exists():
        return set(), []
    try:
        data = read_json(path)
    except SystemExit:
        return set(), []
    if not isinstance(data, dict):
        return set(), []
    urls = {str(u).strip() for u in data.get("urls", []) if str(u).strip()}
    titles = [str(t).strip() for t in data.get("titles", []) if str(t).strip()]
    return urls, titles


def build_prompt(items: list[dict], cfg: dict, rejected_titles: list[str] | None = None) -> str:
    limit = int(cfg["prompt_chars"])
    max_stories = int(cfg["max_stories"])
    min_stories = int(cfg["min_stories"])
    min_tech = int(cfg.get("min_tech_stories", 2))
    lines = [
        f"Choose the lead plus up to {max_stories - 1} further stories "
        f"(total between {min_stories} and {max_stories}; pick fewer only if the pool is weak). "
        "Put the lead first in stories and set lead_id to its id.",
        f"Mandatory: include at least {min_tech} technology stories (Technology feeds, TechCrunch, "
        "or clearly about AI, software, hardware, chips, cybersecurity, internet platforms or "
        "startups). Put the lead first, then the tech picks, then the remaining stories.",
    ]
    if rejected_titles:
        lines.append("The reader rejected these topics earlier; pick DIFFERENT stories:")
        for title in rejected_titles[-12:]:
            lines.append(f"- {clip(title, 100)}")
    lines += [
        "Candidates:",
        "",
    ]
    for item in items:
        body = item.get("body") or item.get("summary") or ""
        body = re.sub(r"\s+", " ", body).strip()
        if len(body) > limit:
            body = body[:limit].rsplit(" ", 1)[0].rstrip(",.;:—-") + "…"
        published = (item.get("published") or "")[:10]
        lines.append(f"id={item['id']} | {item.get('source') or item.get('feed')} | {published}")
        lines.append(f"Title: {item.get('title', '')}")
        if item.get("text_source") != "article" and item.get("summary") and item.get("summary") != body:
            lines.append(f"Summary: {item['summary'][:280]}")
        lines.append(f"Excerpt: {body}")
        lines.append("")
    return "\n".join(lines).strip()


def call_gemini(model: str, api_key: str, prompt: str, cfg: dict) -> tuple[dict, dict]:
    """One generateContent call with JSON schema. Returns (parsed_json, usage)."""
    url = GEMINI_ENDPOINT.format(model=model)
    generation_config = {
        "responseMimeType": "application/json",
        "responseSchema": RESPONSE_SCHEMA,
        "temperature": float(cfg["temperature"]),
        "maxOutputTokens": int(cfg["max_output_tokens"]),
    }
    if cfg.get("thinking_budget") is not None:
        generation_config["thinkingConfig"] = {"thinkingBudget": int(cfg["thinking_budget"])}
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": generation_config,
    }
    data = json.dumps(payload).encode("utf-8")
    attempts = max(1, int(cfg.get("max_attempts", 3)))
    last_error = "unknown error"
    for attempt in range(attempts):
        req = Request(url, data=data, method="POST", headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        })
        try:
            with urlopen(req, timeout=120, context=SSL_CONTEXT) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            break
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            last_error = f"HTTP {exc.code}: {detail}"
            if exc.code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
                wait = 2 ** (attempt + 1)
                log(f"Gemini transient error (HTTP {exc.code}); retrying in {wait}s")
                time.sleep(wait)
                continue
            raise SystemExit(f"error: Gemini request failed: {last_error}")
        except (URLError, TimeoutError, OSError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < attempts - 1:
                wait = 2 ** (attempt + 1)
                log(f"Gemini network error ({last_error}); retrying in {wait}s")
                time.sleep(wait)
                continue
            raise SystemExit(f"error: Gemini request failed: {last_error}")
    else:
        raise SystemExit(f"error: Gemini request failed: {last_error}")

    candidates = body.get("candidates") or []
    if not candidates:
        raise SystemExit(f"error: Gemini returned no candidates: {json.dumps(body)[:400]}")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts).strip()
    if not text:
        reason = candidates[0].get("finishReason", "unknown")
        raise SystemExit(f"error: Gemini returned empty text (finishReason={reason})")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"error: Gemini returned invalid JSON ({exc}): {text[:300]}")
    usage = body.get("usageMetadata") or {}
    return parsed, usage


def heuristic_pick(items: list[dict], cfg: dict) -> dict:
    """Keyless fallback: rank by practical keywords + freshness. For dev/tests only."""
    scored = []
    for idx, item in enumerate(items):
        text = f"{item.get('title', '')} {item.get('summary', '')} {item.get('body', '')[:300]}".lower()
        words = re.findall(r"[a-z]+", text)
        score = sum(PRACTICAL_WORDS.get(w, 0) for w in words)
        score -= sum(FILLER_WORDS.get(w, 0) for w in words)
        score += max(0, 8 - idx) * 0.05  # pool is newest-first
        if item.get("text_source") == "article":
            score += 0.5
        scored.append((score, item))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    target = max(int(cfg["min_stories"]), int(cfg["max_stories"]))
    picked: list[tuple[float, dict]] = []
    chosen_tokens: list[set[str]] = []
    for score, item in scored:
        tokens = set(re.findall(r"[a-z]{3,}", (item.get("title") or "").lower())) - {"the", "and", "for", "with", "from", "that", "this", "are", "how", "why"}
        dup = False
        for existing in chosen_tokens:
            if tokens and len(tokens & existing) / len(tokens | existing) >= 0.5:
                dup = True
                break
        if dup:
            continue
        picked.append((score, item))
        chosen_tokens.append(tokens)
        if len(picked) >= target:
            break
    picks = picked
    stories = [{
        "id": item["id"],
        "topic": "general",
        "why_it_matters": "Heuristic pick (no model call)",
        "usefulness": 3,
    } for _, item in picks]
    return {
        "lead_id": stories[0]["id"] if stories else "",
        "stories": stories,
        "editor_note": "Keyless heuristic run; replace with a Gemini triage before writing.",
    }


def clip(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",.;:—-") + "…"


def ensure_tech_picks(picks: list[dict], items: list[dict], cfg: dict) -> tuple[list[dict], int]:
    """Guarantee at least min_tech_stories tech picks, featured right after the lead."""
    if not picks:
        return picks, 0
    want = max(0, int(cfg.get("min_tech_stories", 0)))
    if want == 0:
        return picks, 0
    chosen = {p["id"] for p in picks}
    tech_count = sum(1 for p in picks if _is_tech_pick(p))
    added = 0

    def candidate_score(item: dict) -> float:
        text = f"{item.get('title', '')} {item.get('summary', '')} {str(item.get('body', ''))[:400]}".lower()
        score = sum(PRACTICAL_WORDS.get(w, 0) for w in re.findall(r"[a-z]+", text)) + 4.0
        if item.get("text_source") == "article":
            score += 1.0
        return score

    tech_pool = [it for it in items if it["id"] not in chosen and is_tech_story(it)]
    tech_pool.sort(key=candidate_score, reverse=True)

    while tech_count < want and tech_pool:
        removable = [(i, p) for i, p in enumerate(picks) if i > 0 and not _is_tech_pick(p)]
        if not removable:
            break
        # Swap out the weakest non-lead non-tech pick (lowest usefulness, latest position).
        idx, _ = min(
            removable,
            key=lambda ip: (int((ip[1].get("triage") or {}).get("usefulness", 3) or 3), -ip[0]),
        )
        item = tech_pool.pop(0)
        picks[idx] = {**item, "triage": {
            "topic": "technology",
            "why_it_matters": "Tech pick — every Newsy issue features at least two technology stories.",
            "usefulness": 3,
        }}
        chosen.add(item["id"])
        tech_count += 1
        added += 1

    # Keep the lead first, then feature tech stories immediately after it.
    lead = picks[0]
    rest = picks[1:]
    rest.sort(key=lambda p: 0 if _is_tech_pick(p) else 1)
    return [lead] + rest, added


def validate_picks(raw: dict, items: list[dict], cfg: dict) -> tuple[list[dict], str | None]:
    """Return ordered picks with triage metadata; drop unknown/duplicate IDs."""
    by_id = {it["id"]: it for it in items}
    max_stories = int(cfg["max_stories"])
    seen: set[str] = set()
    picks: list[dict] = []
    for entry in raw.get("stories") or []:
        if not isinstance(entry, dict):
            continue
        sid = str(entry.get("id", "")).strip()
        if sid not in by_id or sid in seen:
            continue
        seen.add(sid)
        try:
            usefulness = int(entry.get("usefulness", 3) or 3)
        except (TypeError, ValueError):
            usefulness = 3
        meta = {
            "topic": clip(entry.get("topic", ""), 60),
            "why_it_matters": clip(entry.get("why_it_matters", ""), 160),
            "usefulness": max(1, min(5, usefulness)),
        }
        picks.append({**by_id[sid], "triage": meta})
        if len(picks) >= max_stories:
            break

    lead_id = str(raw.get("lead_id", "")).strip()
    if lead_id in by_id and lead_id not in seen and picks:
        # Model named a valid lead it forgot to include: bring it in, drop the last pick.
        meta = {"topic": "", "why_it_matters": "", "usefulness": 3}
        picks = [{**by_id[lead_id], "triage": meta}] + picks[: max_stories - 1]
    elif lead_id in {p["id"] for p in picks}:
        picks.sort(key=lambda p: 0 if p["id"] == lead_id else 1)

    picks, tech_added = ensure_tech_picks(picks, items, cfg)
    if tech_added:
        log(f"Triage: added {tech_added} tech pick(s) to reach the minimum of "
            f"{int(cfg.get('min_tech_stories', 0))} tech stories")
    tech_total = sum(1 for p in picks if _is_tech_pick(p))
    if tech_total < int(cfg.get("min_tech_stories", 0)):
        log(f"warning: only {tech_total} tech story(ies) available; wanted at least "
            f"{int(cfg.get('min_tech_stories', 0))}")

    editor_note = clip(raw.get("editor_note", ""), 400)
    return picks, editor_note or None


def print_picks(picks: list[dict]) -> None:
    for i, pick in enumerate(picks):
        role = "LEAD" if i == 0 else f"  {i + 1}."
        meta = pick.get("triage", {})
        print(f"{role} [{pick.get('source')}] {pick.get('title')}")
        print(f"      id={pick['id']} usefulness={meta.get('usefulness')} topic={meta.get('topic')}")
        if meta.get("why_it_matters"):
            print(f"      why: {meta['why_it_matters']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Newsy: pick the week's stories with one Gemini Flash call.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--date", default=None, help="issue date YYYY-MM-DD (default: today or newest)")
    parser.add_argument("--enriched", type=Path, default=None, help="explicit enriched pool JSON path")
    parser.add_argument("--out-dir", type=Path, default=DATA_DIR / "triaged")
    parser.add_argument("--max-stories", type=int, default=None)
    parser.add_argument("--no-llm", action="store_true", help="keyless heuristic ranking (testing only)")
    parser.add_argument("--no-write", action="store_true")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    cfg = {**DEFAULTS, **(config.get("triage") or {})}
    if args.max_stories:
        cfg["max_stories"] = args.max_stories

    enriched_path = args.enriched or resolve_input(args.date, DATA_DIR / "enriched", config, "enriched pool")
    enriched = read_json(enriched_path)
    issue_date = enriched.get("issue_date") or enriched_path.stem
    items = enriched.get("items", [])
    rejected_urls, rejected_titles = load_rejected()
    if rejected_urls:
        before = len(items)
        items = [it for it in items if str(it.get("url", "")).strip() not in rejected_urls]
        if len(items) != before:
            log(f"Triage: excluded {before - len(items)} rejected candidate(s)")
    if not items:
        log("error: enriched pool has no items")
        return 1

    model = (config.get("llm") or {}).get("triage_model", "gemini-2.5-flash")
    usage: dict = {}
    used_model = model

    if args.no_llm:
        raw = heuristic_pick(items, cfg)
        used_model = "heuristic (no LLM)"
    else:
        load_env()
        api_key = os.environ.get("GOOGLE_API_KEY", "").strip()
        if not api_key:
            log("error: GOOGLE_API_KEY is not set (put it in newsy/.env or the environment)")
            log("hint: use --no-llm for a keyless heuristic test run")
            return 1
        prompt = build_prompt(items, cfg, rejected_titles)
        log(f"Triage: {len(items)} candidates, prompt {len(prompt)} chars, model {model}")
        raw, usage = call_gemini(model, api_key, prompt, cfg)

    picks, editor_note = validate_picks(raw, items, cfg)
    min_stories = int(cfg["min_stories"])
    if not picks:
        log("error: triage produced no valid story IDs")
        return 1
    if len(picks) < min_stories:
        log(f"warning: only {len(picks)} valid pick(s); wanted at least {min_stories}")

    report = {
        "issue_date": issue_date,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": used_model,
        "source_enriched": show_path(enriched_path),
        "editor_note": editor_note or "",
        "counts": {
            "candidates": len(items),
            "selected": len(picks),
            "tech_selected": sum(1 for p in picks if _is_tech_pick(p)),
            "skipped": len(items) - len(picks),
        },
        "usage": usage,
        "lead": picks[0],
        "stories": picks[1:],
    }

    print(f"Triage {issue_date} — {len(picks)} of {len(items)} selected ({used_model})")
    if editor_note:
        print(f"Editor note: {editor_note}")
    print()
    print_picks(picks)
    if usage:
        print()
        print(f"Tokens: prompt={usage.get('promptTokenCount', '?')} "
              f"output={usage.get('candidatesTokenCount', '?')} "
              f"total={usage.get('totalTokenCount', '?')}")

    if not args.no_write:
        out_path = write_json(args.out_dir / f"{issue_date}.json", report)
        print(f"\nWrote {show_path(out_path)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
