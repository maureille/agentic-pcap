"""Formatting, sorting, and portable path helpers."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any


def numeric(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value)
        except ValueError:
            return None
    return None


def number(value: Any, digits: int = 3) -> str:
    parsed = numeric(value)
    if parsed is None:
        return ""
    text = f"{parsed:.{digits}f}".rstrip("0").rstrip(".")
    return text or "0"


def pct(success: int, total: int) -> str:
    if total == 0:
        return "0.0%"
    return f"{success / total * 100:.1f}%"


def csv_value(value: Any) -> str:
    if isinstance(value, list):
        return ",".join(str(item) for item in value)
    if isinstance(value, float):
        return number(value, 6)
    if value is None:
        return ""
    return str(value)


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def resolve_path(value: str | None, *, default: Path | None = None) -> Path:
    if value is None:
        if default is None:
            raise ValueError("A path value is required.")
        return default.resolve()
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (Path.cwd() / path).resolve()


def portable_relative_path(path: Path, base: Path) -> str:
    """Return a POSIX path relative to ``base`` for portable artifacts."""

    return Path(os.path.relpath(path.resolve(), base.resolve())).as_posix()


def run_sort_key(value: str) -> tuple[int, str]:
    match = re.fullmatch(r"run(\d+)", value)
    return (int(match.group(1)), value) if match else (999999, value)


def prompt_sort_key(value: str) -> tuple[int, str]:
    match = re.match(r"^P(\d+)_", value)
    return (int(match.group(1)), value) if match else (999, value)
