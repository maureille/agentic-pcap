"""Build benchmark CSV metrics and dashboards from run artifacts."""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
from collections import defaultdict
from pathlib import Path
from statistics import mean
from typing import Any

from .dashboard import render_dashboard
from .runs import (
    expected_answers_by_run,
    expected_attacks_by_run,
    normalize_run_id,
)
from .variant_report import render_html as render_variant_html

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUN_ROOT = PROJECT_ROOT / "runs"
MODEL_METADATA_PATH = PROJECT_ROOT / "config" / "model_metadata.json"
PRICING_PRESETS_PATH = PROJECT_ROOT / "config" / "pricing_presets.json"
RUN_CATEGORIES_PATH = PROJECT_ROOT / "config" / "benchmark_run_categories.json"
CONFIG_REPOSITORY_URL = "https://github.com/maureille/agentic-pcap/tree/main/config"
MODEL_REF_ALIASES: dict[str, str] = {}
PROMPT_VARIANT_ROOT = PROJECT_ROOT / "prompts" / "variants"
UNLABELED_RUN_CATEGORY = {"id": "unlabeled", "label": "Unlabeled"}
STATUS_SUMMARY_FIELDS = [
    "successCount",
    "successRate",
    "notDetectedCount",
    "notDetectedRate",
    "wrongCount",
    "wrongRate",
    "noConclusionCount",
    "noConclusionRate",
]
AGGREGATE_METRIC_FIELDS = [
    "investigationCount",
    *STATUS_SUMMARY_FIELDS,
    "totalModelCallCount",
    "averageModelRequests",
    "averageTaskDurationSeconds",
    "averageEstimatedProcessingSeconds",
]
EXPECTED_ATTACKS = expected_attacks_by_run()
EXPECTED_ANSWERS = expected_answers_by_run()
REASONING_MODE_ORDER = {"no_thinking": 0, "thinking": 1}
TOKEN_FIELDS = [
    "input",
    "output",
    "reasoning",
    "cacheRead",
    "providerCacheRead",
    "cacheWrite",
    "total",
]
COMMERCIAL_TOKEN_PROVIDERS = {"google", "openai", "anthropic"}

BATCH_FIELDS = [
    "timestamp",
    "batchName",
    "provider",
    "model",
    "modelRef",
    "modelOutputDirectory",
    "batchDirectory",
    "promptVariants",
    "reasoningModes",
    "opencodeVariant",
    "opencodeThinking",
    "runCount",
    "taskCount",
    "completedInvestigationCount",
    "concludedInvestigationCount",
    "schedulerMode",
    "configuredMaxWorkers",
    "distinctPcapWorkspaceCount",
    "maxActiveInvestigationCount",
    "averageActiveInvestigationCount",
    "workerUtilizationPercent",
    "pcapWorkspaceUtilizationPercent",
    "idleWorkerSecondsWithPendingWork",
    "workspaceLockBlockedSeconds",
    "totalWorkspaceLockWaitSeconds",
    "totalWorkspacePreparationSeconds",
    "totalOpenCodeSessionSeconds",
    "totalPostprocessingSeconds",
    "totalModelStepSeconds",
    "totalToolExecutionSeconds",
    *STATUS_SUMMARY_FIELDS,
    "rawBatchDurationSeconds",
    "batchDurationAdjustmentSeconds",
    "batchDurationAdjustmentReason",
    "batchDurationSeconds",
    "rawTotalModelCallCount",
    "batchModelCallAdjustment",
    "batchModelCallAdjustmentReason",
    "totalModelCallCount",
    "totalToolCallCount",
    "averageSecondsPerModelRequest",
    "averageRequestsPerInvestigation",
    "estimatedSecondsPerInvestigation",
    "tokenizedInvestigationCount",
    "totalInputTokens",
    "totalOutputTokens",
    "totalReasoningTokens",
    "totalCacheReadTokens",
    "totalProviderCacheReadTokens",
    "totalCacheWriteTokens",
    "totalTokens",
    "totalOpenCodeCostUsd",
    "averageOpenCodeCostPerInvestigation",
    "averageInputTokensPerInvestigation",
    "averageOutputTokensPerInvestigation",
    "averageReasoningTokensPerInvestigation",
    "averageCacheReadTokensPerInvestigation",
    "averageProviderCacheReadTokensPerInvestigation",
    "averageCacheWriteTokensPerInvestigation",
    "averageTokensPerInvestigation",
    "averageReasoningTokenShare",
]

INVESTIGATION_FIELDS = [
    "timestamp",
    "batchName",
    "provider",
    "model",
    "modelRef",
    "promptVariant",
    "reasoningMode",
    "opencodeVariant",
    "opencodeThinking",
    "runId",
    "expectedAttack",
    "runCategoryIds",
    "runCategories",
    "finalAnswer",
    "predictedAttack",
    "scoreStatus",
    "conclusionStatus",
    "durationSeconds",
    "workspaceLockWaitSeconds",
    "workspacePreparationSeconds",
    "openCodeSessionSeconds",
    "postprocessingSeconds",
    "modelStepSeconds",
    "toolExecutionSeconds",
    "modelCallCount",
    "toolCallCount",
    "durationMetricsExcluded",
    "durationMetricsExclusionReason",
    "batchAverageSecondsPerModelRequest",
    "estimatedProcessingSeconds",
    "inputTokenCount",
    "outputTokenCount",
    "reasoningTokenCount",
    "cacheReadTokenCount",
    "providerCacheReadTokenCount",
    "cacheWriteTokenCount",
    "totalTokenCount",
    "tokenCountSource",
    "openCodeCostUsd",
    "tokenCostSource",
    "reasoningTokenCountSource",
    "reasoningTokenShare",
    "batchDirectory",
    "outputDirectory",
]

ATTACK_FIELDS = [
    "runId",
    "expectedAttack",
    "investigationCount",
    "detectedCount",
    "notDetectedCount",
    "wrongCount",
    "noConclusionCount",
    "successCount",
    "successRate",
    "averageModelRequests",
    "averageTaskDurationSeconds",
    "averageEstimatedProcessingSeconds",
]

VARIANT_MODE_FIELDS = [
    "provider",
    "model",
    "modelRef",
    "promptVariant",
    "reasoningMode",
    *AGGREGATE_METRIC_FIELDS,
]

MODEL_FIELDS = [
    "provider",
    "model",
    "modelRef",
    "batchCount",
    *AGGREGATE_METRIC_FIELDS,
    "batchDurationSeconds",
    "averageSecondsPerModelRequest",
]

PROMPT_VARIANT_FIELDS = ["promptVariant", *AGGREGATE_METRIC_FIELDS]
REASONING_MODE_FIELDS = ["reasoningMode", *AGGREGATE_METRIC_FIELDS]

THINKING_COMPARISON_FIELDS = [
    "provider",
    "model",
    "modelRef",
    "noThinkingInvestigationCount",
    "thinkingInvestigationCount",
    "noThinkingSuccessRate",
    "thinkingSuccessRate",
    "successRateDelta",
    "noThinkingAverageRequests",
    "thinkingAverageRequests",
    "requestDelta",
    "noThinkingAverageEstimatedSeconds",
    "thinkingAverageEstimatedSeconds",
    "estimatedSecondsDelta",
]

SINGLE_MODE_FIELDS = [
    "provider",
    "model",
    "modelRef",
    "availableReasoningModes",
    "investigationCount",
    *STATUS_SUMMARY_FIELDS,
    "totalModelCallCount",
    "averageModelRequests",
    "averageEstimatedProcessingSeconds",
    "note",
]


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


def normalize_param_count(
    value: Any, *, path: Path, model_ref: str, field: str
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


def normalize_price(value: Any, *, path: Path, preset_id: str, field: str) -> float:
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


def expand_category_run(value: Any, *, path: Path, category_id: str) -> list[int]:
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
                run_entry, path=path, category_id=category_id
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


def token_int(value: Any) -> int:
    parsed = numeric(value)
    return int(parsed) if parsed is not None else 0


def token_counts_from_payload(payload: Any) -> dict[str, int] | None:
    if not isinstance(payload, dict):
        return None
    cache = payload.get("cache")
    if not isinstance(cache, dict):
        cache = {}
    counts = {
        "input": token_int(payload.get("input")),
        "output": token_int(payload.get("output")),
        "reasoning": token_int(payload.get("reasoning")),
        "providerCacheRead": token_int(cache.get("read")),
        "cacheWrite": token_int(cache.get("write")),
    }
    counts["total"] = token_int(payload.get("total")) or (
        counts["input"]
        + counts["output"]
        + counts["reasoning"]
        + counts["providerCacheRead"]
        + counts["cacheWrite"]
    )
    if any(counts.values()):
        return counts
    return None


def empty_token_count_row() -> dict[str, str]:
    return {
        "inputTokenCount": "",
        "outputTokenCount": "",
        "reasoningTokenCount": "",
        "cacheReadTokenCount": "",
        "providerCacheReadTokenCount": "",
        "cacheWriteTokenCount": "",
        "totalTokenCount": "",
        "tokenCountSource": "",
        "openCodeCostUsd": "",
        "tokenCostSource": "",
        "reasoningTokenCountSource": "",
        "reasoningTokenShare": "",
    }


def commercial_token_provider(metadata: dict[str, Any], export: dict[str, Any]) -> bool:
    provider = str(metadata.get("providerId") or "").strip().lower()
    if not provider:
        info = export.get("info")
        model = info.get("model") if isinstance(info, dict) else None
        if isinstance(model, dict):
            provider = str(model.get("providerID") or "").strip().lower()
    return provider in COMMERCIAL_TOKEN_PROVIDERS


def iter_export_parts(export: dict[str, Any]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for message in export.get("messages", []):
        if not isinstance(message, dict):
            continue
        message_parts = message.get("parts")
        if isinstance(message_parts, list):
            parts.extend(part for part in message_parts if isinstance(part, dict))
    return parts


THINKING_BLOCK_PATTERN = re.compile(
    r"<(?:think|thinking)\b[^>]*>(.*?)</(?:think|thinking)>",
    flags=re.IGNORECASE | re.DOTALL,
)


def export_reasoning_text_share(export: dict[str, Any]) -> float:
    reasoning_chars = 0
    visible_assistant_chars = 0
    for message in export.get("messages", []):
        if not isinstance(message, dict):
            continue
        info = message.get("info")
        if not isinstance(info, dict) or info.get("role") != "assistant":
            continue
        for part in message.get("parts", []):
            if not isinstance(part, dict):
                continue
            part_type = part.get("type")
            text = part.get("text")
            if not isinstance(text, str):
                continue
            if part_type == "reasoning":
                reasoning_chars += len(text.strip())
            elif part_type == "text":
                thinking_blocks = THINKING_BLOCK_PATTERN.findall(text)
                reasoning_chars += sum(len(block.strip()) for block in thinking_blocks)
                visible = THINKING_BLOCK_PATTERN.sub("", text)
                visible_assistant_chars += len(visible.strip())
    total_chars = reasoning_chars + visible_assistant_chars
    return reasoning_chars / total_chars if total_chars else 0.0


def empty_counts() -> dict[str, int]:
    return {
        "input": 0,
        "output": 0,
        "reasoning": 0,
        "cacheRead": 0,
        "providerCacheRead": 0,
        "cacheWrite": 0,
        "total": 0,
    }


def usable_provider_cost(cost: float | None, counts: dict[str, int]) -> float | None:
    """Ignore zero-cost sentinels for sessions with token usage."""

    if cost is None:
        return None
    if cost == 0 and counts.get("total", 0) > 0:
        return None
    return cost


def derived_token_counts_from_steps(
    step_counts: list[dict[str, int]],
    export: dict[str, Any],
) -> tuple[dict[str, int], str, float]:
    counts = empty_counts()
    previous_prompt_tokens = 0
    raw_output_tokens = 0
    reported_reasoning_tokens = 0
    for step in step_counts:
        prompt_tokens = (
            step.get("input", 0)
            + step.get("providerCacheRead", 0)
            + step.get("cacheWrite", 0)
        )
        derived_cache_read = (
            min(previous_prompt_tokens, prompt_tokens) if previous_prompt_tokens else 0
        )
        new_prompt_tokens = max(prompt_tokens - derived_cache_read, 0)
        derived_cache_write = step.get("cacheWrite", 0) or new_prompt_tokens
        non_cacheable_input = max(new_prompt_tokens - derived_cache_write, 0)
        counts["input"] += non_cacheable_input
        counts["cacheRead"] += derived_cache_read
        counts["providerCacheRead"] += step.get("providerCacheRead", 0)
        counts["cacheWrite"] += derived_cache_write
        raw_output_tokens += step.get("output", 0)
        reported_reasoning_tokens += step.get("reasoning", 0)
        previous_prompt_tokens = prompt_tokens

    reasoning_share = export_reasoning_text_share(export)
    if reported_reasoning_tokens:
        counts["reasoning"] = reported_reasoning_tokens
        counts["output"] = raw_output_tokens
        reasoning_source = "reported"
        reasoning_share = (
            reported_reasoning_tokens / (counts["output"] + reported_reasoning_tokens)
            if counts["output"] or reported_reasoning_tokens
            else 0.0
        )
    else:
        counts["output"] = raw_output_tokens
        counts["reasoning"] = (
            round(raw_output_tokens * reasoning_share) if reasoning_share else 0
        )
        reasoning_source = "derived_from_export_text" if counts["reasoning"] else ""

    counts["total"] = (
        counts["input"]
        + counts["cacheRead"]
        + counts["cacheWrite"]
        + counts["output"]
        + counts["reasoning"]
    )
    return counts, reasoning_source, reasoning_share


def token_counts_from_export(metadata: dict[str, Any]) -> dict[str, str]:
    export_path_value = metadata.get("canonicalExportPath")
    artifact_root_value = metadata.get("_artifactRoot")
    artifact_root = (
        Path(artifact_root_value)
        if isinstance(artifact_root_value, (str, os.PathLike))
        else None
    )

    if isinstance(export_path_value, (str, os.PathLike)) and export_path_value:
        export_path = Path(export_path_value)
    else:
        output_dir = metadata.get("outputDirectory")
        export_path = (
            Path(output_dir) / "session_export.json"
            if isinstance(output_dir, (str, os.PathLike))
            else None
        )
    if not export_path:
        return empty_token_count_row()
    if not export_path.is_absolute() and artifact_root is not None:
        export_path = artifact_root / export_path
    export = read_json(export_path)
    if not export:
        return empty_token_count_row()

    info = export.get("info")
    info_counts = token_counts_from_payload(
        info.get("tokens") if isinstance(info, dict) else None
    )
    if info_counts and commercial_token_provider(metadata, export):
        counts = dict(info_counts)
        counts["cacheRead"] = counts.get("providerCacheRead", 0)
        reasoning_source = "opencode_session_info" if counts["reasoning"] else ""
        reasoning_share = (
            counts["reasoning"] / (counts["output"] + counts["reasoning"])
            if counts["output"] or counts["reasoning"]
            else 0.0
        )
        if not counts["reasoning"] and counts["output"]:
            derived_reasoning_share = export_reasoning_text_share(export)
            if derived_reasoning_share:
                derived_reasoning = min(
                    round(counts["output"] * derived_reasoning_share),
                    counts["output"],
                )
                if derived_reasoning:
                    counts["output"] -= derived_reasoning
                    counts["reasoning"] = derived_reasoning
                    reasoning_source = "derived_from_export_text"
                    reasoning_share = (
                        counts["reasoning"] / (counts["output"] + counts["reasoning"])
                        if counts["output"] or counts["reasoning"]
                        else 0.0
                    )
        counts["total"] = (
            counts["input"]
            + counts["cacheRead"]
            + counts["cacheWrite"]
            + counts["output"]
            + counts["reasoning"]
        )
        cost = usable_provider_cost(
            numeric(info.get("cost")) if isinstance(info, dict) else None,
            counts,
        )
        return {
            "inputTokenCount": str(counts["input"]),
            "outputTokenCount": str(counts["output"]),
            "reasoningTokenCount": str(counts["reasoning"]),
            "cacheReadTokenCount": str(counts["cacheRead"]),
            "providerCacheReadTokenCount": str(counts["providerCacheRead"]),
            "cacheWriteTokenCount": str(counts["cacheWrite"]),
            "totalTokenCount": str(counts["total"]),
            "tokenCountSource": "opencode_session_info",
            "openCodeCostUsd": number(cost, 12) if cost is not None else "",
            "tokenCostSource": "opencode_session_info" if cost is not None else "",
            "reasoningTokenCountSource": reasoning_source,
            "reasoningTokenShare": number(reasoning_share * 100, 6),
        }
    step_counts = [
        part_counts
        for part in iter_export_parts(export)
        if part.get("type") == "step-finish"
        and (part_counts := token_counts_from_payload(part.get("tokens")))
    ]
    reasoning_source = ""
    reasoning_share = 0.0
    if step_counts:
        counts, reasoning_source, reasoning_share = derived_token_counts_from_steps(
            step_counts,
            export,
        )
        source = "step_finish_derived_cache"
    elif info_counts:
        counts = info_counts
        counts["cacheRead"] = counts.get("providerCacheRead", 0)
        if counts.get("reasoning"):
            reasoning_source = "reported"
            reasoning_share = (
                counts["reasoning"] / (counts["output"] + counts["reasoning"])
                if counts["output"] or counts["reasoning"]
                else 0.0
            )
        counts["total"] = (
            counts["input"]
            + counts["cacheRead"]
            + counts["cacheWrite"]
            + counts["output"]
            + counts["reasoning"]
        )
        source = "session_info_provider_cache"
    else:
        counts = empty_counts()
        source = ""

    return {
        "inputTokenCount": str(counts["input"]) if source else "",
        "outputTokenCount": str(counts["output"]) if source else "",
        "reasoningTokenCount": str(counts["reasoning"]) if source else "",
        "cacheReadTokenCount": str(counts["cacheRead"]) if source else "",
        "providerCacheReadTokenCount": str(counts["providerCacheRead"])
        if source
        else "",
        "cacheWriteTokenCount": str(counts["cacheWrite"]) if source else "",
        "totalTokenCount": str(counts["total"]) if source else "",
        "tokenCountSource": source,
        "openCodeCostUsd": "",
        "tokenCostSource": "",
        "reasoningTokenCountSource": reasoning_source,
        "reasoningTokenShare": number(reasoning_share * 100, 6) if source else "",
    }


def run_id_value(metadata: dict[str, Any]) -> int | None:
    value = metadata.get("runId")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        value = value.removeprefix("run")
        if value.isdigit():
            return int(value)
    return None


def empty_token_summary() -> dict[str, int]:
    return {
        "tokenizedInvestigationCount": 0,
        "openCodeCostedInvestigationCount": 0,
        **{field: 0 for field in TOKEN_FIELDS},
        "openCodeCostUsdMicros": 0,
    }


def update_token_summary(summary: dict[str, int], row: dict[str, str]) -> None:
    if not row.get("tokenCountSource"):
        return
    summary["tokenizedInvestigationCount"] += 1
    summary["input"] += token_int(row.get("inputTokenCount"))
    summary["output"] += token_int(row.get("outputTokenCount"))
    summary["reasoning"] += token_int(row.get("reasoningTokenCount"))
    summary["cacheRead"] += token_int(row.get("cacheReadTokenCount"))
    summary["providerCacheRead"] += token_int(row.get("providerCacheReadTokenCount"))
    summary["cacheWrite"] += token_int(row.get("cacheWriteTokenCount"))
    summary["total"] += token_int(row.get("totalTokenCount"))
    if row.get("tokenCostSource") == "opencode_session_info":
        cost = numeric(row.get("openCodeCostUsd"))
        if cost is not None:
            summary["openCodeCostedInvestigationCount"] += 1
            summary["openCodeCostUsdMicros"] += round(cost * 1_000_000)


def run_sort_key(value: str) -> tuple[int, str]:
    match = re.fullmatch(r"run(\d+)", value)
    return (int(match.group(1)), value) if match else (999999, value)


def prompt_sort_key(value: str) -> tuple[int, str]:
    match = re.match(r"^P(\d+)_", value)
    return (int(match.group(1)), value) if match else (999, value)


def run_id_from_dir(path: Path) -> int | None:
    match = re.fullmatch(r"run(\d+)", path.name)
    return int(match.group(1)) if match else None


def model_output_parts(model_output_dir: str) -> tuple[str, str]:
    if "--" in model_output_dir:
        provider, slug = model_output_dir.split("--", 1)
        return provider, slug
    return "", model_output_dir


def final_answer_from_export(export: dict[str, Any]) -> str:
    final_answer = ""
    for message in export.get("messages", []):
        if not isinstance(message, dict):
            continue
        if (message.get("info") or {}).get("role") != "assistant":
            continue
        for part in message.get("parts", []):
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text")
                if isinstance(text, str) and text.strip():
                    final_answer = text.strip()
    return final_answer


def final_answer_for_run(run_dir: Path, export: dict[str, Any]) -> str:
    answer_path = run_dir / "final_answer.txt"
    if answer_path.exists():
        answer = answer_path.read_text(encoding="utf-8", errors="replace").strip()
        if answer:
            return answer
    return final_answer_from_export(export)


def score_answer(final_answer: str, expected_answer: str) -> tuple[str, str]:
    if not final_answer:
        return "NO CONCLUSION", "NO CONCLUSION"
    if final_answer == expected_answer:
        return "SUCCESS", "CONCLUDED"
    if final_answer == "No attack detected":
        return "NOT DETECTED", "CONCLUDED"
    if final_answer.startswith("Attack ") and final_answer.endswith(" detected"):
        return "WRONG", "CONCLUDED"
    return "NO CONCLUSION", "NO CONCLUSION"


def infer_opencode_variant(batch_name: str, export: dict[str, Any]) -> str:
    model = (export.get("info") or {}).get("model")
    if isinstance(model, dict):
        variant = str(model.get("variant") or "").strip()
        if variant and variant != "default":
            return variant
    base = batch_name.removesuffix("-batch-1")
    for suffix in ["-thinking-xhigh", "-thinking-high", "-thinking-max"]:
        if base.endswith(suffix):
            return suffix.rsplit("-", 1)[-1]
    return "none" if batch_name.startswith("minimax-m3") else ""


def infer_opencode_thinking(provider: str, batch_name: str, reasoning_mode: str) -> str:
    if provider == "vllm":
        return "False"
    if reasoning_mode == "thinking" and "-thinking" in batch_name:
        return "True"
    return "False"


def artifact_run_directories(run_root: Path) -> list[Path]:
    run_dirs: list[Path] = []
    for export_path in run_root.rglob("session_export.json"):
        if any(
            part.endswith("_SUMMARIES") or part == "_summaries"
            for part in export_path.parts
        ):
            continue
        run_dir = export_path.parent
        if not re.fullmatch(r"run\d+", run_dir.name):
            continue
        if len(run_dir.parents) < 4:
            continue
        if not run_dir.parents[1].name.startswith("P"):
            continue
        run_dirs.append(run_dir)
    return sorted(run_dirs)


def artifact_task_record(run_dir: Path, run_root: Path) -> dict[str, Any] | None:
    reasoning_mode = run_dir.parent.name
    prompt_variant = run_dir.parents[1].name
    batch_dir = run_dir.parents[2]
    model_dir = run_dir.parents[3]
    if not prompt_variant.startswith("P"):
        return None
    model_output_dir = model_dir.name
    batch_name = batch_dir.name
    run_id = run_id_from_dir(run_dir)
    if run_id is None:
        return None
    export_path = run_dir / "session_export.json"
    export = read_json(export_path)
    if not export:
        return None
    info = export.get("info") if isinstance(export.get("info"), dict) else {}
    model_info = info.get("model") if isinstance(info.get("model"), dict) else {}
    provider_from_dir, slug_from_dir = model_output_parts(model_output_dir)
    provider = str(model_info.get("providerID") or provider_from_dir)
    model = str(model_info.get("id") or model_info.get("modelID") or slug_from_dir)
    provider, model, model_ref = canonical_model_identity(provider, model)
    final_answer = final_answer_for_run(run_dir, export)
    expected_answer = EXPECTED_ANSWERS.get(run_id, "")
    score_status, conclusion_status = score_answer(final_answer, expected_answer)
    parts = iter_export_parts(export)
    return {
        "providerId": provider,
        "modelId": model,
        "modelRef": model_ref,
        "modelOutputDirectory": model_output_dir,
        "batchTimestamp": "NA",
        "batchName": batch_name,
        "batchDirectory": portable_relative_path(batch_dir, run_root),
        "promptVariant": prompt_variant,
        "reasoningMode": reasoning_mode,
        "runId": run_id,
        "expectedAttack": EXPECTED_ATTACKS.get(run_id, ""),
        "finalAnswer": final_answer,
        "scoreStatus": score_status,
        "conclusionStatus": conclusion_status,
        "opencodeVariant": infer_opencode_variant(batch_name, export),
        "opencodeThinking": infer_opencode_thinking(
            provider, batch_name, reasoning_mode
        ),
        "modelCallCount": sum(1 for part in parts if part.get("type") == "step-finish"),
        "toolCallCount": sum(1 for part in parts if part.get("type") == "tool"),
        "durationSeconds": "NA",
        "workspaceLockWaitSeconds": "NA",
        "workspacePreparationSeconds": "NA",
        "openCodeSessionSeconds": "NA",
        "postprocessingSeconds": "NA",
        "modelStepSeconds": "NA",
        "toolExecutionSeconds": "NA",
        # Internal-only base used to resolve portable relative artifact paths.
        # It is intentionally omitted from generated CSV and HTML outputs.
        "_artifactRoot": run_root,
        "canonicalExportPath": portable_relative_path(export_path, run_root),
        "outputDirectory": portable_relative_path(run_dir, run_root),
    }


def artifact_batch_record(
    batch_dir: Path, tasks: list[dict[str, Any]]
) -> dict[str, Any]:
    first = tasks[0] if tasks else {}
    run_ids = sorted(
        {int(task["runId"]) for task in tasks if task.get("runId") is not None}
    )
    return {
        "providerId": first.get("providerId", ""),
        "modelId": first.get("modelId", ""),
        "modelRef": first.get("modelRef", ""),
        "modelOutputDirectory": first.get("modelOutputDirectory", ""),
        "batchTimestamp": "NA",
        "batchName": batch_dir.name,
        "batchDirectory": str(first.get("batchDirectory") or batch_dir.name),
        "runIds": run_ids,
        "promptVariants": sorted(
            {
                str(task.get("promptVariant"))
                for task in tasks
                if task.get("promptVariant")
            }
        ),
        "reasoningModes": sorted(
            {
                str(task.get("reasoningMode"))
                for task in tasks
                if task.get("reasoningMode")
            }
        ),
        "opencodeVariant": first.get("opencodeVariant", ""),
        "opencodeThinking": first.get("opencodeThinking", ""),
        "taskCount": len(tasks),
        "completedInvestigationCount": len(tasks),
        "concludedInvestigationCount": sum(
            1 for task in tasks if task.get("conclusionStatus") == "CONCLUDED"
        ),
        "totalModelCallCount": sum(
            int(task.get("modelCallCount") or 0) for task in tasks
        ),
        "totalToolCallCount": sum(
            int(task.get("toolCallCount") or 0) for task in tasks
        ),
        "batchDurationSeconds": "NA",
        "averageSecondsPerModelRequest": "NA",
        "estimatedSecondsPerInvestigation": "NA",
    }


TIME_FIELDS = {
    "durationSeconds",
    "workspaceLockWaitSeconds",
    "workspacePreparationSeconds",
    "openCodeSessionSeconds",
    "postprocessingSeconds",
    "modelStepSeconds",
    "toolExecutionSeconds",
    "batchAverageSecondsPerModelRequest",
    "estimatedProcessingSeconds",
}
BATCH_TIME_FIELDS = {
    "rawBatchDurationSeconds",
    "batchDurationAdjustmentSeconds",
    "batchDurationSeconds",
    "averageSecondsPerModelRequest",
    "estimatedSecondsPerInvestigation",
    "workerUtilizationPercent",
    "pcapWorkspaceUtilizationPercent",
    "idleWorkerSecondsWithPendingWork",
    "workspaceLockBlockedSeconds",
    "totalWorkspaceLockWaitSeconds",
    "totalWorkspacePreparationSeconds",
    "totalOpenCodeSessionSeconds",
    "totalPostprocessingSeconds",
    "totalModelStepSeconds",
    "totalToolExecutionSeconds",
}


def collect_records(
    run_root: Path = RUN_ROOT,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    task_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for run_dir in artifact_run_directories(run_root):
        task = artifact_task_record(run_dir, run_root)
        if task:
            task_groups[str(run_dir.parents[2])].append(task)

    investigation_rows: list[dict[str, str]] = []
    batch_token_summaries: dict[str, dict[str, int]] = defaultdict(empty_token_summary)
    batch_status_items: dict[str, list[dict[str, str]]] = defaultdict(list)
    batch_records: dict[str, dict[str, Any]] = {}
    for key, tasks in sorted(task_groups.items()):
        batch_records[key] = artifact_batch_record(Path(key), tasks)
        for task in sorted(
            tasks,
            key=lambda item: (
                prompt_sort_key(str(item.get("promptVariant", ""))),
                REASONING_MODE_ORDER.get(str(item.get("reasoningMode", "")), 99),
                run_id_value(item) or 0,
            ),
        ):
            row = investigation_row(task, None)
            row["batchName"] = str(task.get("batchName", ""))
            row["timestamp"] = "NA"
            for field in TIME_FIELDS:
                row[field] = "NA"
            investigation_rows.append(row)
            update_token_summary(batch_token_summaries[key], row)
            batch_status_items[key].append(row)

    batch_rows = [
        batch_row(
            metadata,
            batch_token_summaries.get(key),
            status_summary(batch_status_items.get(key, [])),
        )
        for key, metadata in sorted(batch_records.items(), key=lambda item: item[0])
    ]
    for row in batch_rows:
        row["batchName"] = Path(row.get("batchDirectory", "")).name
        row["timestamp"] = "NA"
        for field in BATCH_TIME_FIELDS:
            row[field] = "NA"

    return batch_rows, investigation_rows


def batch_row(
    metadata: dict[str, Any],
    token_summary: dict[str, int] | None = None,
    status: dict[str, str] | None = None,
) -> dict[str, str]:
    run_ids = metadata.get("runIds")
    if not isinstance(run_ids, list):
        run_ids = []
    token_summary = token_summary or empty_token_summary()
    status = status or status_summary([])
    tokenized_count = token_summary.get("tokenizedInvestigationCount", 0)
    open_code_costed_count = token_summary.get("openCodeCostedInvestigationCount", 0)
    open_code_cost = token_summary.get("openCodeCostUsdMicros", 0) / 1_000_000

    def avg_token(field: str) -> str:
        return (
            number(token_summary.get(field, 0) / tokenized_count, 6)
            if tokenized_count
            else ""
        )

    reasoning_share = (
        token_summary.get("reasoning", 0)
        / (token_summary.get("output", 0) + token_summary.get("reasoning", 0))
        * 100
        if token_summary.get("output", 0) or token_summary.get("reasoning", 0)
        else None
    )

    return {
        "timestamp": csv_value(metadata.get("batchTimestamp")),
        "provider": csv_value(metadata.get("providerId")),
        "model": csv_value(metadata.get("modelId")),
        "modelRef": csv_value(metadata.get("modelRef")),
        "modelOutputDirectory": csv_value(metadata.get("modelOutputDirectory")),
        "batchDirectory": csv_value(metadata.get("batchDirectory")),
        "promptVariants": csv_value(metadata.get("promptVariants")),
        "reasoningModes": csv_value(metadata.get("reasoningModes")),
        "opencodeVariant": csv_value(metadata.get("opencodeVariant")),
        "opencodeThinking": csv_value(metadata.get("opencodeThinking")),
        "runCount": csv_value(len(run_ids)),
        "taskCount": csv_value(metadata.get("taskCount")),
        "completedInvestigationCount": csv_value(
            metadata.get("completedInvestigationCount")
        ),
        "concludedInvestigationCount": csv_value(
            metadata.get("concludedInvestigationCount")
        ),
        "schedulerMode": csv_value(metadata.get("schedulerMode")),
        "configuredMaxWorkers": csv_value(metadata.get("configuredMaxWorkers")),
        "distinctPcapWorkspaceCount": csv_value(
            metadata.get("distinctPcapWorkspaceCount")
        ),
        "maxActiveInvestigationCount": csv_value(
            metadata.get("maxActiveInvestigationCount")
        ),
        "averageActiveInvestigationCount": number(
            metadata.get("averageActiveInvestigationCount"),
            6,
        ),
        "workerUtilizationPercent": number(metadata.get("workerUtilizationPercent"), 6),
        "pcapWorkspaceUtilizationPercent": number(
            metadata.get("pcapWorkspaceUtilizationPercent"),
            6,
        ),
        "idleWorkerSecondsWithPendingWork": number(
            metadata.get("idleWorkerSecondsWithPendingWork")
        ),
        "workspaceLockBlockedSeconds": number(
            metadata.get("workspaceLockBlockedSeconds")
        ),
        "totalWorkspaceLockWaitSeconds": number(
            metadata.get("totalWorkspaceLockWaitSeconds")
        ),
        "totalWorkspacePreparationSeconds": number(
            metadata.get("totalWorkspacePreparationSeconds")
        ),
        "totalOpenCodeSessionSeconds": number(
            metadata.get("totalOpenCodeSessionSeconds")
        ),
        "totalPostprocessingSeconds": number(
            metadata.get("totalPostprocessingSeconds")
        ),
        "totalModelStepSeconds": number(metadata.get("totalModelStepSeconds")),
        "totalToolExecutionSeconds": number(metadata.get("totalToolExecutionSeconds")),
        **status,
        "rawBatchDurationSeconds": number(metadata.get("rawBatchDurationSeconds")),
        "batchDurationAdjustmentSeconds": number(
            metadata.get("batchDurationAdjustmentSeconds")
        ),
        "batchDurationAdjustmentReason": csv_value(
            metadata.get("batchDurationAdjustmentReason")
        ),
        "batchDurationSeconds": number(metadata.get("batchDurationSeconds")),
        "rawTotalModelCallCount": csv_value(metadata.get("rawTotalModelCallCount")),
        "batchModelCallAdjustment": csv_value(metadata.get("batchModelCallAdjustment")),
        "batchModelCallAdjustmentReason": csv_value(
            metadata.get("batchModelCallAdjustmentReason")
        ),
        "totalModelCallCount": csv_value(metadata.get("totalModelCallCount")),
        "totalToolCallCount": csv_value(metadata.get("totalToolCallCount")),
        "averageSecondsPerModelRequest": number(
            metadata.get("averageSecondsPerModelRequest"), 6
        ),
        "averageRequestsPerInvestigation": number(
            metadata.get("averageRequestsPerInvestigation"), 6
        ),
        "estimatedSecondsPerInvestigation": number(
            metadata.get("estimatedSecondsPerInvestigation"), 6
        ),
        "tokenizedInvestigationCount": csv_value(tokenized_count),
        "totalInputTokens": csv_value(token_summary.get("input", 0)),
        "totalOutputTokens": csv_value(token_summary.get("output", 0)),
        "totalReasoningTokens": csv_value(token_summary.get("reasoning", 0)),
        "totalCacheReadTokens": csv_value(token_summary.get("cacheRead", 0)),
        "totalProviderCacheReadTokens": csv_value(
            token_summary.get("providerCacheRead", 0)
        ),
        "totalCacheWriteTokens": csv_value(token_summary.get("cacheWrite", 0)),
        "totalTokens": csv_value(token_summary.get("total", 0)),
        "totalOpenCodeCostUsd": number(open_code_cost, 12)
        if open_code_costed_count
        else "",
        "averageOpenCodeCostPerInvestigation": number(
            open_code_cost / open_code_costed_count,
            12,
        )
        if open_code_costed_count
        else "",
        "averageInputTokensPerInvestigation": avg_token("input"),
        "averageOutputTokensPerInvestigation": avg_token("output"),
        "averageReasoningTokensPerInvestigation": avg_token("reasoning"),
        "averageCacheReadTokensPerInvestigation": avg_token("cacheRead"),
        "averageProviderCacheReadTokensPerInvestigation": avg_token(
            "providerCacheRead"
        ),
        "averageCacheWriteTokensPerInvestigation": avg_token("cacheWrite"),
        "averageTokensPerInvestigation": avg_token("total"),
        "averageReasoningTokenShare": number(reasoning_share, 6),
    }


def predicted_attack_label(final_answer: str, score_status: str) -> str:
    if final_answer == "No attack detected" or score_status == "NOT DETECTED":
        return "No attack detected"
    if final_answer.startswith("Attack ") and final_answer.endswith(" detected"):
        return final_answer.removesuffix(" detected")
    if score_status == "NO CONCLUSION":
        return "No conclusion"
    return final_answer or "No conclusion"


def investigation_row(
    metadata: dict[str, Any],
    batch_seconds_per_request: float | None,
) -> dict[str, str]:
    run_id = run_id_value(metadata)
    model_calls = numeric(metadata.get("modelCallCount"))
    estimated = (
        model_calls * batch_seconds_per_request
        if model_calls is not None and batch_seconds_per_request is not None
        else None
    )
    final_answer = csv_value(metadata.get("finalAnswer"))
    score_status = csv_value(metadata.get("scoreStatus"))
    predicted_attack = predicted_attack_label(final_answer, score_status)
    run_categories = categories_for_run(run_id)
    token_counts = token_counts_from_export(metadata)
    return {
        "timestamp": csv_value(metadata.get("batchTimestamp")),
        "provider": csv_value(metadata.get("providerId")),
        "model": csv_value(metadata.get("modelId")),
        "modelRef": csv_value(metadata.get("modelRef")),
        "promptVariant": csv_value(metadata.get("promptVariant")),
        "reasoningMode": csv_value(metadata.get("reasoningMode")),
        "opencodeVariant": csv_value(metadata.get("opencodeVariant")),
        "opencodeThinking": csv_value(metadata.get("opencodeThinking")),
        "runId": f"run{run_id}" if run_id is not None else "",
        "expectedAttack": EXPECTED_ATTACKS.get(run_id, "")
        if run_id is not None
        else "",
        "runCategoryIds": csv_value([category["id"] for category in run_categories]),
        "runCategories": csv_value([category["label"] for category in run_categories]),
        "finalAnswer": final_answer,
        "predictedAttack": predicted_attack,
        "scoreStatus": score_status,
        "conclusionStatus": csv_value(metadata.get("conclusionStatus")),
        "durationSeconds": number(metadata.get("durationSeconds")),
        "workspaceLockWaitSeconds": number(metadata.get("workspaceLockWaitSeconds")),
        "workspacePreparationSeconds": number(
            metadata.get("workspacePreparationSeconds")
        ),
        "openCodeSessionSeconds": number(metadata.get("openCodeSessionSeconds")),
        "postprocessingSeconds": number(metadata.get("postprocessingSeconds")),
        "modelStepSeconds": number(metadata.get("modelStepSeconds")),
        "toolExecutionSeconds": number(metadata.get("toolExecutionSeconds")),
        "modelCallCount": csv_value(metadata.get("modelCallCount")),
        "toolCallCount": csv_value(metadata.get("toolCallCount")),
        "durationMetricsExcluded": csv_value(metadata.get("durationMetricsExcluded")),
        "durationMetricsExclusionReason": csv_value(
            metadata.get("durationMetricsExclusionReason")
        ),
        "batchAverageSecondsPerModelRequest": number(batch_seconds_per_request, 6),
        "estimatedProcessingSeconds": number(estimated, 6),
        **token_counts,
        "batchDirectory": csv_value(metadata.get("batchDirectory")),
        "outputDirectory": csv_value(metadata.get("outputDirectory")),
    }


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fieldnames})


def average(values: list[float]) -> float | None:
    return mean(values) if values else None


def status_summary(items: list[dict[str, str]]) -> dict[str, str]:
    total = len(items)
    success = sum(1 for item in items if item.get("scoreStatus") == "SUCCESS")
    not_detected = sum(1 for item in items if item.get("scoreStatus") == "NOT DETECTED")
    wrong = sum(1 for item in items if item.get("scoreStatus") == "WRONG")
    no_conclusion = sum(
        1 for item in items if item.get("scoreStatus") == "NO CONCLUSION"
    )
    return {
        "successCount": str(success),
        "successRate": pct(success, total),
        "notDetectedCount": str(not_detected),
        "notDetectedRate": pct(not_detected, total),
        "wrongCount": str(wrong),
        "wrongRate": pct(wrong, total),
        "noConclusionCount": str(no_conclusion),
        "noConclusionRate": pct(no_conclusion, total),
    }


def attack_average_rows(investigations: list[dict[str, str]]) -> list[dict[str, str]]:
    groups: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for row in investigations:
        groups[(row["runId"], row["expectedAttack"])].append(row)

    rows: list[dict[str, str]] = []
    for (run_id, expected_attack), items in sorted(groups.items()):
        statuses = status_summary(items)
        requests = [
            value
            for item in items
            if (value := numeric(item.get("modelCallCount"))) is not None
        ]
        durations = [
            value
            for item in items
            if (value := numeric(item.get("durationSeconds"))) is not None
        ]
        estimates = [
            value
            for item in items
            if (value := numeric(item.get("estimatedProcessingSeconds"))) is not None
        ]
        rows.append(
            {
                "runId": run_id,
                "expectedAttack": expected_attack,
                "investigationCount": str(len(items)),
                "detectedCount": statuses["successCount"],
                "notDetectedCount": statuses["notDetectedCount"],
                "wrongCount": statuses["wrongCount"],
                "noConclusionCount": statuses["noConclusionCount"],
                "successCount": statuses["successCount"],
                "successRate": statuses["successRate"],
                "averageModelRequests": number(average(requests), 6),
                "averageTaskDurationSeconds": number(average(durations), 6),
                "averageEstimatedProcessingSeconds": number(average(estimates), 6),
            }
        )
    return rows


def variant_mode_average_rows(
    investigations: list[dict[str, str]],
) -> list[dict[str, str]]:
    groups: dict[tuple[str, str, str, str, str], list[dict[str, str]]] = defaultdict(
        list
    )
    for row in investigations:
        key = (
            row["provider"],
            row["model"],
            row["modelRef"],
            row["promptVariant"],
            row["reasoningMode"],
        )
        groups[key].append(row)

    rows: list[dict[str, str]] = []
    for (provider, model, model_ref, prompt_variant, reasoning_mode), items in sorted(
        groups.items()
    ):
        requests = [
            value
            for item in items
            if (value := numeric(item.get("modelCallCount"))) is not None
        ]
        durations = [
            value
            for item in items
            if (value := numeric(item.get("durationSeconds"))) is not None
        ]
        estimates = [
            value
            for item in items
            if (value := numeric(item.get("estimatedProcessingSeconds"))) is not None
        ]
        rows.append(
            {
                "provider": provider,
                "model": model,
                "modelRef": model_ref,
                "promptVariant": prompt_variant,
                "reasoningMode": reasoning_mode,
                "investigationCount": str(len(items)),
                **status_summary(items),
                "totalModelCallCount": str(int(sum(requests))),
                "averageModelRequests": number(average(requests), 6),
                "averageTaskDurationSeconds": number(average(durations), 6),
                "averageEstimatedProcessingSeconds": number(average(estimates), 6),
            }
        )
    return rows


def aggregate_metrics(items: list[dict[str, str]]) -> dict[str, float | int]:
    successes = sum(1 for item in items if item.get("scoreStatus") == "SUCCESS")
    requests = [
        value
        for item in items
        if (value := numeric(item.get("modelCallCount"))) is not None
    ]
    estimates = [
        value
        for item in items
        if (value := numeric(item.get("estimatedProcessingSeconds"))) is not None
    ]
    return {
        "count": len(items),
        "successes": successes,
        "successRate": successes / len(items) * 100 if items else 0.0,
        "totalRequests": sum(requests),
        "averageRequests": mean(requests) if requests else 0.0,
        "averageEstimatedSeconds": mean(estimates) if estimates else 0.0,
    }


def thinking_mode_tables(
    investigations: list[dict[str, str]],
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    model_groups: dict[tuple[str, str, str], list[dict[str, str]]] = defaultdict(list)
    for row in investigations:
        model_groups[(row["provider"], row["model"], row["modelRef"])].append(row)

    comparison_rows: list[dict[str, str]] = []
    single_mode_rows: list[dict[str, str]] = []
    for (provider, model, model_ref), rows in sorted(model_groups.items()):
        modes = sorted(
            {row["reasoningMode"] for row in rows if row.get("reasoningMode")}
        )
        by_mode = {
            mode: [row for row in rows if row.get("reasoningMode") == mode]
            for mode in modes
        }
        if {"no_thinking", "thinking"}.issubset(set(modes)):
            no_thinking = aggregate_metrics(by_mode["no_thinking"])
            thinking = aggregate_metrics(by_mode["thinking"])
            comparison_rows.append(
                {
                    "provider": provider,
                    "model": model,
                    "modelRef": model_ref,
                    "noThinkingInvestigationCount": str(no_thinking["count"]),
                    "thinkingInvestigationCount": str(thinking["count"]),
                    "noThinkingSuccessRate": f"{no_thinking['successRate']:.1f}%",
                    "thinkingSuccessRate": f"{thinking['successRate']:.1f}%",
                    "successRateDelta": f"{thinking['successRate'] - no_thinking['successRate']:.1f} pp",
                    "noThinkingAverageRequests": number(
                        no_thinking["averageRequests"], 6
                    ),
                    "thinkingAverageRequests": number(thinking["averageRequests"], 6),
                    "requestDelta": number(
                        thinking["averageRequests"] - no_thinking["averageRequests"], 6
                    ),
                    "noThinkingAverageEstimatedSeconds": number(
                        no_thinking["averageEstimatedSeconds"], 6
                    ),
                    "thinkingAverageEstimatedSeconds": number(
                        thinking["averageEstimatedSeconds"], 6
                    ),
                    "estimatedSecondsDelta": number(
                        thinking["averageEstimatedSeconds"]
                        - no_thinking["averageEstimatedSeconds"],
                        6,
                    ),
                }
            )
        else:
            metrics = aggregate_metrics(rows)
            single_mode_rows.append(
                {
                    "provider": provider,
                    "model": model,
                    "modelRef": model_ref,
                    "availableReasoningModes": ",".join(modes),
                    "investigationCount": str(metrics["count"]),
                    **status_summary(rows),
                    "totalModelCallCount": str(int(metrics["totalRequests"])),
                    "averageModelRequests": number(metrics["averageRequests"], 6),
                    "averageEstimatedProcessingSeconds": number(
                        metrics["averageEstimatedSeconds"], 6
                    ),
                    "note": "No thinking toggle comparison available for this model.",
                }
            )
    return comparison_rows, single_mode_rows


def aggregate_rows(
    investigations: list[dict[str, str]],
    group_fields: list[str],
) -> list[dict[str, str]]:
    groups: dict[tuple[str, ...], list[dict[str, str]]] = defaultdict(list)
    for row in investigations:
        groups[tuple(row.get(field, "") for field in group_fields)].append(row)

    rows: list[dict[str, str]] = []
    for key, items in sorted(groups.items()):
        requests = [
            value
            for item in items
            if (value := numeric(item.get("modelCallCount"))) is not None
        ]
        durations = [
            value
            for item in items
            if (value := numeric(item.get("durationSeconds"))) is not None
        ]
        estimates = [
            value
            for item in items
            if (value := numeric(item.get("estimatedProcessingSeconds"))) is not None
        ]
        row = {field: value for field, value in zip(group_fields, key)}
        row.update(
            {
                "investigationCount": str(len(items)),
                **status_summary(items),
                "totalModelCallCount": str(int(sum(requests))),
                "averageModelRequests": number(average(requests), 6),
                "averageTaskDurationSeconds": number(average(durations), 6),
                "averageEstimatedProcessingSeconds": number(average(estimates), 6),
            }
        )
        rows.append(row)
    return rows


def model_rows(
    investigations: list[dict[str, str]],
    batches: list[dict[str, str]],
) -> list[dict[str, str]]:
    rows = aggregate_rows(investigations, ["provider", "model", "modelRef"])
    batch_groups: dict[str, list[dict[str, str]]] = defaultdict(list)
    for batch in batches:
        batch_groups[batch.get("modelRef", "")].append(batch)
    for row in rows:
        batches_for_model = batch_groups.get(row.get("modelRef", ""), [])
        batch_request_total = sum(
            numeric(batch.get("totalModelCallCount")) or 0
            for batch in batches_for_model
        )
        row["batchCount"] = str(len(batches_for_model))
        row["batchDurationSeconds"] = number(
            sum(
                numeric(batch.get("batchDurationSeconds")) or 0
                for batch in batches_for_model
            ),
            6,
        )
        if batches_for_model:
            row["totalModelCallCount"] = str(int(batch_request_total))
            investigation_count = numeric(row.get("investigationCount")) or 0
            row["averageModelRequests"] = number(
                batch_request_total / investigation_count
                if investigation_count
                else None,
                6,
            )
        row["averageSecondsPerModelRequest"] = number(
            (
                sum(
                    numeric(batch.get("batchDurationSeconds")) or 0
                    for batch in batches_for_model
                )
                / batch_request_total
            )
            if batch_request_total
            else None,
            6,
        )
    return sorted(
        rows,
        key=lambda item: (
            -numeric(item.get("successRate").rstrip("%"))
            if item.get("successRate")
            else 0,
            item.get("modelRef", ""),
        ),
    )


PREFIX_COLUMNS = [
    "batchName",
    "provider",
    "model",
    "modelRef",
    "reasoningMode",
    "opencodeVariant",
    "opencodeThinking",
]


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


def default_output_dir(input_root: Path) -> Path:
    return input_root.parent / f"{input_root.name}_SUMMARIES"


def configure_paths(config_dir: Path) -> None:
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


def matrix_group_key(row: dict[str, str]) -> tuple[str, ...]:
    return tuple(row.get(column, "") for column in PREFIX_COLUMNS)


def matrix_group_sort_key(
    key: tuple[str, ...],
) -> tuple[str, str, str, int, str, str, str]:
    values = dict(zip(PREFIX_COLUMNS, key))
    return (
        values.get("provider", ""),
        values.get("model", ""),
        values.get("batchName", ""),
        REASONING_MODE_ORDER.get(values.get("reasoningMode", ""), 99),
        values.get("opencodeVariant", ""),
        values.get("opencodeThinking", ""),
        values.get("modelRef", ""),
    )


def build_matrix_rows(
    rows: list[dict[str, str]],
    value_field: str,
    run_columns: list[str],
) -> list[dict[str, str]]:
    grouped: dict[tuple[str, ...], dict[str, str]] = {}
    for row in sorted(
        rows,
        key=lambda item: (
            matrix_group_sort_key(matrix_group_key(item)),
            run_sort_key(item.get("runId", "")),
            item.get("outputDirectory", ""),
        ),
    ):
        run_id = row.get("runId", "")
        if run_id not in run_columns:
            continue
        key = matrix_group_key(row)
        matrix_row = grouped.setdefault(
            key,
            {column: key[index] for index, column in enumerate(PREFIX_COLUMNS)},
        )
        matrix_row[run_id] = row.get(value_field, "")

    return [
        {column: row.get(column, "") for column in [*PREFIX_COLUMNS, *run_columns]}
        for _, row in sorted(
            grouped.items(), key=lambda item: matrix_group_sort_key(item[0])
        )
    ]


def write_prompt_variant_summaries(
    output_dir: Path,
    investigations: list[dict[str, str]],
) -> list[dict[str, Any]]:
    by_prompt: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in investigations:
        if row.get("promptVariant") and row.get("runId"):
            by_prompt[row["promptVariant"]].append(row)

    outputs: list[dict[str, Any]] = []
    for prompt_variant in sorted(by_prompt, key=prompt_sort_key):
        rows = by_prompt[prompt_variant]
        run_columns = sorted({row["runId"] for row in rows}, key=run_sort_key)
        fieldnames = [*PREFIX_COLUMNS, *run_columns]
        status_rows = build_matrix_rows(rows, "scoreStatus", run_columns)
        call_rows = build_matrix_rows(rows, "modelCallCount", run_columns)
        summary_dir = output_dir / prompt_variant
        status_csv = summary_dir / "benchmark_status.csv"
        calls_csv = summary_dir / "benchmark_call_counts.csv"
        dashboard_html = summary_dir / "dashboard.html"
        write_csv(status_csv, fieldnames, status_rows)
        write_csv(calls_csv, fieldnames, call_rows)
        dashboard_html.write_text(
            render_variant_html(
                status_rows=status_rows,
                call_rows=call_rows,
                status_runs=run_columns,
                call_runs=run_columns,
            ),
            encoding="utf-8",
        )
        outputs.append(
            {
                "promptVariant": prompt_variant,
                "statusSummaryCsv": portable_relative_path(status_csv, output_dir),
                "callsSummaryCsv": portable_relative_path(calls_csv, output_dir),
                "dashboardHtml": portable_relative_path(dashboard_html, output_dir),
                "modelRows": len(status_rows),
                "runColumns": len(run_columns),
                "investigationRows": len(rows),
            }
        )
    return outputs


def clean_output_dir(output_dir: Path, input_root: Path) -> None:
    absolute = output_dir.expanduser().absolute()
    if absolute.is_symlink():
        raise ValueError(f"Refusing to remove symlinked path: {absolute}")

    resolved = absolute.resolve()
    resolved_input = input_root.resolve()
    default_summary = (resolved_input / "_summaries").resolve()
    resolved_project = PROJECT_ROOT.resolve()
    anchor = Path(resolved.anchor)
    protected = {
        resolved_project,
        resolved_input,
        Path.home().resolve(),
    }
    if resolved == anchor or any(
        resolved == path or resolved in path.parents for path in protected
    ):
        raise ValueError(f"Refusing to remove protected directory: {resolved}")
    if resolved != default_summary and (
        resolved.is_relative_to(resolved_input)
        or resolved.is_relative_to(resolved_project)
    ):
        raise ValueError(
            f"Refusing to remove a source or project directory: {resolved}"
        )
    if absolute.exists() and not absolute.is_dir():
        raise ValueError(f"Output path is not a directory: {absolute}")
    if absolute.exists():
        shutil.rmtree(absolute)


def rebuild_outputs(
    run_root: Path = RUN_ROOT,
    output_dir: Path | None = None,
    config_dir: Path | None = None,
    *,
    clean: bool = False,
) -> dict[str, Any]:
    run_root = run_root.resolve()
    requested_output_dir = output_dir or default_output_dir(run_root)
    config_dir = (config_dir or (PROJECT_ROOT / "config")).resolve()

    if clean:
        clean_output_dir(requested_output_dir, run_root)
    output_dir = requested_output_dir.resolve()
    if not run_root.is_dir():
        raise FileNotFoundError(f"Input folder does not exist: {run_root}")
    configure_paths(config_dir)

    batches, investigations = collect_records(run_root)
    attacks = attack_average_rows(investigations)
    models = model_rows(investigations, batches)
    prompt_variants = aggregate_rows(investigations, ["promptVariant"])
    reasoning_modes = aggregate_rows(investigations, ["reasoningMode"])
    variants = variant_mode_average_rows(investigations)
    thinking_comparisons, single_mode_models = thinking_mode_tables(investigations)
    global_dir = output_dir / "global"
    global_dir.mkdir(parents=True, exist_ok=True)
    batch_csv = global_dir / "batch_metrics.csv"
    investigation_csv = global_dir / "investigation_metrics.csv"
    attack_csv = global_dir / "attack_run_averages.csv"
    model_csv = global_dir / "model_averages.csv"
    prompt_variant_csv = global_dir / "prompt_variant_averages.csv"
    reasoning_mode_csv = global_dir / "reasoning_mode_averages.csv"
    variant_csv = global_dir / "variant_mode_averages.csv"
    thinking_csv = global_dir / "thinking_mode_comparison.csv"
    single_mode_csv = global_dir / "thinking_mode_single_mode_models.csv"
    dashboard = global_dir / "dashboard.html"

    write_csv(batch_csv, BATCH_FIELDS, batches)
    write_csv(investigation_csv, INVESTIGATION_FIELDS, investigations)
    write_csv(attack_csv, ATTACK_FIELDS, attacks)
    write_csv(model_csv, MODEL_FIELDS, models)
    write_csv(prompt_variant_csv, PROMPT_VARIANT_FIELDS, prompt_variants)
    write_csv(reasoning_mode_csv, REASONING_MODE_FIELDS, reasoning_modes)
    write_csv(variant_csv, VARIANT_MODE_FIELDS, variants)
    write_csv(thinking_csv, THINKING_COMPARISON_FIELDS, thinking_comparisons)
    write_csv(single_mode_csv, SINGLE_MODE_FIELDS, single_mode_models)
    dashboard.write_text(
        render_dashboard(
            batches=batches,
            investigations=investigations,
            model_metadata=read_model_metadata(),
            pricing_presets=read_pricing_presets(),
            run_categories=RUN_CATEGORIES["categories"],
            expected_scope=expected_scope(),
        ),
        encoding="utf-8",
    )
    prompt_outputs = write_prompt_variant_summaries(output_dir, investigations)
    manifest = {
        "inputRoot": portable_relative_path(run_root, output_dir),
        "summaryDir": ".",
        "configRepository": CONFIG_REPOSITORY_URL,
        "global": {
            "batchMetricsCsv": portable_relative_path(batch_csv, output_dir),
            "investigationMetricsCsv": portable_relative_path(
                investigation_csv, output_dir
            ),
            "attackRunAveragesCsv": portable_relative_path(attack_csv, output_dir),
            "modelAveragesCsv": portable_relative_path(model_csv, output_dir),
            "promptVariantAveragesCsv": portable_relative_path(
                prompt_variant_csv, output_dir
            ),
            "reasoningModeAveragesCsv": portable_relative_path(
                reasoning_mode_csv, output_dir
            ),
            "variantModeAveragesCsv": portable_relative_path(variant_csv, output_dir),
            "thinkingModeComparisonCsv": portable_relative_path(
                thinking_csv, output_dir
            ),
            "thinkingModeSingleModeModelsCsv": portable_relative_path(
                single_mode_csv, output_dir
            ),
            "dashboardHtml": portable_relative_path(dashboard, output_dir),
            "batchRows": len(batches),
            "investigationRows": len(investigations),
        },
        "promptVariants": prompt_outputs,
        "investigationRows": len(investigations),
        "manifestJson": "manifest.json",
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "input_folder",
        nargs="?",
        default=str(RUN_ROOT),
        help="Dataset folder to scan. Defaults to the repository runs/ folder.",
    )
    parser.add_argument(
        "--output-dir",
        help="Output directory. Defaults to <input-folder>_SUMMARIES.",
    )
    parser.add_argument(
        "--config-dir",
        default=str(PROJECT_ROOT / "config"),
        help="Directory containing benchmark_runs.csv and dashboard config JSON files.",
    )
    parser.add_argument(
        "--clean", action="store_true", help="Remove output directory first."
    )
    parser.add_argument("--rebuild", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    input_root = resolve_path(args.input_folder)
    default_output = (
        RUN_ROOT / "_summaries"
        if args.rebuild and input_root == RUN_ROOT.resolve()
        else default_output_dir(input_root)
    )
    output_dir = (
        Path(args.output_dir).expanduser() if args.output_dir else default_output
    )
    if not output_dir.is_absolute():
        output_dir = Path.cwd() / output_dir
    config_dir = resolve_path(args.config_dir)
    print(
        json.dumps(
            rebuild_outputs(input_root, output_dir, config_dir, clean=args.clean),
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
