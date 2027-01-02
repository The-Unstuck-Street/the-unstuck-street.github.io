"""Shared helpers for Newsy scripts (M2+)."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

SRC_DIR = Path(__file__).resolve().parent
NEWSY_DIR = SRC_DIR.parent
DATA_DIR = NEWSY_DIR / "data"
DEFAULT_CONFIG = NEWSY_DIR / "config.yaml"
ENV_PATH = NEWSY_DIR / ".env"


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def load_env(path: Path = ENV_PATH) -> None:
    """Load KEY=VALUE pairs from newsy/.env without overriding real env vars."""
    if not path.exists():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        log(f"warning: could not read {path}: {exc}")
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def load_config(path: Path = DEFAULT_CONFIG) -> dict:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        raise SystemExit(f"error: config not found: {path}")
    except yaml.YAMLError as exc:
        raise SystemExit(f"error: invalid YAML in {path}: {exc}")


def get_timezone(config: dict):
    tz_name = config.get("timezone", "UTC")
    try:
        return ZoneInfo(tz_name)
    except Exception:
        log(f"warning: unknown timezone {tz_name!r}; using UTC")
        return timezone.utc


def today_in_tz(config: dict) -> str:
    return datetime.now(timezone.utc).astimezone(get_timezone(config)).date().isoformat()


def latest_file(directory: Path) -> Path | None:
    """Newest YYYY-MM-DD.json in directory, or None."""
    if not directory.exists():
        return None
    files = sorted(directory.glob("*.json"))
    return files[-1] if files else None


def resolve_input(date: str | None, directory: Path, config: dict, label: str) -> Path:
    """Pick DATE.json in directory; default to today's, else the newest available."""
    if date:
        path = directory / f"{date}.json"
        if not path.exists():
            raise SystemExit(f"error: {label} file not found: {path}")
        return path
    today = directory / f"{today_in_tz(config)}.json"
    if today.exists():
        return today
    newest = latest_file(directory)
    if newest is None:
        raise SystemExit(f"error: no {label} files in {directory}")
    log(f"note: no {label} for today; using newest: {newest.name}")
    return newest


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"error: file not found: {path}")
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"error: could not read {path}: {exc}")


def write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def show_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(path)
