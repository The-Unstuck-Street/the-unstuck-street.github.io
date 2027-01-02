#!/usr/bin/env python3
"""Newsy - send_draft.py (Milestone 5/6, no model calls).

Emails the built draft issue to the reviewer (YOU) for approval. Nothing is
published to /news/ by this script — publish.py only runs after you approve.

The email contains:
  - the full one-page newspaper as the HTML body (images embedded inline)
  - the plain-text preview
  - every LinkedIn card attached as a PNG
  - a link to the "Publish Newsy issue" GitHub Actions workflow (if a repo URL is known)

Config comes from the environment / newsy/.env:
    EMAIL_TO        recipient (your email)
    EMAIL_FROM      sender (defaults to SMTP_USER)
    SMTP_HOST       default smtp.gmail.com
    SMTP_PORT       default 587 (STARTTLS)
    SMTP_USER       SMTP username (e.g. your Gmail address)
    SMTP_PASS       SMTP password / Gmail app password
    GITHUB_REPOSITORY optional "owner/repo" (else read from git remote)

Usage:
    python3 newsy/src/send_draft.py --date 2027-01-03 --dry-run
    python3 newsy/src/send_draft.py --date 2027-01-03
"""
from __future__ import annotations

import argparse
import mimetypes
import os
import re
import smtplib
import subprocess
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from common import (
    DEFAULT_CONFIG,
    NEWSY_DIR,
    load_config,
    load_env,
    log,
    read_json,
    resolve_input,
    show_path,
)
from build_site import build_draft, long_date

REPO_ROOT = NEWSY_DIR.parent


def github_repo() -> str:
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if repo:
        return repo
    try:
        url = subprocess.check_output(
            ["git", "-C", str(REPO_ROOT), "remote", "get-url", "origin"],
            stderr=subprocess.DEVNULL, text=True, timeout=5,
        ).strip()
    except Exception:
        return ""
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+)(?:\.git)?$", url)
    return m.group(1) if m else ""


def publish_url(repo: str) -> str:
    if not repo:
        return ""
    return f"https://github.com/{repo}/actions/workflows/newsy-publish.yml"


def build_email(issue: dict, build_dir: Path, to_addr: str, from_addr: str) -> EmailMessage:
    issue_date = issue["issue_date"]
    issue_no = int(issue.get("issue_number") or 0)
    html_path = build_dir / "news" / "index.html"
    html = html_path.read_text(encoding="utf-8")
    preview_path = build_dir / "preview.txt"
    preview_text = preview_path.read_text(encoding="utf-8") if preview_path.exists() else ""

    msg = EmailMessage()
    msg["Subject"] = f"Newsy draft for approval — Issue {issue_no:03d} — {long_date(issue_date)}"
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="newsy.local")
    msg.set_content(
        "Newsy draft for approval — Issue {n:03d} — {date}\n\n"
        "Review the HTML version of this email for the full newspaper preview.\n"
        "Approve by running the Publish Newsy issue workflow: {url}\n\n"
        "---\n\n{preview}\n".format(
            n=issue_no, date=long_date(issue_date),
            url=publish_url(github_repo()) or "(GitHub Actions → Publish Newsy issue)",
            preview=preview_text,
        )
    )

    # Inline story images as CID attachments so the newspaper renders in email.
    images = []
    for story in [issue["lead"], *issue.get("stories", [])]:
        local = story.get("local_image")
        if not local:
            continue
        src = NEWSY_DIR / local
        if not src.exists():
            continue
        cid = f"story-{story['id']}@newsy"
        # Replace the relative web asset path used in the newspaper HTML.
        rel = f"assets/{issue_date}/{story['id']}.jpg"
        html = html.replace(f'src="{rel}"', f'src="cid:{cid}"')
        images.append((cid, src))

    banner = (
        f'<div style="background:#0d0d0f;color:#fff;font:600 13px/1.5 Montserrat,Arial,sans-serif;'
        f'padding:14px 20px;text-align:center;letter-spacing:.04em;">'
        f'DRAFT FOR APPROVAL — Issue {issue_no:03d} · {long_date(issue_date)} — '
        f'not yet published'
        + (f' · <a href="{publish_url(github_repo())}" style="color:#b6f05a;">Approve &amp; publish →</a>'
           if github_repo() else '')
        + '</div>'
    )
    html = html.replace("<body>", "<body>\n" + banner, 1)
    msg.add_alternative(html, subtype="html")
    html_part = msg.get_payload()[-1]

    for cid, src in images:
        data = src.read_bytes()
        html_part.add_related(
            data, maintype="image", subtype="jpeg", cid=f"<{cid}>",
            filename=src.name, disposition="inline",
        )

    # Attach the LinkedIn cards for posting.
    card_dir = build_dir / "cards" / issue_date
    if card_dir.exists():
        for card in sorted(card_dir.glob("*.png")):
            ctype, _ = mimetypes.guess_type(card.name)
            maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
            msg.add_attachment(
                card.read_bytes(), maintype=maintype, subtype=subtype, filename=card.name,
            )
    return msg


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Newsy: email the draft issue for approval.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--date", default=None, help="issue date YYYY-MM-DD (default: today or newest)")
    parser.add_argument("--issue", type=Path, default=None)
    parser.add_argument("--build-dir", type=Path, default=None, help="reuse an existing draft build")
    parser.add_argument("--to", default=None, help="override EMAIL_TO")
    parser.add_argument("--dry-run", action="store_true", help="write the email HTML locally instead of sending")
    args = parser.parse_args(argv)

    load_env()
    config = load_config(args.config)
    issue_path = args.issue or resolve_input(args.date, NEWSY_DIR / "data" / "issues", config, "issue")
    issue = read_json(issue_path)
    issue_date = issue["issue_date"]

    if args.build_dir:
        build_dir = args.build_dir
    else:
        build_dir = NEWSY_DIR / "out" / "build" / issue_date
        if not (build_dir / "news" / "index.html").exists():
            build_draft(issue_path, build_dir, config)

    smtp_user = os.environ.get("SMTP_USER", "").strip()
    to_addr = args.to or os.environ.get("EMAIL_TO", "").strip() or smtp_user
    if not to_addr:
        to_addr = "preview@localhost" if args.dry_run else ""
    if not to_addr:
        log("error: EMAIL_TO (or SMTP_USER) is not set (recipient address)")
        return 1
    from_addr = os.environ.get("EMAIL_FROM", "").strip() or smtp_user or "newsy@localhost"
    msg = build_email(issue, build_dir, to_addr, from_addr)

    if args.dry_run:
        out = build_dir / "email-preview.html"
        html_part = msg.get_body(preferencelist=("html",))
        out.write_text(html_part.get_content() if html_part else "", encoding="utf-8")
        attachments = [p.get_filename() for p in msg.iter_attachments()]
        print(f"Dry run: issue {int(issue.get('issue_number') or 0):03d} ({issue_date})")
        print(f"Would email {to_addr} with {len(attachments)} attachment(s): {', '.join(attachments)}")
        print(f"Email preview HTML: {show_path(out)}")
        return 0

    host = os.environ.get("SMTP_HOST", "smtp.gmail.com").strip()
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    if not user or not password:
        log("error: SMTP_USER and SMTP_PASS are not set (use a Gmail app password, for example)")
        return 1

    log(f"Sending draft email to {to_addr} via {host}:{port} ...")
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=30) as server:
            server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as server:
            server.starttls()
            server.login(user, password)
            server.send_message(msg)
    print(f"Sent draft email for Issue {int(issue.get('issue_number') or 0):03d} ({issue_date}) to {to_addr}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
