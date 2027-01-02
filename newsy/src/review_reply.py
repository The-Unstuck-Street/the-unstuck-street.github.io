#!/usr/bin/env python3
"""Newsy - review_reply.py (email reply gate).

Polls the owner's mailbox over IMAP for a reply to the latest emailed draft:

  reply "approve" -> publishes that issue to /news/ (publish.py)
  reply "No"      -> marks the draft's stories rejected, refetches fresh
                     stories (collect -> enrich -> triage -> write -> images
                     -> build) and emails the new draft for another decision

Only replies from EMAIL_TO / EMAIL_FROM / SMTP_USER are read. A reply is
matched by its In-Reply-To / References header (or exact subject fallback)
to the draft's Message-ID, and processed replies are remembered so they are
never applied twice.

Config comes from the environment / newsy/.env:
    EMAIL_TO, EMAIL_FROM, SMTP_USER, SMTP_PASS, SMTP_HOST
    IMAP_HOST (default: imap.<host> if SMTP_HOST is smtp.<host>, else imap.gmail.com)
    IMAP_PORT (default 993)
    GOOGLE_API_KEY (needed only when regenerating after a "No" reply)

Usage:
    python3 newsy/src/review_reply.py              # poll IMAP and act
    python3 newsy/src/review_reply.py --dry-run    # show what would happen
"""
from __future__ import annotations

import argparse
import email
import hashlib
import html
import imaplib
import os
import re
import subprocess
import sys
from datetime import timedelta
from email.header import decode_header
from email.utils import parseaddr
from pathlib import Path

from common import DATA_DIR, load_env, log, read_json
from review_state import (
    add_rejected_stories,
    load_state,
    pending_drafts,
    save_state,
    set_draft_status,
)

SRC_DIR = Path(__file__).resolve().parent
ISSUES_DIR = DATA_DIR / "issues"

APPROVE_RE = re.compile(r"\b(?:approve|approved)\b", re.I)
NEGATED_APPROVE_RE = re.compile(
    r"\b(?:not|no|never|don'?t|do\s+not|cannot|can'?t)\s+(?:approve|approved)\b", re.I
)
NO_RE = re.compile(r"\b(?:no|reject(?:ed)?|skip)\b", re.I)
QUOTE_CUT_RE = re.compile(
    r"^(?:On\s.+wrote:|-----+\s*Original Message\s*-*|_{5,}|From:\s.+\s*$)", re.I
)


def decode_header_value(value: str) -> str:
    parts: list[str] = []
    for chunk, charset in decode_header(value or ""):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(charset or "utf-8", errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts)


def html_to_text(value: str) -> str:
    value = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", value)
    value = re.sub(r"(?i)<br\s*/?>", "\n", value)
    value = re.sub(r"(?i)</(?:p|div|li|tr|h[1-6])>", "\n", value)
    value = re.sub(r"<[^>]+>", " ", value)
    return html.unescape(value)


def decode_part(part) -> str:
    payload = part.get_payload(decode=True)
    if payload is None:
        payload = part.get_payload()
    if isinstance(payload, bytes):
        charset = part.get_content_charset() or "utf-8"
        try:
            return payload.decode(charset, errors="replace")
        except LookupError:
            return payload.decode("utf-8", errors="replace")
    return str(payload or "")


def extract_text(msg) -> str:
    if msg.is_multipart():
        plain = None
        html_body = None
        for part in msg.walk():
            if part.is_multipart():
                continue
            disposition = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disposition:
                continue
            ctype = part.get_content_type()
            if ctype == "text/plain" and plain is None:
                plain = decode_part(part)
            elif ctype == "text/html" and html_body is None:
                html_body = decode_part(part)
        if plain is not None:
            return plain
        if html_body is not None:
            return html_to_text(html_body)
        return ""
    body = decode_part(msg)
    if msg.get_content_type() == "text/html":
        return html_to_text(body)
    return body


def clean_reply_text(text: str) -> str:
    """Keep only the reply's own text, dropping quoted history and signatures."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    kept: list[str] = []
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith(">"):
            continue
        if QUOTE_CUT_RE.match(stripped):
            break
        kept.append(line)
    return "\n".join(kept).strip()


def parse_decision(text: str) -> str | None:
    """Return 'approve', 'no' or None from the reply text."""
    cleaned = clean_reply_text(text)
    if APPROVE_RE.search(cleaned) and not NEGATED_APPROVE_RE.search(cleaned):
        return "approve"
    if NEGATED_APPROVE_RE.search(cleaned) or NO_RE.search(cleaned):
        return "no"
    return None


def normalize_subject(value: str) -> str:
    subject = decode_header_value(value or "").lower().strip()
    while True:
        new = re.sub(r"^(?:re|fwd?)\s*:\s*", "", subject).strip()
        if new == subject:
            return subject
        subject = new


def imap_settings() -> tuple[str, int, str, str]:
    smtp_host = os.environ.get("SMTP_HOST", "smtp.gmail.com").strip()
    default_host = "imap." + smtp_host[5:] if smtp_host.startswith("smtp.") else "imap.gmail.com"
    host = os.environ.get("IMAP_HOST", "").strip() or default_host
    port = int(os.environ.get("IMAP_PORT", "993"))
    user = os.environ.get("IMAP_USER", "").strip() or os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("IMAP_PASS", "").strip() or os.environ.get("SMTP_PASS", "").strip()
    return host, port, user, password


def owner_addresses() -> set[str]:
    values = {
        os.environ.get("EMAIL_TO", ""),
        os.environ.get("EMAIL_FROM", ""),
        os.environ.get("SMTP_USER", ""),
        os.environ.get("IMAP_USER", ""),
    }
    return {parseaddr(v)[1].lower() for v in values if parseaddr(v)[1]}


def imap_date(value: str) -> str:
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{value.day}-{months[value.month - 1]}-{value.year}"


def poll_imap(pending: list[dict], processed: set[str]) -> dict | None:
    """Return {'draft', 'decision', 'reply_key'} for the first matching reply."""
    host, port, user, password = imap_settings()
    if not user or not password:
        log("error: SMTP_USER/SMTP_PASS (or IMAP_USER/IMAP_PASS) are not set for reply checking")
        return None
    allowed = owner_addresses()
    if not allowed:
        log("error: EMAIL_TO/EMAIL_FROM are not set; cannot verify reply sender")
        return None

    from datetime import date as date_cls
    earliest = min(d.get("sent_at", "") for d in pending if d.get("sent_at")) or ""
    try:
        since_day = date_cls.fromisoformat(earliest[:10]) - timedelta(days=1)
    except ValueError:
        from datetime import datetime, timezone
        since_day = datetime.now(timezone.utc).date() - timedelta(days=7)
    since = imap_date(since_day)

    log(f"Checking {host}:{port} INBOX since {since} for replies...")
    mail = imaplib.IMAP4_SSL(host, port, timeout=30)
    try:
        mail.login(user, password)
        status, _ = mail.select("INBOX", readonly=True)
        if status != "OK":
            log("error: could not open INBOX")
            return None
        uid_list: list[bytes] = []
        seen_ids: set[bytes] = set()
        for addr in sorted(allowed):
            status, data = mail.search(None, "FROM", f'"{addr}"', "SINCE", since)
            if status != "OK" or not data:
                continue
            for token in (data[0] or b"").split():
                if token not in seen_ids:
                    seen_ids.add(token)
                    uid_list.append(token)
        for num in reversed(uid_list):
            status, fetched = mail.fetch(num, "(BODY.PEEK[])")
            if status != "OK":
                continue
            raw = None
            for chunk in fetched or []:
                if isinstance(chunk, tuple) and isinstance(chunk[1], (bytes, bytearray)):
                    raw = bytes(chunk[1])
                    break
            if not raw:
                continue
            msg = email.message_from_bytes(raw)
            from_addr = parseaddr(msg.get("From", ""))[1].lower()
            if from_addr not in allowed:
                continue
            reply_key = (msg.get("Message-ID") or "").strip()
            if not reply_key:
                reply_key = "sha256:" + hashlib.sha256(raw).hexdigest()[:32]
            if reply_key in processed:
                continue
            decision = parse_decision(extract_text(msg))
            if not decision:
                continue
            reply_headers = " ".join([
                str(msg.get("In-Reply-To") or ""),
                str(msg.get("References") or ""),
            ])
            matched = None
            for draft in pending:
                mid = draft.get("message_id") or ""
                if mid and mid in reply_headers:
                    matched = draft
                    break
            if matched is None:
                reply_subject = normalize_subject(msg.get("Subject", ""))
                for draft in pending:
                    if reply_subject == normalize_subject(draft.get("subject", "")):
                        matched = draft
                        break
            if matched is None:
                continue
            log(f"Found reply from {from_addr}: {decision} (draft {matched.get('issue_date')} rev {matched.get('revision')})")
            return {"draft": matched, "decision": decision, "reply_key": reply_key}
    finally:
        try:
            mail.logout()
        except Exception:
            pass
    return None


def run_step(script: str, *args: str) -> None:
    cmd = [sys.executable, str(SRC_DIR / script), *args]
    log("Running: " + " ".join(cmd[1:]))
    subprocess.run(cmd, check=True)


def regenerate_after_no(draft: dict) -> None:
    issue_date = draft["issue_date"]
    issue_path = ISSUES_DIR / f"{issue_date}.json"
    if not issue_path.exists():
        raise SystemExit(f"error: issue not found: {issue_path}")
    issue = read_json(issue_path)
    stories = [issue["lead"], *issue.get("stories", [])]
    added = add_rejected_stories(stories)
    log(f"Rejected {len(stories)} stories ({added} new URL(s)) from issue {issue_date}")
    run_step("collect.py", "--date", issue_date)
    run_step("enrich.py", "--date", issue_date)
    run_step("triage.py", "--date", issue_date)
    run_step("write_issue.py", "--date", issue_date, "--issue-date", issue_date)
    run_step("images.py", "--date", issue_date)
    run_step("build_site.py", "--date", issue_date)
    run_step("send_draft.py", "--date", issue_date)


def apply_decision(draft: dict, decision: str, reply_key: str, dry_run: bool) -> int:
    issue_date = draft["issue_date"]
    if decision == "approve":
        log(f"Decision: approve Issue {int(draft.get('issue_number') or 0):03d} ({issue_date})")
        if dry_run:
            print(f"Dry run: would publish {issue_date} and mark it approved.")
            return 0
        run_step("publish.py", "--date", issue_date)
        state = load_state()
        set_draft_status(state, issue_date, draft.get("message_id", ""), "published")
        if reply_key not in state["processed_replies"]:
            state["processed_replies"].append(reply_key)
        save_state(state)
        print(f"Published Issue {int(draft.get('issue_number') or 0):03d} ({issue_date}) after reply: approve")
        return 0

    if decision == "no":
        log(f"Decision: No for Issue {int(draft.get('issue_number') or 0):03d} ({issue_date}) — refetching")
        if dry_run:
            print(f"Dry run: would reject {issue_date}'s stories, refetch fresh ones and re-email.")
            return 0
        regenerate_after_no(draft)
        state = load_state()
        set_draft_status(state, issue_date, draft.get("message_id", ""), "rejected")
        if reply_key not in state["processed_replies"]:
            state["processed_replies"].append(reply_key)
        save_state(state)
        print(f"Rejected draft for {issue_date}; fresh draft emailed")
        return 0

    log(f"error: unknown decision {decision!r}")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Newsy: process approve/No email replies.")
    parser.add_argument("--decision", choices=["approve", "no"], default=None,
                        help="skip IMAP and apply this decision to the latest pending draft")
    parser.add_argument("--reply-key", default="manual-test", help="reply key for --decision runs")
    parser.add_argument("--dry-run", action="store_true", help="show the action without applying it")
    args = parser.parse_args(argv)

    load_env()
    state = load_state()
    pending = pending_drafts(state)
    if not pending:
        print("No Newsy draft is awaiting a reply.")
        return 0

    if args.decision:
        found = {"draft": pending[0], "decision": args.decision, "reply_key": args.reply_key}
    else:
        found = poll_imap(pending, set(state.get("processed_replies", [])))
        if not found:
            print("No matching approve/No reply found.")
            return 0
    return apply_decision(found["draft"], found["decision"], found["reply_key"], args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
