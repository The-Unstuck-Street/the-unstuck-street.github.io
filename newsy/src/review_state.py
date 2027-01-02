#!/usr/bin/env python3
"""Shared state for the email review loop (approve / No).

Kept in the repo so GitHub Actions runs share it:
  - newsy/data/review.json    every emailed draft + whether it is awaiting a
                              reply, rejected, superseded or published
  - newsy/data/rejected.json  story URLs the reader said No to (never pick again)
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from common import DATA_DIR, read_json, write_json

STATE_PATH = DATA_DIR / "review.json"
REJECTED_PATH = DATA_DIR / "rejected.json"


def load_state(path: Path = STATE_PATH) -> dict:
    if not path.exists():
        return {"drafts": [], "processed_replies": []}
    try:
        data = read_json(path)
    except SystemExit:
        return {"drafts": [], "processed_replies": []}
    if not isinstance(data, dict):
        return {"drafts": [], "processed_replies": []}
    drafts = data.get("drafts")
    if not isinstance(drafts, list):
        drafts = []
    processed = data.get("processed_replies")
    if not isinstance(processed, list):
        processed = []
    return {"drafts": drafts, "processed_replies": processed}


def save_state(state: dict, path: Path = STATE_PATH) -> None:
    write_json(path, state)


def drafts_for_date(state: dict, issue_date: str) -> list[dict]:
    return [d for d in state.get("drafts", []) if d.get("issue_date") == issue_date]


def next_revision(state: dict, issue_date: str) -> int:
    revisions = []
    for draft in drafts_for_date(state, issue_date):
        try:
            revisions.append(int(draft.get("revision") or 1))
        except (TypeError, ValueError):
            revisions.append(1)
    return max(revisions, default=0) + 1


def record_sent_draft(issue: dict, message_id: str, subject: str, revision: int,
                      path: Path = STATE_PATH) -> dict:
    """Remember an emailed draft and mark older awaiting drafts for that date stale."""
    state = load_state(path)
    issue_date = issue["issue_date"]
    for draft in state["drafts"]:
        if draft.get("issue_date") == issue_date and draft.get("status") == "awaiting_reply":
            draft["status"] = "superseded"
    stories = [issue["lead"], *issue.get("stories", [])]
    entry = {
        "issue_date": issue_date,
        "issue_number": int(issue.get("issue_number") or 0),
        "revision": int(revision),
        "subject": subject,
        "message_id": message_id,
        "sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": "awaiting_reply",
        "story_ids": [str(s.get("id", "")) for s in stories if s.get("id")],
        "story_urls": [str(s.get("url", "")) for s in stories if s.get("url")],
        "story_titles": [
            str(s.get("original_title") or s.get("headline") or "") for s in stories
        ],
    }
    state["drafts"].append(entry)
    save_state(state, path)
    return entry


def pending_drafts(state: dict) -> list[dict]:
    drafts = [d for d in state.get("drafts", [])
              if d.get("status") == "awaiting_reply" and d.get("message_id")]
    drafts.sort(key=lambda d: d.get("sent_at", ""), reverse=True)
    return drafts


def find_draft(state: dict, issue_date: str, message_id: str) -> dict | None:
    matches = [d for d in state.get("drafts", [])
               if d.get("issue_date") == issue_date and d.get("message_id") == message_id]
    return matches[-1] if matches else None


def set_draft_status(state: dict, issue_date: str, message_id: str, status: str) -> None:
    for draft in state.get("drafts", []):
        if draft.get("issue_date") == issue_date and draft.get("message_id") == message_id:
            draft["status"] = status
            draft["resolved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            return


def load_rejected(path: Path = REJECTED_PATH) -> dict:
    empty = {"urls": [], "titles": [], "ids": []}
    if not path.exists():
        return empty
    try:
        data = read_json(path)
    except SystemExit:
        return empty
    if not isinstance(data, dict):
        return empty
    out = {}
    for key in ("urls", "titles", "ids"):
        values = data.get(key)
        out[key] = [str(v) for v in values] if isinstance(values, list) else []
    return out


def add_rejected_stories(stories: list[dict], path: Path = REJECTED_PATH) -> int:
    """Add rejected story URLs/titles/ids to rejected.json; return count of new URLs."""
    data = load_rejected(path)
    urls = list(dict.fromkeys(data["urls"]))
    titles = list(dict.fromkeys(data["titles"]))
    ids = list(dict.fromkeys(data["ids"]))
    added = 0
    for story in stories:
        url = str(story.get("url") or "").strip()
        if url and url not in urls:
            urls.append(url)
            added += 1
        title = str(story.get("original_title") or story.get("headline") or "").strip()
        if title and title not in titles:
            titles.append(title)
        sid = str(story.get("id") or "").strip()
        if sid and sid not in ids:
            ids.append(sid)
    write_json(path, {"urls": urls, "titles": titles, "ids": ids})
    return added
