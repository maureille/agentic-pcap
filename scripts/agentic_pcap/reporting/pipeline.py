"""Reporting pipeline orchestration."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from . import config
from .aggregates import (
    aggregate_rows,
    attack_average_rows,
    model_rows,
    status_summary,
    thinking_mode_tables,
    variant_mode_average_rows,
)
from .artifacts import (
    artifact_batch_record,
    artifact_run_directories,
    artifact_task_record,
    run_id_value,
)
from .dashboard import render_dashboard
from .formatting import portable_relative_path, prompt_sort_key
from .output import (
    clean_output_dir,
    default_output_dir,
    write_csv,
    write_prompt_variant_summaries,
)
from .rows import batch_row, investigation_row
from .schemas import (
    ATTACK_FIELDS,
    BATCH_FIELDS,
    BATCH_TIME_FIELDS,
    INVESTIGATION_FIELDS,
    MODEL_FIELDS,
    PROMPT_VARIANT_FIELDS,
    REASONING_MODE_FIELDS,
    REASONING_MODE_ORDER,
    SINGLE_MODE_FIELDS,
    THINKING_COMPARISON_FIELDS,
    TIME_FIELDS,
    VARIANT_MODE_FIELDS,
)
from .tokens import empty_token_summary, update_token_summary


def collect_records(
    run_root: Path = config.RUN_ROOT,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    task_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for run_dir in artifact_run_directories(run_root):
        task = artifact_task_record(run_dir, run_root)
        if task:
            task_groups[str(run_dir.parents[2])].append(task)

    investigation_rows: list[dict[str, str]] = []
    batch_token_summaries: dict[str, dict[str, int]] = defaultdict(
        empty_token_summary
    )
    batch_status_items: dict[str, list[dict[str, str]]] = defaultdict(list)
    batch_records: dict[str, dict[str, Any]] = {}
    for key, tasks in sorted(task_groups.items()):
        batch_records[key] = artifact_batch_record(Path(key), tasks)
        for task in sorted(
            tasks,
            key=lambda item: (
                prompt_sort_key(str(item.get("promptVariant", ""))),
                REASONING_MODE_ORDER.get(
                    str(item.get("reasoningMode", "")),
                    99,
                ),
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
        for key, metadata in sorted(
            batch_records.items(),
            key=lambda item: item[0],
        )
    ]
    for row in batch_rows:
        row["batchName"] = Path(row.get("batchDirectory", "")).name
        row["timestamp"] = "NA"
        for field in BATCH_TIME_FIELDS:
            row[field] = "NA"

    return batch_rows, investigation_rows


def rebuild_outputs(
    run_root: Path = config.RUN_ROOT,
    output_dir: Path | None = None,
    config_dir: Path | None = None,
    *,
    clean: bool = False,
) -> dict[str, Any]:
    run_root = run_root.resolve()
    requested_output_dir = output_dir or default_output_dir(run_root)
    config_dir = (config_dir or (config.PROJECT_ROOT / "config")).resolve()

    if clean:
        clean_output_dir(requested_output_dir, run_root)
    output_dir = requested_output_dir.resolve()
    if not run_root.is_dir():
        raise FileNotFoundError(f"Input folder does not exist: {run_root}")
    config.configure_paths(config_dir)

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
    write_csv(
        prompt_variant_csv,
        PROMPT_VARIANT_FIELDS,
        prompt_variants,
    )
    write_csv(
        reasoning_mode_csv,
        REASONING_MODE_FIELDS,
        reasoning_modes,
    )
    write_csv(variant_csv, VARIANT_MODE_FIELDS, variants)
    write_csv(
        thinking_csv,
        THINKING_COMPARISON_FIELDS,
        thinking_comparisons,
    )
    write_csv(single_mode_csv, SINGLE_MODE_FIELDS, single_mode_models)
    dashboard.write_text(
        render_dashboard(
            batches=batches,
            investigations=investigations,
            model_metadata=config.read_model_metadata(),
            pricing_presets=config.read_pricing_presets(),
            run_categories=config.RUN_CATEGORIES["categories"],
            expected_scope=config.expected_scope(),
        ),
        encoding="utf-8",
    )
    prompt_outputs = write_prompt_variant_summaries(
        output_dir,
        investigations,
    )
    manifest = {
        "inputRoot": portable_relative_path(run_root, output_dir),
        "summaryDir": ".",
        "configRepository": config.CONFIG_REPOSITORY_URL,
        "global": {
            "batchMetricsCsv": portable_relative_path(batch_csv, output_dir),
            "investigationMetricsCsv": portable_relative_path(
                investigation_csv,
                output_dir,
            ),
            "attackRunAveragesCsv": portable_relative_path(
                attack_csv,
                output_dir,
            ),
            "modelAveragesCsv": portable_relative_path(model_csv, output_dir),
            "promptVariantAveragesCsv": portable_relative_path(
                prompt_variant_csv,
                output_dir,
            ),
            "reasoningModeAveragesCsv": portable_relative_path(
                reasoning_mode_csv,
                output_dir,
            ),
            "variantModeAveragesCsv": portable_relative_path(
                variant_csv,
                output_dir,
            ),
            "thinkingModeComparisonCsv": portable_relative_path(
                thinking_csv,
                output_dir,
            ),
            "thinkingModeSingleModeModelsCsv": portable_relative_path(
                single_mode_csv,
                output_dir,
            ),
            "dashboardHtml": portable_relative_path(
                dashboard,
                output_dir,
            ),
            "batchRows": len(batches),
            "investigationRows": len(investigations),
        },
        "promptVariants": prompt_outputs,
        "investigationRows": len(investigations),
        "manifestJson": "manifest.json",
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest
