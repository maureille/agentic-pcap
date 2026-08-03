"""Repair planning, resume detection, and repaired summary refresh."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..results import (
    INVESTIGATION_PHASE_FIELDS,
    append_variant_summaries,
    numeric_value,
    render_global_dashboard,
    write_batch_metadata,
)
from .locks import exclusive_summary_outputs
from .models import (
    REASONING_MODES,
    VARIANTS,
    BenchmarkTask,
    MatrixConfig,
    RepairPlan,
    task_key,
    task_output_dir,
)
from .process import emit_json


def ordered_unique(values: list[str], preferred_order: list[str]) -> list[str]:
    seen = set(values)
    ordered = [value for value in preferred_order if value in seen]
    ordered.extend(sorted(seen.difference(ordered)))
    return ordered


def complete_investigation_metadata(metadata: Any) -> bool:
    return (
        isinstance(metadata, dict)
        and metadata.get("conclusionStatus") != "ERROR"
        and metadata.get("scoreStatus") is not None
        and numeric_value(metadata.get("durationSeconds")) is not None
        and numeric_value(metadata.get("modelCallCount")) is not None
    )


def task_from_metadata(metadata: dict[str, Any]) -> BenchmarkTask | None:
    try:
        run_id = int(metadata.get("runId"))
    except (TypeError, ValueError):
        return None
    prompt_variant = metadata.get("promptVariant")
    reasoning_mode = metadata.get("reasoningMode")
    if prompt_variant not in VARIANTS or reasoning_mode not in REASONING_MODES:
        return None
    return BenchmarkTask(
        run_id=run_id,
        prompt_variant=str(prompt_variant),
        reasoning_mode=str(reasoning_mode),
    )


def task_key_from_metadata(metadata: dict[str, Any]) -> tuple[str, str, int] | None:
    task = task_from_metadata(metadata)
    return task_key(task) if task is not None else None


def accumulated_repair_metadata(
    metadata: dict[str, Any],
    old_metadata: dict[str, Any],
    *,
    repair_mode: str,
) -> dict[str, Any]:
    old_model_calls = int(numeric_value(old_metadata.get("modelCallCount")) or 0)
    repair_model_calls = int(numeric_value(metadata.get("modelCallCount")) or 0)
    old_tool_calls = int(numeric_value(old_metadata.get("toolCallCount")) or 0)
    repair_tool_calls = int(numeric_value(metadata.get("toolCallCount")) or 0)
    old_duration = numeric_value(old_metadata.get("durationSeconds")) or 0.0
    repair_duration = numeric_value(metadata.get("durationSeconds")) or 0.0

    metadata.update(
        {
            "repairMode": repair_mode,
            "previousModelCallCount": old_model_calls,
            "repairModelCallCount": repair_model_calls,
            "previousToolCallCount": old_tool_calls,
            "repairToolCallCount": repair_tool_calls,
            "previousDurationSeconds": round(old_duration, 3),
            "repairDurationSeconds": round(repair_duration, 3),
            "modelCallCount": old_model_calls + repair_model_calls,
            "toolCallCount": old_tool_calls + repair_tool_calls,
            "durationSeconds": round(old_duration + repair_duration, 3),
        }
    )
    for field in INVESTIGATION_PHASE_FIELDS:
        old_value = numeric_value(old_metadata.get(field))
        repair_value = numeric_value(metadata.get(field))
        if old_value is not None or repair_value is not None:
            metadata[field] = round((old_value or 0.0) + (repair_value or 0.0), 3)
    return metadata


def write_accumulated_repair_metadata(
    metadata: dict[str, Any],
    old_metadata: dict[str, Any],
    *,
    repair_mode: str,
) -> dict[str, Any]:
    updated = accumulated_repair_metadata(
        metadata,
        old_metadata,
        repair_mode=repair_mode,
    )
    output_dir = updated.get("outputDirectory")
    if isinstance(output_dir, str) and output_dir:
        metadata_path = Path(output_dir) / "metadata.json"
        metadata_path.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
    return updated


def repair_batch_metadata(config: MatrixConfig) -> dict[str, Any]:
    path = config.batch_dir / "batch_metadata.json"
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        loaded = {}
    except json.JSONDecodeError:
        loaded = {}
    if not isinstance(loaded, dict):
        raise ValueError(f"Batch metadata for repair must be an object: {path}")
    metadata = dict(loaded)
    task_count = metadata.get("taskCount")
    completed_count = metadata.get("completedInvestigationCount")
    if task_count is not None and (
        isinstance(task_count, bool)
        or not isinstance(task_count, int)
        or task_count <= 0
    ):
        raise ValueError(f"Invalid taskCount in repair batch metadata: {path}")
    if completed_count is not None and (
        isinstance(completed_count, bool)
        or not isinstance(completed_count, int)
        or completed_count < 0
    ):
        raise ValueError(
            f"Invalid completedInvestigationCount in repair batch metadata: {path}"
        )
    if metadata.get("providerId") and metadata.get("providerId") != config.provider_id:
        raise ValueError("--provider does not match repair batch providerId")
    if metadata.get("modelId") and metadata.get("modelId") != config.model_id:
        raise ValueError("--model does not match repair batch modelId")
    return metadata


def metadata_string_values(metadatas: list[dict[str, Any]], field: str) -> list[str]:
    return sorted(
        {
            value.strip()
            for metadata in metadatas
            if isinstance(value := metadata.get(field), str) and value.strip()
        }
    )


def single_metadata_string(
    metadatas: list[dict[str, Any]],
    field: str,
) -> str | None:
    values = metadata_string_values(metadatas, field)
    if len(values) > 1:
        raise ValueError(
            f"--repair-no-conclusion found multiple {field} values in completed "
            f"investigations: {', '.join(values)}"
        )
    return values[0] if values else None


def repair_batch_metadata_from_completed(
    config: MatrixConfig,
    metadatas: list[dict[str, Any]],
) -> dict[str, Any]:
    metadata = repair_batch_metadata(config)
    inferred_provider = single_metadata_string(metadatas, "providerId")
    inferred_model = single_metadata_string(metadatas, "modelId")
    if inferred_provider and inferred_provider != config.provider_id:
        raise ValueError("--provider does not match completed repair investigations")
    if inferred_model and inferred_model != config.model_id:
        raise ValueError("--model does not match completed repair investigations")
    if not isinstance(metadata.get("providerId"), str) or not metadata.get(
        "providerId"
    ):
        metadata["providerId"] = inferred_provider or config.provider_id
    if not isinstance(metadata.get("modelId"), str) or not metadata.get("modelId"):
        metadata["modelId"] = inferred_model or config.model_id
    if not isinstance(metadata.get("reasoningModes"), list):
        metadata["reasoningModes"] = ordered_unique(
            [
                str(value)
                for item in metadatas
                if isinstance(value := item.get("reasoningMode"), str)
            ],
            REASONING_MODES,
        )
    if "runIds" not in metadata:
        metadata["runIds"] = sorted(
            {
                task.run_id
                for item in metadatas
                if (task := task_from_metadata(item)) is not None
            }
        )
    if "taskCount" not in metadata:
        metadata["taskCount"] = len(metadatas)
    if "completedInvestigationCount" not in metadata:
        metadata["completedInvestigationCount"] = len(metadatas)
    return metadata


def load_repair_batch_metadatas(config: MatrixConfig) -> list[dict[str, Any]]:
    metadatas: list[dict[str, Any]] = []
    for metadata_path in sorted(config.batch_dir.rglob("metadata.json")):
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if not complete_investigation_metadata(metadata):
            continue
        task = task_from_metadata(metadata)
        if task is None:
            continue
        metadatas.append(metadata)
    if not metadatas:
        raise ValueError("No completed investigation metadata found for repair.")
    return metadatas


def repair_no_conclusion_plan(config: MatrixConfig) -> RepairPlan:
    metadatas = load_repair_batch_metadatas(config)
    batch_metadata = repair_batch_metadata_from_completed(config, metadatas)
    tasks_by_key: dict[tuple[str, str, int], BenchmarkTask] = {}
    metadata_by_key: dict[tuple[str, str, int], dict[str, Any]] = {}
    pending_old_metadatas: dict[tuple[str, str, int], dict[str, Any]] = {}
    resumed: list[dict[str, Any]] = []
    for metadata in metadatas:
        task = task_from_metadata(metadata)
        assert task is not None
        key = task_key(task)
        tasks_by_key[key] = task
        metadata_by_key[key] = metadata
        if metadata.get("scoreStatus") == "NO CONCLUSION":
            pending_old_metadatas[key] = metadata
        else:
            resumed.append(metadata)

    all_tasks = [tasks_by_key[key] for key in sorted(tasks_by_key)]
    pending_tasks = [tasks_by_key[key] for key in sorted(pending_old_metadatas)]
    completed_run_ids = {task.run_id for task in all_tasks}
    run_ids_from_batch = batch_metadata.get("runIds")
    if isinstance(run_ids_from_batch, list):
        try:
            run_ids = sorted(
                {
                    run_id
                    for value in run_ids_from_batch
                    if (run_id := int(value)) in completed_run_ids
                }
            )
        except (TypeError, ValueError):
            run_ids = sorted({task.run_id for task in all_tasks})
        if not run_ids:
            run_ids = sorted({task.run_id for task in all_tasks})
    else:
        run_ids = sorted({task.run_id for task in all_tasks})
    prompt_variants = ordered_unique(
        [task.prompt_variant for task in all_tasks],
        VARIANTS,
    )
    reasoning_modes = ordered_unique(
        [task.reasoning_mode for task in all_tasks],
        REASONING_MODES,
    )
    return RepairPlan(
        run_ids=run_ids,
        prompt_variants=prompt_variants,
        reasoning_modes=reasoning_modes,
        all_tasks=all_tasks,
        resumed_metadatas=resumed,
        pending_tasks=pending_tasks,
        pending_old_metadatas=pending_old_metadatas,
    )


def completed_resume_metadata(
    task: BenchmarkTask,
    config: MatrixConfig,
) -> dict[str, Any] | None:
    metadata_path = task_output_dir(task, config) / "metadata.json"
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    if not isinstance(metadata, dict):
        return None
    try:
        metadata_run_id = int(metadata.get("runId", -1))
    except (TypeError, ValueError):
        return None
    if metadata_run_id != task.run_id:
        return None
    if metadata.get("promptVariant") != task.prompt_variant:
        return None
    if metadata.get("reasoningMode") != task.reasoning_mode:
        return None
    if metadata.get("conclusionStatus") == "ERROR":
        return None
    if metadata.get("scoreStatus") is None:
        return None
    if numeric_value(metadata.get("durationSeconds")) is None:
        return None
    if numeric_value(metadata.get("modelCallCount")) is None:
        return None
    return metadata


def split_resume_tasks(
    tasks: list[BenchmarkTask],
    config: MatrixConfig,
) -> tuple[list[dict[str, Any]], list[BenchmarkTask]]:
    completed: list[dict[str, Any]] = []
    pending: list[BenchmarkTask] = []
    for task in tasks:
        metadata = completed_resume_metadata(task, config)
        if metadata is None:
            pending.append(task)
        else:
            completed.append(metadata)
    return completed, pending


def refresh_summaries_for_rescored(
    *,
    metadatas: list[dict[str, Any]],
    fallback_config: MatrixConfig,
    no_summary: bool,
) -> None:
    if not metadatas:
        return
    by_batch: dict[str, list[dict[str, Any]]] = {}
    for metadata in metadatas:
        batch_dir = str(
            metadata.get("batchDirectory")
            or Path(metadata["outputDirectory"]).parents[2]
        )
        by_batch.setdefault(batch_dir, []).append(metadata)

    for batch_dir_text, group in by_batch.items():
        batch_dir = Path(batch_dir_text)
        first = group[0]
        timestamp = str(first.get("batchTimestamp") or batch_dir.name)
        config = MatrixConfig(
            opencode_binary=fallback_config.opencode_binary,
            opencode_variant=fallback_config.opencode_variant,
            opencode_thinking=fallback_config.opencode_thinking,
            max_runtime_seconds=fallback_config.max_runtime_seconds,
            max_model_calls=fallback_config.max_model_calls,
            dry_run=False,
            provider_id=str(first.get("providerId") or fallback_config.provider_id),
            model_id=str(first.get("modelId") or fallback_config.model_id),
            model_slug=str(first.get("modelSlug") or fallback_config.model_slug),
            model_ref=str(first.get("modelRef") or fallback_config.model_ref),
            model_output_dir=str(
                first.get("modelOutputDirectory") or fallback_config.model_output_dir
            ),
            batch_timestamp=timestamp,
            batch_dir=batch_dir,
        )
        run_ids = sorted({int(metadata["runId"]) for metadata in group})
        prompt_variants = sorted({str(metadata["promptVariant"]) for metadata in group})
        reasoning_modes = sorted({str(metadata["reasoningMode"]) for metadata in group})
        existing_batch = {}
        batch_metadata_path = batch_dir / "batch_metadata.json"
        if batch_metadata_path.exists():
            try:
                existing_batch = json.loads(
                    batch_metadata_path.read_text(encoding="utf-8")
                )
            except json.JSONDecodeError:
                existing_batch = {}
        started = numeric_value(existing_batch.get("batchStartedAtUnix"))
        finished = numeric_value(existing_batch.get("batchFinishedAtUnix"))
        if started is None:
            started = min(
                numeric_value(metadata.get("startedAtUnix")) or 0 for metadata in group
            )
        if finished is None:
            finished = max(
                numeric_value(metadata.get("finishedAtUnix")) or started
                for metadata in group
            )
        batch_metadata = write_batch_metadata(
            config=config,
            run_ids=run_ids,
            prompt_variants=prompt_variants,
            reasoning_modes=reasoning_modes,
            metadatas=group,
            batch_started_at=started,
            batch_finished_at=finished,
        )
        emit_json({"rescoredBatchMetadata": batch_metadata})
        if not no_summary:
            with exclusive_summary_outputs():
                summaries = append_variant_summaries(
                    timestamp=timestamp,
                    config=config,
                    run_ids=run_ids,
                    prompt_variants=prompt_variants,
                    reasoning_modes=reasoning_modes,
                    metadatas=group,
                )
            emit_json({"rescoredSummaries": summaries})
    if not no_summary:
        with exclusive_summary_outputs():
            emit_json({"globalDashboard": render_global_dashboard()})
