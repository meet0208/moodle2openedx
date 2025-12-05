"""Utility helpers reused across the converter modules."""
from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

NULL_TOKEN = "$@NULL@$"


def slugify(value: str, fallback: str = "course") -> str:
    value = value or ""
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    value = value.strip("-")
    return value or fallback


def clean_null_token(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    value = value.strip()
    if value == NULL_TOKEN:
        return None
    return value


def format_optional_timestamp(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    try:
        timestamp = int(token)
        return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()
    except (ValueError, OSError):
        return None


def fallback_name(source_dir: Path) -> str:
    return source_dir.name.replace("-", " ").replace("_", " ") or "course"


def unescape_html(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    return html.unescape(value.strip())
