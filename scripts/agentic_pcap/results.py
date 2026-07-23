"""Scoring, metadata, summaries, and rescoring."""

from __future__ import annotations

import csv
import json
import re
import subprocess
import sys
from collections import deque
from pathlib import Path
from typing import Any, Protocol

from .opencode import (
    TRUNCATED_EXPORT_BYTE_COUNT,
    event_errors,
    extract_final_answer_from_events,
    extract_final_answer_from_session_export,
    extract_json_events,
    resolve_session_export,
    run_opencode_export,
    session_id_from_events,
)
from .runs import expected_answers_by_run
from .session_render import render_session_exports
from .workspace import PROJECT_ROOT, RunPaths

RUN_ROOT = PROJECT_ROOT / "runs"
SUMMARY_ROOT = RUN_ROOT / "_summaries"
EXPECTED_ANSWERS = expected_answers_by_run()
SUMMARY_PREFIX_COLUMNS = [
    "timestamp",
    "provider",
    "model",
    "modelRef",
    "reasoningMode",
    "opencodeVariant",
    "opencodeThinking",
]
SCHEDULER_BATCH_FIELDS = (
    "schedulerMode",
    "configuredMaxWorkers",
    "distinctPcapWorkspaceCount",
    "schedulerDurationSeconds",
    "maxActiveInvestigationCount",
    "averageActiveInvestigationCount",
    "activeInvestigationSeconds",
    "workerCapacitySeconds",
    "workerUtilizationPercent",
    "pcapWorkspaceCapacitySeconds",
    "pcapWorkspaceUtilizationPercent",
    "idleWorkerSeconds",
    "idleWorkerSecondsWithPendingWork",
    "workspaceLockBlockedSeconds",
    "workspaceLockPollCount",
    "maxWorkspaceLockBlockedCount",
)
INVESTIGATION_PHASE_FIELDS = (
    "workspaceLockWaitSeconds",
    "workspacePreparationSeconds",
    "openCodeSessionSeconds",
    "postprocessingSeconds",
    "modelStepSeconds",
    "toolExecutionSeconds",
)


class MatrixConfig(Protocol):
    opencode_binary: str
    opencode_variant: str | None
    opencode_thinking: bool
    max_runtime_seconds: int | None
    max_model_calls: int | None
    dry_run: bool
    provider_id: str
    model_id: str
    model_slug: str
    model_ref: str
    model_output_dir: str
    batch_timestamp: str
    batch_dir: Path
    repair_mode: str | None


def model_call_count(events: list[dict[str, Any]]) -> int:
    step_starts = sum(1 for event in events if event.get("type") == "step_start")
    if step_starts:
        return step_starts
    return sum(1 for event in events if event.get("type") == "text")


def tool_call_count(events: list[dict[str, Any]]) -> int:
    return sum(1 for event in events if event.get("type") == "tool_use")


def event_timestamp_seconds(event: dict[str, Any]) -> float | None:
    value = event.get("timestamp")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) / 1000


def paired_event_duration_seconds(
    events: list[dict[str, Any]],
    *,
    start_type: str,
    finish_type: str,
) -> float:
    starts: deque[float] = deque()
    total = 0.0
    for event in events:
        timestamp = event_timestamp_seconds(event)
        if timestamp is None:
            continue
        event_type = event.get("type")
        if event_type == start_type:
            starts.append(timestamp)
        elif event_type == finish_type and starts:
            total += max(0.0, timestamp - starts.popleft())
    return total


def model_step_seconds(events: list[dict[str, Any]]) -> float:
    """Approximate model-step wall time from streamed OpenCode step events."""
    return paired_event_duration_seconds(
        events,
        start_type="step_start",
        finish_type="step_finish",
    )


def tool_execution_seconds(events: list[dict[str, Any]]) -> float:
    total = 0.0
    for event in events:
        if event.get("type") != "tool_use":
            continue
        part = event.get("part")
        state = part.get("state") if isinstance(part, dict) else None
        timing = state.get("time") if isinstance(state, dict) else None
        start = timing.get("start") if isinstance(timing, dict) else None
        finish = timing.get("end") if isinstance(timing, dict) else None
        if (
            isinstance(start, (int, float))
            and not isinstance(start, bool)
            and isinstance(finish, (int, float))
            and not isinstance(finish, bool)
        ):
            total += max(0.0, (float(finish) - float(start)) / 1000)
    return total


def score_status(run_id: int, final_answer: str | None) -> str:
    if final_answer is None:
        return "NO CONCLUSION"
    expected = EXPECTED_ANSWERS.get(run_id)
    if expected is None:
        return "NO EXPECTED ANSWER"
    if final_answer == expected:
        return "SUCCESS"
    if final_answer == "No attack detected":
        return "NOT DETECTED"
    if final_answer.startswith("Attack "):
        return "WRONG"
    return "NO CONCLUSION"


def is_stale_export_decode_error(message: str) -> bool:
    normalized = message.lower()
    return "codec can't decode" in normalized and "unexpected end of data" in normalized


def append_summary_csv(
    *,
    csv_path: Path,
    timestamp: str,
    provider_id: str,
    model_id: str,
    model_ref_value: str,
    reasoning_mode: str,
    opencode_variant: str | None,
    opencode_thinking: bool,
    run_ids: list[int],
    values: dict[int, str | int | None],
) -> list[dict[str, str]]:
    run_columns = [f"run{run_id}" for run_id in run_ids]
    fieldnames = SUMMARY_PREFIX_COLUMNS + run_columns
    rows: list[dict[str, str]] = []

    if csv_path.exists():
        with csv_path.open("r", encoding="utf-8", newline="") as csv_file:
            reader = csv.DictReader(csv_file)
            existing_fieldnames = reader.fieldnames or []
            for fieldname in existing_fieldnames:
                if fieldname not in fieldnames:
                    fieldnames.append(fieldname)
            rows.extend(
                {key: value or "" for key, value in row.items()} for row in reader
            )

    row = {
        "timestamp": timestamp,
        "provider": provider_id,
        "model": model_id,
        "modelRef": model_ref_value,
        "reasoningMode": reasoning_mode,
        "opencodeVariant": opencode_variant or "",
        "opencodeThinking": str(opencode_thinking),
    }
    for run_id in run_ids:
        value = values.get(run_id)
        row[f"run{run_id}"] = "" if value is None else str(value)
    rows = [
        item
        for item in rows
        if not all(
            item.get(column, "") == row.get(column, "")
            for column in SUMMARY_PREFIX_COLUMNS
        )
    ]
    rows.append(row)

    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
        writer.writeheader()
        for item in rows:
            writer.writerow(
                {fieldname: item.get(fieldname, "") for fieldname in fieldnames}
            )
    return rows


def append_variant_summaries(
    *,
    timestamp: str,
    config: MatrixConfig,
    run_ids: list[int],
    prompt_variants: list[str],
    reasoning_modes: list[str],
    metadatas: list[dict[str, Any]],
) -> list[dict[str, str | None]]:
    summaries: list[dict[str, str | None]] = []
    for prompt_variant in prompt_variants:
        summary_dir = SUMMARY_ROOT / prompt_variant
        for reasoning_mode in reasoning_modes:
            group = [
                metadata
                for metadata in metadatas
                if metadata.get("promptVariant") == prompt_variant
                and metadata.get("reasoningMode") == reasoning_mode
            ]
            by_run = {int(metadata["runId"]): metadata for metadata in group}
            statuses = {
                run_id: by_run.get(run_id, {}).get("scoreStatus") for run_id in run_ids
            }
            calls = {
                run_id: by_run.get(run_id, {}).get("modelCallCount")
                for run_id in run_ids
            }
            append_summary_csv(
                csv_path=summary_dir / "benchmark_status.csv",
                timestamp=timestamp,
                provider_id=config.provider_id,
                model_id=config.model_id,
                model_ref_value=config.model_ref,
                reasoning_mode=reasoning_mode,
                opencode_variant=config.opencode_variant,
                opencode_thinking=config.opencode_thinking,
                run_ids=run_ids,
                values=statuses,
            )
            append_summary_csv(
                csv_path=summary_dir / "benchmark_call_counts.csv",
                timestamp=timestamp,
                provider_id=config.provider_id,
                model_id=config.model_id,
                model_ref_value=config.model_ref,
                reasoning_mode=reasoning_mode,
                opencode_variant=config.opencode_variant,
                opencode_thinking=config.opencode_thinking,
                run_ids=run_ids,
                values=calls,
            )
        summaries.append(
            {
                "promptVariant": prompt_variant,
                "statusSummaryCsv": str(summary_dir / "benchmark_status.csv"),
                "callsSummaryCsv": str(summary_dir / "benchmark_call_counts.csv"),
                "summaryHtml": None,
            }
        )
    return summaries


def numeric_value(value: Any) -> float | None:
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


def build_batch_metadata(
    *,
    config: MatrixConfig,
    run_ids: list[int],
    prompt_variants: list[str],
    reasoning_modes: list[str],
    metadatas: list[dict[str, Any]],
    batch_started_at: float,
    batch_finished_at: float,
    scheduler_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    completed = [
        metadata
        for metadata in metadatas
        if numeric_value(metadata.get("durationSeconds")) is not None
        and numeric_value(metadata.get("modelCallCount")) is not None
    ]
    concluded = [
        metadata
        for metadata in metadatas
        if metadata.get("conclusionStatus") == "CONCLUDED"
    ]
    total_model_calls = int(
        sum(
            numeric_value(metadata.get("modelCallCount")) or 0 for metadata in metadatas
        )
    )
    total_tool_calls = int(
        sum(numeric_value(metadata.get("toolCallCount")) or 0 for metadata in metadatas)
    )
    batch_duration = round(batch_finished_at - batch_started_at, 3)
    average_seconds_per_request = (
        batch_duration / total_model_calls if total_model_calls else None
    )
    average_requests_per_investigation = (
        total_model_calls / len(completed) if completed else None
    )
    estimated_seconds_per_investigation = (
        average_seconds_per_request * average_requests_per_investigation
        if average_seconds_per_request is not None
        and average_requests_per_investigation is not None
        else None
    )
    phase_totals: dict[str, float] = {}
    for field in INVESTIGATION_PHASE_FIELDS:
        values = [
            value
            for metadata in metadatas
            if (value := numeric_value(metadata.get(field))) is not None
        ]
        if values:
            phase_totals[f"total{field[0].upper()}{field[1:]}"] = round(
                sum(values),
                3,
            )

    metadata = {
        "providerId": config.provider_id,
        "modelId": config.model_id,
        "modelSlug": config.model_slug,
        "modelRef": config.model_ref,
        "modelOutputDirectory": config.model_output_dir,
        "batchTimestamp": config.batch_timestamp,
        "batchDirectory": str(config.batch_dir),
        "runIds": run_ids,
        "promptVariants": prompt_variants,
        "reasoningModes": reasoning_modes,
        "opencodeVariant": config.opencode_variant,
        "opencodeThinking": config.opencode_thinking,
        "repairMode": config.repair_mode,
        "batchStartedAtUnix": batch_started_at,
        "batchFinishedAtUnix": batch_finished_at,
        "batchDurationSeconds": batch_duration,
        "taskCount": len(metadatas),
        "completedInvestigationCount": len(completed),
        "concludedInvestigationCount": len(concluded),
        "totalModelCallCount": total_model_calls,
        "totalToolCallCount": total_tool_calls,
        "averageSecondsPerModelRequest": round(average_seconds_per_request, 6)
        if average_seconds_per_request is not None
        else None,
        "averageRequestsPerInvestigation": round(average_requests_per_investigation, 6)
        if average_requests_per_investigation is not None
        else None,
        "estimatedSecondsPerInvestigation": round(
            estimated_seconds_per_investigation, 6
        )
        if estimated_seconds_per_investigation is not None
        else None,
        **phase_totals,
    }
    if scheduler_metrics:
        metadata.update(scheduler_metrics)
    return metadata


def apply_batch_duration_adjustment(
    metadata: dict[str, Any],
    existing_metadata: dict[str, Any],
) -> dict[str, Any]:
    call_adjustment = numeric_value(existing_metadata.get("batchModelCallAdjustment"))
    if call_adjustment is not None and call_adjustment != 0:
        raw_model_calls = numeric_value(metadata.get("totalModelCallCount")) or 0
        adjusted_model_calls = max(0, raw_model_calls + call_adjustment)
        metadata.update(
            {
                "rawTotalModelCallCount": int(raw_model_calls),
                "batchModelCallAdjustment": int(call_adjustment),
                "batchModelCallAdjustmentReason": existing_metadata.get(
                    "batchModelCallAdjustmentReason"
                ),
                "totalModelCallCount": int(adjusted_model_calls),
            }
        )

    adjustment = numeric_value(existing_metadata.get("batchDurationAdjustmentSeconds"))
    if adjustment is None or adjustment == 0:
        return metadata
    raw_duration = numeric_value(metadata.get("batchDurationSeconds")) or 0
    adjusted_duration = max(0, raw_duration + adjustment)
    total_model_calls = numeric_value(metadata.get("totalModelCallCount")) or 0
    completed = numeric_value(metadata.get("completedInvestigationCount")) or 0
    average_seconds_per_request = (
        adjusted_duration / total_model_calls if total_model_calls else None
    )
    average_requests_per_investigation = (
        total_model_calls / completed if completed else None
    )
    estimated_seconds_per_investigation = (
        average_seconds_per_request * average_requests_per_investigation
        if average_seconds_per_request is not None
        and average_requests_per_investigation is not None
        else None
    )
    metadata.update(
        {
            "rawBatchDurationSeconds": round(raw_duration, 3),
            "batchDurationAdjustmentSeconds": round(adjustment, 3),
            "batchDurationAdjustmentReason": existing_metadata.get(
                "batchDurationAdjustmentReason"
            ),
            "batchDurationAdjustmentStartUtc": existing_metadata.get(
                "batchDurationAdjustmentStartUtc"
            ),
            "batchDurationAdjustmentEndUtc": existing_metadata.get(
                "batchDurationAdjustmentEndUtc"
            ),
            "batchDurationSeconds": round(adjusted_duration, 3),
            "averageSecondsPerModelRequest": round(average_seconds_per_request, 6)
            if average_seconds_per_request is not None
            else None,
            "estimatedSecondsPerInvestigation": round(
                estimated_seconds_per_investigation, 6
            )
            if estimated_seconds_per_investigation is not None
            else None,
        }
    )
    return metadata


def recompute_batch_duration_derived_fields(metadata: dict[str, Any]) -> None:
    batch_duration = numeric_value(metadata.get("batchDurationSeconds"))
    total_model_calls = numeric_value(metadata.get("totalModelCallCount")) or 0
    completed = numeric_value(metadata.get("completedInvestigationCount")) or 0
    average_seconds_per_request = (
        batch_duration / total_model_calls
        if batch_duration is not None and total_model_calls
        else None
    )
    average_requests_per_investigation = (
        total_model_calls / completed if completed else None
    )
    estimated_seconds_per_investigation = (
        average_seconds_per_request * average_requests_per_investigation
        if average_seconds_per_request is not None
        and average_requests_per_investigation is not None
        else None
    )
    metadata["averageSecondsPerModelRequest"] = (
        round(average_seconds_per_request, 6)
        if average_seconds_per_request is not None
        else None
    )
    metadata["averageRequestsPerInvestigation"] = (
        round(average_requests_per_investigation, 6)
        if average_requests_per_investigation is not None
        else None
    )
    metadata["estimatedSecondsPerInvestigation"] = (
        round(estimated_seconds_per_investigation, 6)
        if estimated_seconds_per_investigation is not None
        else None
    )


def accumulate_repair_batch_duration(
    metadata: dict[str, Any],
    existing_metadata: dict[str, Any],
) -> dict[str, Any]:
    previous_duration = numeric_value(existing_metadata.get("batchDurationSeconds"))
    repair_duration = numeric_value(metadata.get("batchDurationSeconds"))
    if previous_duration is None or repair_duration is None:
        return metadata
    metadata.update(
        {
            "previousBatchDurationSeconds": round(previous_duration, 3),
            "repairBatchDurationSeconds": round(repair_duration, 3),
            "batchDurationSeconds": round(previous_duration + repair_duration, 3),
        }
    )
    recompute_batch_duration_derived_fields(metadata)
    return metadata


def write_batch_metadata(
    *,
    config: MatrixConfig,
    run_ids: list[int],
    prompt_variants: list[str],
    reasoning_modes: list[str],
    metadatas: list[dict[str, Any]],
    batch_started_at: float,
    batch_finished_at: float,
    scheduler_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    batch_metadata_path = config.batch_dir / "batch_metadata.json"
    existing_metadata: dict[str, Any] = {}
    if batch_metadata_path.exists():
        try:
            existing_metadata = json.loads(
                batch_metadata_path.read_text(encoding="utf-8")
            )
        except json.JSONDecodeError:
            existing_metadata = {}
    metadata = build_batch_metadata(
        config=config,
        run_ids=run_ids,
        prompt_variants=prompt_variants,
        reasoning_modes=reasoning_modes,
        metadatas=metadatas,
        batch_started_at=batch_started_at,
        batch_finished_at=batch_finished_at,
        scheduler_metrics=scheduler_metrics,
    )
    if scheduler_metrics is None:
        for field in SCHEDULER_BATCH_FIELDS:
            if field in existing_metadata:
                metadata[field] = existing_metadata[field]
        if (
            not any(
                numeric_value(item.get("workspaceLockWaitSeconds")) is not None
                for item in metadatas
            )
            and "totalWorkspaceLockWaitSeconds" in existing_metadata
        ):
            metadata["totalWorkspaceLockWaitSeconds"] = existing_metadata[
                "totalWorkspaceLockWaitSeconds"
            ]
    if config.repair_mode:
        metadata = accumulate_repair_batch_duration(metadata, existing_metadata)
    else:
        metadata = apply_batch_duration_adjustment(metadata, existing_metadata)
    config.batch_dir.mkdir(parents=True, exist_ok=True)
    batch_metadata_path.write_text(
        json.dumps(metadata, indent=2) + "\n",
        encoding="utf-8",
    )
    return metadata


def render_global_dashboard() -> dict[str, Any] | None:
    renderer = PROJECT_ROOT / "scripts" / "render_general_dashboard.py"
    if not renderer.exists():
        return None
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(renderer),
            str(RUN_ROOT),
            "--output-dir",
            str(SUMMARY_ROOT),
            "--config-dir",
            str(PROJECT_ROOT / "config"),
            "--clean",
        ],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        error_dir = SUMMARY_ROOT / "global"
        error_dir.mkdir(parents=True, exist_ok=True)
        (error_dir / "dashboard.error.log").write_text(
            result.stderr or result.stdout,
            encoding="utf-8",
        )
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"stdout": result.stdout.strip()}


def parse_existing_outputs(
    *,
    run_ids: list[int],
    model_output_dir: str,
    prompt_variants: list[str],
    reasoning_modes: list[str],
) -> list[dict[str, Any]]:
    parsed: list[dict[str, Any]] = []
    model_root = RUN_ROOT / model_output_dir
    if not model_root.exists():
        return parsed
    for batch_dir in sorted(path for path in model_root.iterdir() if path.is_dir()):
        for prompt_variant in prompt_variants:
            for reasoning_mode in reasoning_modes:
                mode_root = batch_dir / prompt_variant / reasoning_mode
                for run_id in run_ids:
                    output_dir = mode_root / f"run{run_id}"
                    paths = RunPaths(output_dir)
                    stdout_path = paths.stdout
                    metadata_path = paths.metadata
                    if metadata_path.exists():
                        try:
                            metadata = json.loads(
                                metadata_path.read_text(encoding="utf-8")
                            )
                        except json.JSONDecodeError:
                            metadata = {}
                    else:
                        metadata = {}
                    export_path = paths.export
                    final_answer = None
                    if export_path.exists():
                        try:
                            final_answer = extract_final_answer_from_session_export(
                                export_path.read_text(
                                    encoding="utf-8", errors="replace"
                                )
                            )
                        except (json.JSONDecodeError, TypeError, ValueError):
                            final_answer = None
                    if stdout_path.exists():
                        events = extract_json_events(stdout_path)
                        if final_answer is None:
                            final_answer = metadata.get("finalAnswer")
                        if final_answer is None:
                            final_answer = extract_final_answer_from_events(events)
                        calls = model_call_count(events)
                        tools = tool_call_count(events)
                    else:
                        if final_answer is None:
                            final_answer = metadata.get("finalAnswer")
                        calls = metadata.get("modelCallCount")
                        tools = metadata.get("toolCallCount")
                    if not metadata and not stdout_path.exists():
                        continue
                    parsed.append(
                        {
                            "runId": run_id,
                            "batchTimestamp": batch_dir.name,
                            "promptVariant": prompt_variant,
                            "reasoningMode": reasoning_mode,
                            "outputDirectory": str(output_dir),
                            "finalAnswer": final_answer,
                            "expectedAnswer": EXPECTED_ANSWERS.get(run_id),
                            "scoreStatus": metadata.get("scoreStatus")
                            or score_status(run_id, final_answer),
                            "conclusionStatus": metadata.get("conclusionStatus")
                            or ("CONCLUDED" if final_answer else "NO CONCLUSION"),
                            "modelCallCount": calls,
                            "toolCallCount": tools,
                        }
                    )
    return parsed


def read_text_if_exists(path: Path) -> str | None:
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def read_prompt_for_metadata(metadata: dict[str, Any], output_dir: Path) -> str | None:
    for key in ("effectivePromptPath", "promptPath"):
        value = metadata.get(key)
        if isinstance(value, str):
            path = Path(value)
            if path.exists():
                return path.read_text(encoding="utf-8", errors="replace")
    prompt_path = output_dir / "prompt.md"
    if prompt_path.exists():
        return prompt_path.read_text(encoding="utf-8", errors="replace")
    return None


def event_time_bounds(
    events: list[dict[str, Any]],
) -> tuple[float | None, float | None]:
    timestamps: list[float] = []
    for event in events:
        value = event.get("timestamp")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        timestamp = float(value)
        if timestamp > 10_000_000_000:
            timestamp /= 1000
        timestamps.append(timestamp)
    if not timestamps:
        return None, None
    return min(timestamps), max(timestamps)


def rescore_output_dir(
    output_dir: Path, *, opencode_binary: str = "opencode"
) -> dict[str, Any] | None:
    paths = RunPaths(output_dir)
    metadata_path = paths.metadata
    stdout_path = paths.stdout
    if not metadata_path.exists() and not stdout_path.exists():
        return None

    metadata: dict[str, Any] = {}
    if metadata_path.exists():
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            metadata = {}

    events = extract_json_events(stdout_path) if stdout_path.exists() else []
    session_id = metadata.get("sessionId")
    if not isinstance(session_id, str):
        session_id = session_id_from_events(events)

    run_id_value = metadata.get("runId")
    if not isinstance(run_id_value, int):
        match = re.search(r"run(\d+)", output_dir.name)
        run_id_value = int(match.group(1)) if match else None
    if not isinstance(run_id_value, int):
        return None

    prompt_variant = str(metadata.get("promptVariant") or output_dir.parent.parent.name)
    reasoning_mode = str(metadata.get("reasoningMode") or output_dir.parent.name)
    provider_id = str(metadata.get("providerId") or "")
    model_id = str(metadata.get("modelId") or "")
    title = f"network-detection-run{run_id_value}-{prompt_variant}-{reasoning_mode}"
    pcap_dir = str(metadata.get("pcapDirectory") or "")
    prompt_text = read_prompt_for_metadata(metadata, output_dir)

    raw_export_path = paths.raw_export
    export_stderr_path = paths.export_stderr
    export_returncode = metadata.get("exportReturnCode")
    raw_export_byte_count = None
    raw_export_truncated_suspected = None
    if session_id and not raw_export_path.exists():
        export_cwd = (
            Path(pcap_dir) if pcap_dir and Path(pcap_dir).exists() else PROJECT_ROOT
        )
        export_result = run_opencode_export(opencode_binary, session_id, export_cwd)
        export_returncode = export_result.returncode
        raw_export_path.write_bytes(export_result.stdout_bytes)
        export_stderr_path.write_bytes(export_result.stderr_bytes)
        raw_export_byte_count = len(export_result.stdout_bytes)
        raw_export_truncated_suspected = (
            raw_export_byte_count == TRUNCATED_EXPORT_BYTE_COUNT
        )

    sqlite_export_path = paths.sqlite_export
    export_path = paths.export
    if not raw_export_path.exists() and export_path.exists():
        raw_export_path.write_text(
            export_path.read_text(encoding="utf-8", errors="replace"),
            encoding="utf-8",
        )
    if raw_export_path.exists() and raw_export_byte_count is None:
        raw_export_byte_count = raw_export_path.stat().st_size
        raw_export_truncated_suspected = (
            raw_export_byte_count == TRUNCATED_EXPORT_BYTE_COUNT
        )
    raw_export_json = read_text_if_exists(raw_export_path)
    saved_sqlite_export_json = read_text_if_exists(sqlite_export_path)
    saved_canonical_export_json = read_text_if_exists(export_path)
    saved_canonical_complete = metadata.get("exportCompletenessStatus") == "COMPLETE"

    export_resolution = resolve_session_export(
        cli_export_json=raw_export_json,
        events=events,
        session_id=session_id,
        title=title,
        directory=pcap_dir,
        prompt_text=prompt_text,
        provider_id=provider_id or None,
        model_id=model_id or None,
        saved_sqlite_export_json=saved_sqlite_export_json,
        saved_canonical_export_json=saved_canonical_export_json,
        saved_canonical_complete=saved_canonical_complete,
        cli_export_byte_count=raw_export_byte_count,
        cli_export_truncated_suspected=raw_export_truncated_suspected,
    )
    if export_resolution.json_text:
        if export_resolution.sqlite_json_text:
            sqlite_export_path.write_text(
                export_resolution.sqlite_json_text,
                encoding="utf-8",
            )
        export_path.write_text(export_resolution.json_text, encoding="utf-8")

    final_answer = None
    final_answer_source = None
    if export_resolution.json_text:
        final_answer = extract_final_answer_from_session_export(
            export_resolution.json_text
        )
        if final_answer:
            final_answer_source = f"{export_resolution.source}:assistant_tail"
    if not final_answer:
        final_answer = extract_final_answer_from_events(events)
        if final_answer:
            final_answer_source = "opencode_stdout_jsonl:assistant_tail"

    render_session_exports(
        export_json=export_resolution.json_text,
        events=events,
        output_dir=output_dir,
        final_answer=final_answer,
        title=title,
        directory=pcap_dir,
        prompt_text=prompt_text,
        provider_id=provider_id or None,
        model_id=model_id or None,
    )

    final_path = paths.final_answer
    if final_answer:
        final_path.write_text(final_answer + "\n", encoding="utf-8")
    elif final_path.exists():
        final_path.unlink()

    errors = event_errors(events)
    if not errors and isinstance(metadata.get("errors"), list):
        errors = [
            str(error)
            for error in metadata.get("errors")
            if error and not is_stale_export_decode_error(str(error))
        ]
    return_code = metadata.get("returnCode")
    if not isinstance(return_code, int):
        return_code = 0 if final_answer and not errors else 1
    event_started_at, event_finished_at = event_time_bounds(events)
    started_at = numeric_value(metadata.get("startedAtUnix")) or event_started_at
    finished_at = numeric_value(metadata.get("finishedAtUnix")) or event_finished_at
    duration_seconds = numeric_value(metadata.get("durationSeconds"))
    if duration_seconds is None and started_at is not None and finished_at is not None:
        duration_seconds = max(0.0, round(finished_at - started_at, 3))
    score = score_status(run_id_value, final_answer)
    metadata.update(
        {
            "runId": run_id_value,
            "promptVariant": prompt_variant,
            "reasoningMode": reasoning_mode,
            "startedAtUnix": started_at,
            "finishedAtUnix": finished_at,
            "durationSeconds": duration_seconds,
            "returnCode": return_code,
            "sessionId": session_id,
            "exportReturnCode": export_returncode,
            "exportMarkdownPath": str(paths.export_markdown)
            if paths.export_markdown.exists()
            else None,
            "exportHtmlPath": str(paths.export_html)
            if paths.export_html.exists()
            else None,
            "exportRenderSource": export_resolution.source,
            "finalAnswerSource": final_answer_source,
            "exportSource": export_resolution.source,
            "rawStdoutJsonlPath": str(stdout_path) if stdout_path.exists() else None,
            "rawStderrLogPath": str(paths.stderr) if paths.stderr.exists() else None,
            "rawOpencodeExportPath": str(raw_export_path)
            if raw_export_path.exists()
            else None,
            "opencodeExportStderrPath": str(export_stderr_path)
            if export_stderr_path.exists()
            else None,
            "sqliteExportPath": str(sqlite_export_path)
            if sqlite_export_path.exists()
            else None,
            "canonicalExportPath": str(export_path) if export_path.exists() else None,
            "opencodeExportJsonValid": export_resolution.opencode_export_json_valid,
            "opencodeExportByteCount": export_resolution.opencode_export_byte_count,
            "opencodeExportTruncatedSuspected": export_resolution.opencode_export_truncated_suspected,
            "sqliteExportJsonValid": export_resolution.sqlite_export_json_valid,
            "sqliteExportByteCount": export_resolution.sqlite_export_byte_count,
            "canonicalExportJsonValid": export_resolution.canonical_export_json_valid,
            "canonicalMessageCount": export_resolution.canonical_message_count,
            "canonicalPartCount": export_resolution.canonical_part_count,
            "canonicalTextPartCount": export_resolution.canonical_text_part_count,
            "canonicalReasoningPartCount": export_resolution.canonical_reasoning_part_count,
            "canonicalToolPartCount": export_resolution.canonical_tool_part_count,
            "exportCompletenessStatus": export_resolution.completeness_status,
            "exportResolutionError": export_resolution.error,
            "finalAnswer": final_answer,
            "expectedAnswer": EXPECTED_ANSWERS.get(run_id_value),
            "scoreStatus": score,
            "conclusionStatus": "CONCLUDED" if final_answer else "NO CONCLUSION",
            "modelCallCount": model_call_count(events)
            if events
            else metadata.get("modelCallCount"),
            "toolCallCount": tool_call_count(events)
            if events
            else metadata.get("toolCallCount"),
            "hadError": bool(errors),
            "errors": errors,
            "benchmarkSucceeded": return_code == 0
            and not errors
            and final_answer is not None,
        }
    )
    metadata_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return metadata


def rescore_existing_outputs(
    *,
    run_ids: list[int],
    model_output_dir: str,
    prompt_variants: list[str],
    reasoning_modes: list[str],
    opencode_binary: str = "opencode",
) -> list[dict[str, Any]]:
    rescored: list[dict[str, Any]] = []
    model_root = RUN_ROOT / model_output_dir
    if not model_root.exists():
        return rescored
    for batch_dir in sorted(path for path in model_root.iterdir() if path.is_dir()):
        for prompt_variant in prompt_variants:
            for reasoning_mode in reasoning_modes:
                mode_root = batch_dir / prompt_variant / reasoning_mode
                for run_id in run_ids:
                    metadata = rescore_output_dir(
                        mode_root / f"run{run_id}",
                        opencode_binary=opencode_binary,
                    )
                    if metadata:
                        rescored.append(metadata)
    return rescored
