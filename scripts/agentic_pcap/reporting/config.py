"""Reporting configuration loading and mutable runtime state."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..paths import PROJECT_ROOT
from ..runs import (
    expected_answers_by_run,
    expected_attacks_by_run,
    normalize_run_id,
)

RUN_ROOT = PROJECT_ROOT / "runs"
MODEL_METADATA_PATH = PROJECT_ROOT / "config" / "model_metadata.json"
PRICING_PRESETS_PATH = PROJECT_ROOT / "config" / "pricing_presets.json"
RUN_CATEGORIES_PATH = PROJECT_ROOT / "config" / "benchmark_run_categories.json"
PROMPT_VARIANT_ROOT = PROJECT_ROOT / "prompts" / "variants"
CONFIG_REPOSITORY_URL = (
    "https://github.com/maureille/agentic-pcap/tree/main/config"
)
UNLABELED_RUN_CATEGORY = {"id": "unlabeled", "label": "Unlabeled"}
MODEL_REF_ALIASES: dict[str, str] = {}
EXPECTED_ATTACKS = expected_attacks_by_run()
EXPECTED_ANSWERS = expected_answers_by_run()


def normalize_param_count(
    value: Any,
    *,
    path: Path,
    model_ref: str,
    field: str,
) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(
            f"{path}: {model_ref}.{field} must be a number or null, not a boolean"
        )
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        normalized = value.strip().replace(",", ".")
        if not normalized:
            return None
        try:
            return float(normalized)
        except ValueError as exc:
            raise ValueError(
                f"{path}: {model_ref}.{field} must be a number, null, or numeric string"
            ) from exc
    raise ValueError(f"{path}: {model_ref}.{field} must be a number or null")


def read_model_metadata(path: Path | None = None) -> dict[str, Any]:
    path = MODEL_METADATA_PATH if path is None else path
    if not path.exists():
        return {"models": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"{path}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    except OSError as exc:
        raise ValueError(f"{path}: unable to read model metadata: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path}: top-level value must be an object")
    models = data.get("models")
    if not isinstance(models, dict):
        raise ValueError(f"{path}: expected a top-level 'models' object")
    normalized: dict[str, Any] = {}
    for model_ref, metadata in models.items():
        if not isinstance(model_ref, str) or not model_ref:
            raise ValueError(f"{path}: model keys must be non-empty strings")
        if not isinstance(metadata, dict):
            raise ValueError(f"{path}: metadata for {model_ref} must be an object")
        normalized[model_ref] = {
            "totalParamsB": normalize_param_count(
                metadata.get("totalParamsB"),
                path=path,
                model_ref=model_ref,
                field="totalParamsB",
            ),
            "activeParamsB": normalize_param_count(
                metadata.get("activeParamsB"),
                path=path,
                model_ref=model_ref,
                field="activeParamsB",
            ),
        }
    aliases = data.get("modelRefAliases", {})
    if aliases is None:
        aliases = {}
    if not isinstance(aliases, dict):
        raise ValueError(f"{path}: 'modelRefAliases' must be an object when present")
    normalized_aliases: dict[str, str] = {}
    for source, target in aliases.items():
        if not isinstance(source, str) or not source:
            raise ValueError(f"{path}: modelRefAliases keys must be non-empty strings")
        if not isinstance(target, str) or not target:
            raise ValueError(
                f"{path}: modelRefAliases.{source} must be a non-empty string"
            )
        normalized_aliases[source] = target
    return {"models": normalized, "modelRefAliases": normalized_aliases}


def canonical_model_ref(model_ref: str) -> str:
    seen: set[str] = set()
    current = model_ref
    while current in MODEL_REF_ALIASES:
        if current in seen:
            chain = " -> ".join([*seen, current])
            raise ValueError(f"modelRefAliases contains a cycle: {chain}")
        seen.add(current)
        current = MODEL_REF_ALIASES[current]
    return current


def canonical_model_identity(provider: str, model: str) -> tuple[str, str, str]:
    model_ref = f"{provider}/{model}" if provider and model else model
    canonical_ref = canonical_model_ref(model_ref)
    if canonical_ref != model_ref and "/" in canonical_ref:
        canonical_provider, canonical_model = canonical_ref.split("/", 1)
        return canonical_provider, canonical_model, canonical_ref
    return provider, model, canonical_ref


def normalize_price(
    value: Any,
    *,
    path: Path,
    preset_id: str,
    field: str,
) -> float:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{path}: pricing preset {preset_id}.{field} must be a number")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().replace(",", "."))
        except ValueError as exc:
            raise ValueError(
                f"{path}: pricing preset {preset_id}.{field} must be a number"
            ) from exc
    raise ValueError(f"{path}: pricing preset {preset_id}.{field} must be a number")


def read_pricing_presets(path: Path | None = None) -> dict[str, Any]:
    path = PRICING_PRESETS_PATH if path is None else path
    if not path.exists():
        return {"presets": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"{path}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    except OSError as exc:
        raise ValueError(f"{path}: unable to read pricing presets: {exc}") from exc
    presets = data.get("presets") if isinstance(data, dict) else None
    if not isinstance(presets, list):
        raise ValueError(f"{path}: expected a top-level 'presets' list")
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in presets:
        if not isinstance(item, dict):
            raise ValueError(f"{path}: each pricing preset must be an object")
        preset_id = item.get("id")
        if not isinstance(preset_id, str) or not preset_id:
            raise ValueError(f"{path}: each pricing preset needs a non-empty id")
        if preset_id in seen:
            raise ValueError(f"{path}: duplicate pricing preset id {preset_id}")
        seen.add(preset_id)
        rates = item.get("rates")
        if not isinstance(rates, dict):
            raise ValueError(f"{path}: pricing preset {preset_id} needs a rates object")
        normalized.append(
            {
                "id": preset_id,
                "group": str(item.get("group") or "Other"),
                "label": str(item.get("label") or preset_id),
                "note": str(item.get("note") or ""),
                "rates": {
                    "input": normalize_price(
                        rates.get("input"),
                        path=path,
                        preset_id=preset_id,
                        field="input",
                    ),
                    "cacheRead": normalize_price(
                        rates.get("cacheRead"),
                        path=path,
                        preset_id=preset_id,
                        field="cacheRead",
                    ),
                    "cacheWrite": normalize_price(
                        rates.get("cacheWrite"),
                        path=path,
                        preset_id=preset_id,
                        field="cacheWrite",
                    ),
                    "output": normalize_price(
                        rates.get("output"),
                        path=path,
                        preset_id=preset_id,
                        field="output",
                    ),
                },
            }
        )
    return {"presets": normalized}


def expand_category_run(
    value: Any,
    *,
    path: Path,
    category_id: str,
) -> list[int]:
    if isinstance(value, bool) or value is None:
        raise ValueError(
            f"{path}: category {category_id} has an invalid run entry {value!r}"
        )
    if isinstance(value, int):
        return [value]
    if not isinstance(value, str):
        raise ValueError(
            f"{path}: category {category_id} run entries must be integers or strings"
        )
    text = value.strip()
    if not text:
        raise ValueError(f"{path}: category {category_id} has an empty run entry")
    if "-" not in text:
        return [normalize_run_id(text)]
    start_text, end_text = [part.strip() for part in text.split("-", 1)]
    start = normalize_run_id(start_text)
    end = normalize_run_id(end_text)
    if end < start:
        raise ValueError(
            f"{path}: category {category_id} range {value!r} ends before it starts"
        )
    return list(range(start, end + 1))


def read_run_categories(path: Path | None = None) -> dict[str, Any]:
    path = RUN_CATEGORIES_PATH if path is None else path
    if not path.exists():
        return {"categories": [UNLABELED_RUN_CATEGORY], "byRun": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"{path}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    except OSError as exc:
        raise ValueError(f"{path}: unable to read run categories: {exc}") from exc
    categories = data.get("categories") if isinstance(data, dict) else None
    if not isinstance(categories, list):
        raise ValueError(f"{path}: expected a top-level 'categories' list")

    normalized: list[dict[str, str]] = []
    by_run: dict[int, list[dict[str, str]]] = defaultdict(list)
    seen_ids: set[str] = set()
    for item in categories:
        if not isinstance(item, dict):
            raise ValueError(f"{path}: each run category must be an object")
        category_id = item.get("id")
        if not isinstance(category_id, str) or not category_id.strip():
            raise ValueError(f"{path}: each run category needs a non-empty id")
        category_id = category_id.strip()
        if category_id in seen_ids:
            raise ValueError(f"{path}: duplicate run category id {category_id}")
        seen_ids.add(category_id)
        label = item.get("label")
        if not isinstance(label, str) or not label.strip():
            raise ValueError(
                f"{path}: run category {category_id} needs a non-empty label"
            )
        runs = item.get("runs")
        if not isinstance(runs, list):
            raise ValueError(f"{path}: run category {category_id} needs a runs list")
        category = {"id": category_id, "label": label.strip()}
        normalized.append(category)
        category_run_ids: set[int] = set()
        for run_entry in runs:
            for run_id in expand_category_run(
                run_entry,
                path=path,
                category_id=category_id,
            ):
                category_run_ids.add(run_id)
        for run_id in sorted(category_run_ids):
            by_run[run_id].append(category)

    if not normalized:
        normalized = [UNLABELED_RUN_CATEGORY]
    return {"categories": normalized, "byRun": dict(sorted(by_run.items()))}


RUN_CATEGORIES = read_run_categories()


def prompt_variant_sort_key(value: str) -> tuple[int, str]:
    match = re.match(r"^P(\d+)_", value)
    return (int(match.group(1)), value) if match else (999, value)


def available_prompt_variants(root: Path | None = None) -> list[str]:
    root = PROMPT_VARIANT_ROOT if root is None else root
    if not root.is_dir():
        return []
    return sorted(
        [
            path.name
            for path in root.iterdir()
            if path.is_dir() and path.name.startswith("P")
        ],
        key=prompt_variant_sort_key,
    )


def expected_scope(
    *,
    config_dir: Path | None = None,
    prompt_variant_root: Path | None = None,
) -> dict[str, Any]:
    config_dir = RUN_CATEGORIES_PATH.parent if config_dir is None else config_dir
    benchmark_runs_path = config_dir / "benchmark_runs.csv"
    categories_path = config_dir / "benchmark_run_categories.json"
    expected_attacks = expected_attacks_by_run(benchmark_runs_path)
    run_ids = list(expected_attacks)
    prompt_variants = available_prompt_variants(prompt_variant_root)
    categories = read_run_categories(categories_path)
    run_id_set = set(run_ids)
    category_items = []
    for category in categories["categories"]:
        category_run_ids = [
            run_id
            for run_id, run_categories in categories["byRun"].items()
            if run_id in run_id_set
            and any(item["id"] == category["id"] for item in run_categories)
        ]
        category_items.append(
            {
                "id": category["id"],
                "label": category["label"],
                "runIds": sorted(category_run_ids),
            }
        )

    return {
        "runIds": run_ids,
        "promptVariants": prompt_variants,
        "runs": [
            {
                "runId": run_id,
                "label": f"run{run_id}",
                "expectedAttack": expected_attacks[run_id],
                "hasAttack": expected_attacks[run_id] != "No attack detected",
            }
            for run_id in run_ids
        ],
        "categories": category_items,
    }


def categories_for_run(run_id: int | None) -> list[dict[str, str]]:
    if run_id is None:
        return [UNLABELED_RUN_CATEGORY]
    return RUN_CATEGORIES["byRun"].get(run_id, [UNLABELED_RUN_CATEGORY])


def configure_paths(config_dir: Path) -> None:
    """Point all reporting configuration state at ``config_dir``."""

    global EXPECTED_ATTACKS
    global EXPECTED_ANSWERS
    global MODEL_METADATA_PATH
    global MODEL_REF_ALIASES
    global PRICING_PRESETS_PATH
    global RUN_CATEGORIES
    global RUN_CATEGORIES_PATH

    MODEL_METADATA_PATH = config_dir / "model_metadata.json"
    PRICING_PRESETS_PATH = config_dir / "pricing_presets.json"
    RUN_CATEGORIES_PATH = config_dir / "benchmark_run_categories.json"
    MODEL_REF_ALIASES = read_model_metadata(MODEL_METADATA_PATH)["modelRefAliases"]
    EXPECTED_ATTACKS = expected_attacks_by_run(config_dir / "benchmark_runs.csv")
    EXPECTED_ANSWERS = expected_answers_by_run(config_dir / "benchmark_runs.csv")
    RUN_CATEGORIES = read_run_categories(RUN_CATEGORIES_PATH)
