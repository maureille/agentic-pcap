"""Inspection and queue construction for repair runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..paths import PROJECT_ROOT
from .config import VARIANTS, normalize_prompt_variants, ordered_unique
from .models import OrchestratorError, QueueItem, RepairCandidate
from .state import (
    RUN_ROOT,
    is_complete_investigation_metadata,
    path_is_under,
)


def resolve_batch_directory(value: str, *, runs_root: Path = RUN_ROOT) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = (PROJECT_ROOT / path).resolve()
    else:
        path = path.resolve()
    if not path_is_under(path, runs_root):
        raise OrchestratorError(f"Batch directory must be inside runs/: {path}")
    if not path.is_dir():
        raise OrchestratorError(f"Batch directory does not exist: {path}")
    return path


def completed_investigation_metadata_entries(
    path: Path,
) -> list[tuple[Path, dict[str, Any]]]:
    entries: list[tuple[Path, dict[str, Any]]] = []
    for metadata_path in sorted(path.rglob("metadata.json")):
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if is_complete_investigation_metadata(metadata):
            entries.append((metadata_path, metadata))
    return entries


def unique_metadata_string(
    entries: list[tuple[Path, dict[str, Any]]],
    field: str,
) -> str | None:
    values = sorted(
        {
            value.strip()
            for _, metadata in entries
            if isinstance(value := metadata.get(field), str) and value.strip()
        }
    )
    if len(values) > 1:
        raise OrchestratorError(
            f"Repair mode found multiple {field} values in completed investigations: "
            f"{', '.join(values)}"
        )
    return values[0] if values else None


def load_repair_batch_metadata(path: Path) -> dict[str, Any]:
    metadata_path = path / "batch_metadata.json"
    metadata: dict[str, Any] = {}
    try:
        loaded = json.loads(metadata_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        loaded = {}
    except json.JSONDecodeError:
        loaded = {}
    if isinstance(loaded, dict):
        metadata = dict(loaded)
    else:
        raise OrchestratorError(f"Batch metadata must be an object: {metadata_path}")

    task_count = metadata.get("taskCount")
    if task_count is not None and (
        isinstance(task_count, bool)
        or not isinstance(task_count, int)
        or task_count <= 0
    ):
        raise OrchestratorError(
            f"Repair batch metadata has invalid taskCount: {metadata_path}"
        )
    completed_count = metadata.get("completedInvestigationCount")
    if completed_count is not None and (
        isinstance(completed_count, bool)
        or not isinstance(completed_count, int)
        or completed_count < 0
    ):
        raise OrchestratorError(
            "Repair batch metadata has invalid completedInvestigationCount: "
            f"{metadata_path}"
        )

    entries = completed_investigation_metadata_entries(path)
    provider = metadata.get("providerId")
    if not isinstance(provider, str) or not provider.strip():
        provider = unique_metadata_string(entries, "providerId")
        if provider:
            metadata["providerId"] = provider
    model_id = metadata.get("modelId")
    if not isinstance(model_id, str) or not model_id.strip():
        model_id = unique_metadata_string(entries, "modelId")
        if model_id:
            metadata["modelId"] = model_id
    if not isinstance(metadata.get("reasoningModes"), list):
        reasoning_modes = ordered_unique(
            [
                str(value)
                for _, item in entries
                if isinstance(value := item.get("reasoningMode"), str)
            ],
            ["no_thinking", "thinking"],
        )
        if reasoning_modes:
            metadata["reasoningModes"] = reasoning_modes
    if not isinstance(metadata.get("opencodeVariant"), str):
        opencode_variant = unique_metadata_string(entries, "opencodeVariant")
        if opencode_variant:
            metadata["opencodeVariant"] = opencode_variant
    if "runIds" not in metadata:
        run_ids: list[int] = []
        for _, item in entries:
            try:
                run_ids.append(int(item.get("runId")))
            except (TypeError, ValueError):
                continue
        run_ids = sorted(set(run_ids))
        if run_ids:
            metadata["runIds"] = run_ids
    if "taskCount" not in metadata and entries:
        metadata["taskCount"] = len(entries)
    if "completedInvestigationCount" not in metadata and entries:
        metadata["completedInvestigationCount"] = len(entries)
    if not metadata and not entries:
        raise OrchestratorError(
            "Repair mode requires batch metadata or at least one completed "
            f"investigation metadata under: {path}"
        )
    return metadata


def repair_candidates_for_batch(path: Path) -> list[RepairCandidate]:
    candidates: list[RepairCandidate] = []
    for metadata_path, metadata in completed_investigation_metadata_entries(path):
        if metadata.get("scoreStatus") != "NO CONCLUSION":
            continue
        run_id = metadata.get("runId")
        prompt_variant = metadata.get("promptVariant")
        reasoning_mode = metadata.get("reasoningMode")
        model_call_count = metadata.get("modelCallCount")
        if (
            not isinstance(run_id, int)
            or not isinstance(prompt_variant, str)
            or not isinstance(reasoning_mode, str)
            or not isinstance(model_call_count, int)
        ):
            continue
        candidates.append(
            RepairCandidate(
                run_id=run_id,
                prompt_variant=prompt_variant,
                reasoning_mode=reasoning_mode,
                model_call_count=model_call_count,
                output_directory=metadata_path.parent,
            )
        )
    return candidates


def scalar_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OrchestratorError(f"Repair batch metadata is missing {label}")
    return value.strip()


def repair_queue_item_from_batch(
    *,
    batch_metadata: dict[str, Any],
    candidates: list[RepairCandidate],
    repair_mode: str,
    max_workers: int,
    max_model_calls: int,
) -> QueueItem:
    provider = scalar_string(batch_metadata.get("providerId"), "providerId")
    model_id = scalar_string(batch_metadata.get("modelId"), "modelId")
    reasoning_modes = batch_metadata.get("reasoningModes")
    if not isinstance(reasoning_modes, list) or len(reasoning_modes) != 1:
        raise OrchestratorError(
            "Repair mode requires exactly one reasoning mode in batch_metadata.json."
        )
    reasoning_mode = scalar_string(reasoning_modes[0], "reasoningModes[0]")
    prompt_variants = ",".join(
        variant
        for variant in VARIANTS
        if any(candidate.prompt_variant == variant for candidate in candidates)
    )
    opencode_variant = (
        str(batch_metadata["opencodeVariant"])
        if isinstance(batch_metadata.get("opencodeVariant"), str)
        else None
    )
    return QueueItem(
        item_id="repair-0001",
        provider=provider,
        model_id=model_id,
        thinking_enabled=reasoning_mode == "thinking",
        batch_count=1,
        opencode_variant=opencode_variant,
        max_workers=max_workers,
        max_model_calls=max_model_calls,
        prompt_variants=normalize_prompt_variants(prompt_variants or "all"),
        repair_mode=repair_mode,
    )


__all__ = [
    "completed_investigation_metadata_entries",
    "load_repair_batch_metadata",
    "repair_candidates_for_batch",
    "repair_queue_item_from_batch",
    "resolve_batch_directory",
    "scalar_string",
    "unique_metadata_string",
]
