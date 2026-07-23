#!/usr/bin/env python3
"""Load benchmark run-to-attack mappings."""

from __future__ import annotations

import csv
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MAPPING_PATH = PROJECT_ROOT / "config" / "benchmark_runs.csv"
ATTACK_RE = re.compile(r"^(?:Attack\s*)?([1-9]|10|11)(?:\s+detected)?$", re.IGNORECASE)
NO_ATTACK_LABEL = "No attack detected"
NO_ATTACK_RE = re.compile(r"^No\s+attack\s+detected$", re.IGNORECASE)
RUN_RANGE_SEPARATOR = "-"


def normalize_run_id(value: str | int) -> int:
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text.lower().startswith("run"):
        text = text[3:]
    if not text.isdigit():
        raise ValueError(f"Invalid run id: {value!r}")
    return int(text)


def parse_run_selection(
    value: str, *, all_run_ids: list[int] | None = None
) -> list[int]:
    text = value.strip()
    if text.lower() == "all":
        return configured_run_ids() if all_run_ids is None else list(all_run_ids)

    run_ids: list[int] = []
    seen: set[int] = set()
    for raw_item in text.split(","):
        item = raw_item.strip()
        if not item:
            continue

        if RUN_RANGE_SEPARATOR in item:
            start_text, separator, end_text = item.partition(RUN_RANGE_SEPARATOR)
            if RUN_RANGE_SEPARATOR in end_text:
                raise ValueError(f"Invalid run range: {item!r}")
            if not separator or not start_text.strip() or not end_text.strip():
                raise ValueError(f"Invalid run range: {item!r}")
            start = normalize_run_id(start_text)
            end = normalize_run_id(end_text)
            if start > end:
                raise ValueError(f"Invalid run range {item!r}: start must be <= end")
            selected = range(start, end + 1)
        else:
            selected = [normalize_run_id(item)]

        for run_id in selected:
            if run_id not in seen:
                run_ids.append(run_id)
                seen.add(run_id)

    if not run_ids:
        raise ValueError("No run ids selected")
    return run_ids


def normalize_attack(value: str | int) -> str:
    text = str(value).strip()
    if NO_ATTACK_RE.fullmatch(text):
        return NO_ATTACK_LABEL
    match = ATTACK_RE.fullmatch(text)
    if not match:
        raise ValueError(
            f"Invalid expected attack {value!r}. Use an integer from 1 to 11 "
            "or a label such as 'Attack 11'. Use 'No attack detected' for "
            "benign captures."
        )
    return f"Attack {int(match.group(1))}"


def load_run_mappings(path: Path = DEFAULT_MAPPING_PATH) -> dict[int, str]:
    if not path.exists():
        raise FileNotFoundError(f"Missing benchmark run mapping file: {path}")

    mappings: dict[int, str] = {}
    with path.open("r", encoding="utf-8", newline="") as mapping_file:
        reader = csv.DictReader(mapping_file)
        required_fields = {"runId", "expectedAttack"}
        missing_fields = required_fields.difference(reader.fieldnames or [])
        if missing_fields:
            missing = ", ".join(sorted(missing_fields))
            raise ValueError(f"Missing required mapping columns in {path}: {missing}")

        for line_number, row in enumerate(reader, start=2):
            if not row or not any((value or "").strip() for value in row.values()):
                continue
            run_id = normalize_run_id(row.get("runId", ""))
            expected_attack = normalize_attack(row.get("expectedAttack", ""))
            if run_id in mappings:
                raise ValueError(
                    f"Duplicate run id in {path} at line {line_number}: {run_id}"
                )
            mappings[run_id] = expected_attack

    if not mappings:
        raise ValueError(f"No benchmark runs configured in {path}")
    return dict(sorted(mappings.items()))


def configured_run_ids(path: Path = DEFAULT_MAPPING_PATH) -> list[int]:
    return list(load_run_mappings(path).keys())


def expected_attacks_by_run(path: Path = DEFAULT_MAPPING_PATH) -> dict[int, str]:
    return load_run_mappings(path)


def expected_attacks_by_run_label(path: Path = DEFAULT_MAPPING_PATH) -> dict[str, str]:
    return {
        f"run{run_id}": attack for run_id, attack in load_run_mappings(path).items()
    }


def expected_answers_by_run(path: Path = DEFAULT_MAPPING_PATH) -> dict[int, str]:
    return {
        run_id: (
            NO_ATTACK_LABEL
            if expected_attack == NO_ATTACK_LABEL
            else f"{expected_attack} detected"
        )
        for run_id, expected_attack in load_run_mappings(path).items()
    }
