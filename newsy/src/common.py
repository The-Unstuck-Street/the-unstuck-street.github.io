"""Shared helpers for Newsy scripts (M2+)."""
from __future__ import annotations

import json
import os
import re
import ssl
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import certifi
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


def clip(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",.;:—-") + "…"


GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())


def call_gemini_json(
    model: str,
    api_key: str,
    system_prompt: str,
    user_prompt: str,
    response_schema: dict,
    *,
    temperature: float = 0.3,
    max_output_tokens: int = 8192,
    thinking_budget: int | None = None,
    max_attempts: int = 3,
    timeout: int = 180,
) -> tuple[dict, dict]:
    """One generateContent call forced to JSON matching response_schema.

    Returns (parsed_json, usage_metadata). Exits with a clear message on failure.
    """
    url = GEMINI_ENDPOINT.format(model=model)
    generation_config = {
        "responseMimeType": "application/json",
        "responseSchema": response_schema,
        "temperature": float(temperature),
        "maxOutputTokens": int(max_output_tokens),
    }
    if thinking_budget is not None:
        generation_config["thinkingConfig"] = {"thinkingBudget": int(thinking_budget)}
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": generation_config,
    }
    data = json.dumps(payload).encode("utf-8")
    attempts = max(1, int(max_attempts))
    last_error = "unknown error"
    body: dict = {}
    for attempt in range(attempts):
        req = Request(url, data=data, method="POST", headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        })
        try:
            with urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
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
    candidate = candidates[0]
    parts = (candidate.get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts).strip()
    finish = candidate.get("finishReason", "unknown")
    if not text:
        raise SystemExit(f"error: Gemini returned empty text (finishReason={finish})")
    if finish == "MAX_TOKENS":
        raise SystemExit("error: Gemini output hit max_output_tokens; raise it in config.yaml")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"error: Gemini returned invalid JSON ({exc}): {text[:300]}")
    return parsed, (body.get("usageMetadata") or {})
