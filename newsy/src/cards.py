#!/usr/bin/env python3
"""Newsy - cards.py (Milestone 5, no model calls).

Generates TLDR-style 1080x1080 social cards, one per story:
  - photo top (cropped from the local image)
  - bold Montserrat headline on near-black, with the key phrase in colour
  - "Source: ..." line, Newsy/Unstuck Street mark, "SEE MORE →"

Output: newsy/out/cards/<issue-date>/01-<story-id>.png ...
(and copied to the site by publish.py so they are easy to grab for LinkedIn).

Usage:
    python3 newsy/src/cards.py --date 2027-01-03
    python3 newsy/src/cards.py --date 2027-01-03 --out-dir newsy/out/cards
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from common import (
    DEFAULT_CONFIG,
    NEWSY_DIR,
    load_config,
    log,
    read_json,
    resolve_input,
)

FONT_DIR = NEWSY_DIR / "assets" / "fonts"
SIZE = 1080
PAD = 56
IMG_H = 510
BG = (13, 13, 15)
WHITE = (255, 255, 255)
GREY = (199, 197, 192)
DIM = (168, 166, 161)
ACCENTS = [
    (182, 240, 90),    # lime
    (199, 125, 255),   # violet
    (255, 176, 46),    # amber
    (91, 179, 255),    # sky
    (255, 107, 157),   # pink
    (110, 240, 194),   # mint
]


def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    path = FONT_DIR / f"Montserrat-{name}.ttf"
    if not path.exists():
        # Fallback so cards still build if fonts were not fetched.
        for fallback in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                         "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                         "/Library/Fonts/Arial Bold.ttf"):
            if Path(fallback).exists():
                return ImageFont.truetype(fallback, size)
        return ImageFont.load_default()
    return ImageFont.truetype(str(path), size)


def cover_crop(im: Image.Image, width: int, height: int) -> Image.Image:
    im = im.convert("RGB")
    src_ratio = im.width / im.height
    dst_ratio = width / height
    if src_ratio > dst_ratio:
        new_w = round(im.height * dst_ratio)
        left = (im.width - new_w) // 2
        im = im.crop((left, 0, left + new_w, im.height))
    else:
        new_h = round(im.width / dst_ratio)
        top = max(0, round((im.height - new_h) * 0.35))  # bias slightly to faces/top
        im = im.crop((0, top, im.width, top + new_h))
    return im.resize((width, height), Image.LANCZOS)


def word_styles(headline: str, highlight: str) -> list[tuple[str, bool]]:
    """Split headline into (word, is_highlighted)."""
    low = headline.lower()
    h_start = low.find(highlight.lower()) if highlight else -1
    h_end = h_start + len(highlight) if h_start >= 0 else -1
    out = []
    for m in re.finditer(r"\S+", headline):
        styled = h_start >= 0 and not (m.end() <= h_start or m.start() >= h_end)
        out.append((m.group(0), styled))
    return out


def wrap_styled(words: list[tuple[str, bool]], fnt: ImageFont.FreeTypeFont, max_width: int) -> list[list[tuple[str, bool]]]:
    space = fnt.getlength(" ")
    lines: list[list[tuple[str, bool]]] = []
    line: list[tuple[str, bool]] = []
    width = 0.0
    for word, styled in words:
        w = fnt.getlength(word)
        add = w if not line else space + w
        if line and width + add > max_width:
            lines.append(line)
            line = [(word, styled)]
            width = w
        else:
            line.append((word, styled))
            width += add
    if line:
        lines.append(line)
    return lines


def fit_headline(draw: ImageDraw.ImageDraw, headline: str, highlight: str,
                 max_width: int, max_height: int) -> tuple[ImageFont.FreeTypeFont, list[list[tuple[str, bool]]], int]:
    words = word_styles(headline, highlight)
    for size in range(62, 31, -2):
        fnt = font("Bold", size)
        lines = wrap_styled(words, fnt, max_width)
        line_h = int(size * 1.2)
        if len(lines) <= 4 and len(lines) * line_h <= max_height:
            return fnt, lines, line_h
    size = 32
    fnt = font("Bold", size)
    return fnt, wrap_styled(words, fnt, max_width), int(size * 1.2)


def make_card(story: dict, index: int, issue: dict, out_path: Path) -> Path:
    accent = ACCENTS[(index - 1) % len(ACCENTS)]
    card = Image.new("RGB", (SIZE, SIZE), BG)
    draw = ImageDraw.Draw(card)

    # Photo (or a quiet branded placeholder when no image is available).
    image_path = None
    if story.get("local_image"):
        candidate = NEWSY_DIR / story["local_image"]
        if candidate.exists():
            image_path = candidate
    if image_path:
        with Image.open(image_path) as im:
            photo = cover_crop(im, SIZE, IMG_H)
        card.paste(photo, (0, 0))
    else:
        draw.rectangle((0, 0, SIZE, IMG_H), fill=(32, 32, 36))
        ph = font("SemiBold", 28)
        label = "THE UNSTUCK STREET"
        tw = draw.textlength(label, font=ph)
        draw.text(((SIZE - tw) / 2, IMG_H / 2 - 16), label, font=ph, fill=(120, 118, 113))

    # Service line + footer geometry.
    footer_baseline = SIZE - 44
    source_y = SIZE - 138
    headline_top = IMG_H + 52
    max_text_h = source_y - 24 - headline_top
    max_width = SIZE - 2 * PAD

    headline = (story.get("card_headline") or story.get("headline") or "").strip()
    highlight = (story.get("card_highlight") or "").strip()
    fnt, lines, line_h = fit_headline(draw, headline, highlight, max_width, max_text_h)

    y = headline_top
    space = fnt.getlength(" ")
    for line in lines:
        x = float(PAD)
        for word, styled in line:
            color = accent if styled else WHITE
            draw.text((x, y), word, font=fnt, fill=color)
            x += fnt.getlength(word) + space
        y += line_h

    # Source line.
    source = (story.get("image_credit") or {}).get("source") or story.get("source") or ""
    src_font = font("SemiBold", 25)
    draw.text((PAD, source_y), f"Source: {source}", font=src_font, fill=DIM)

    # Footer: brand left, SEE MORE → right.
    brand_bold = font("ExtraBold", 30)
    brand_thin = font("Medium", 20)
    brand_x = PAD
    draw.text((brand_x, footer_baseline - 30), "NEWSY", font=brand_bold, fill=WHITE)
    brand_w = draw.textlength("NEWSY", font=brand_bold)
    draw.text((brand_x + brand_w + 14, footer_baseline - 23), "· THE UNSTUCK STREET",
              font=brand_thin, fill=GREY)

    cta_font = font("SemiBold", 24)
    cta = "SEE MORE →"
    cta_w = draw.textlength(cta, font=cta_font)
    draw.text((SIZE - PAD - cta_w, footer_baseline - 25), cta, font=cta_font, fill=GREY)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    card.save(out_path, "PNG", optimize=True)
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Newsy: render TLDR-style social cards.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--date", default=None, help="issue date YYYY-MM-DD (default: today or newest)")
    parser.add_argument("--issue", type=Path, default=None, help="explicit issue JSON path")
    parser.add_argument("--out-dir", type=Path, default=NEWSY_DIR / "out" / "cards")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    issue_path = args.issue or resolve_input(args.date, NEWSY_DIR / "data" / "issues", config, "issue")
    issue = read_json(issue_path)
    issue_date = issue.get("issue_date") or issue_path.stem
    stories = [issue["lead"], *issue.get("stories", [])]
    out_dir = args.out_dir / issue_date

    paths = []
    for n, story in enumerate(stories, 1):
        name = f"{n:02d}-{story['id']}.png"
        path = make_card(story, n, issue, out_dir / name)
        paths.append(path)
        print(f"card {n:02d}: {path.relative_to(NEWSY_DIR)}  — {story.get('card_headline', '')}")
    print(f"Wrote {len(paths)} card(s) to {out_dir.relative_to(NEWSY_DIR)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
