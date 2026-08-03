"""Token extraction, derivation, and summary accounting."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .formatting import number, numeric, read_json
from .schemas import TOKEN_FIELDS

COMMERCIAL_TOKEN_PROVIDERS = {"google", "openai", "anthropic"}
THINKING_BLOCK_PATTERN = re.compile(
    r"<(?:think|thinking)\b[^>]*>(.*?)</(?:think|thinking)>",
    flags=re.IGNORECASE | re.DOTALL,
)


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


def commercial_token_provider(
    metadata: dict[str, Any],
    export: dict[str, Any],
) -> bool:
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


def usable_provider_cost(
    cost: float | None,
    counts: dict[str, int],
) -> float | None:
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
        "providerCacheReadTokenCount": (
            str(counts["providerCacheRead"]) if source else ""
        ),
        "cacheWriteTokenCount": str(counts["cacheWrite"]) if source else "",
        "totalTokenCount": str(counts["total"]) if source else "",
        "tokenCountSource": source,
        "openCodeCostUsd": "",
        "tokenCostSource": "",
        "reasoningTokenCountSource": reasoning_source,
        "reasoningTokenShare": number(reasoning_share * 100, 6) if source else "",
    }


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
