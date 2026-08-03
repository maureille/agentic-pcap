"""Execution of benchmark investigations resumed from saved sessions."""

from __future__ import annotations

import json
import subprocess
import time
from typing import Any

from ..opencode import (
    OPENCODE_PATH_PREFIX,
    TRUNCATED_EXPORT_BYTE_COUNT,
    ExportResolution,
    event_errors,
    extract_final_answer_from_session_export,
    extract_json_events,
    redact_command,
    resolve_session_export,
    run_opencode_export,
)
from ..results import (
    model_call_count,
    model_step_seconds,
    numeric_value,
    score_status,
    tool_call_count,
    tool_execution_seconds,
)
from ..session_render import render_session_exports
from ..workspace import (
    RunPaths,
    capture_file_for_run,
    clean_pcap_workspace,
    pcap_dir_for,
    render_prompt_for_capture,
)
from .locks import exclusive_pcap_workspace
from .models import (
    EXPECTED_ANSWERS,
    BenchmarkInterrupted,
    BenchmarkTask,
    MatrixConfig,
    prompt_path_for,
    task_output_dir,
)
from .process import (
    SHUTDOWN_REQUESTED,
    add_opencode_model_options,
    continuation_prompt,
    emit_json,
    ensure_repair_session_id,
    final_answer_from_live_sources,
    run_command_to_logs,
)


def _run_one_repair_continue_in_exclusive_workspace(
    task: BenchmarkTask,
    config: MatrixConfig,
    max_continuations: int,
    old_metadata: dict[str, Any],
    *,
    workspace_lock_wait_seconds: float = 0.0,
) -> dict[str, Any]:
    preparation_started_at = time.time()
    pcap_dir = pcap_dir_for(task.run_id)
    capture_file = capture_file_for_run(task.run_id, pcap_dir)
    output_dir = task_output_dir(task, config)
    output_dir.mkdir(parents=True, exist_ok=True)
    paths = RunPaths(output_dir)
    paths.validate(root=config.batch_dir)
    old_stdout_path = paths.stdout
    old_events = (
        extract_json_events(old_stdout_path) if old_stdout_path.exists() else []
    )
    session_id, import_audit = ensure_repair_session_id(
        output_dir=output_dir,
        old_metadata=old_metadata,
        events=old_events,
        opencode_binary=config.opencode_binary,
        cwd=pcap_dir,
    )
    if not session_id:
        raise RuntimeError(
            "Cannot repair by continuation because no restorable OpenCode session "
            f"was found: {import_audit.get('opencodeImportError')}"
        )

    removed_workspace_entries = clean_pcap_workspace(pcap_dir, capture_file)
    paths.clean_audit_files(root=config.batch_dir)

    prompt_path = prompt_path_for(task.prompt_variant, task.reasoning_mode)
    prompt_template = prompt_path.read_text(encoding="utf-8")
    prompt = render_prompt_for_capture(prompt_template, capture_file)
    effective_prompt_path = paths.prompt
    effective_prompt_path.write_text(prompt, encoding="utf-8")

    stdout_path = paths.stdout
    stderr_path = paths.stderr
    metadata_path = paths.metadata
    final_path = paths.final_answer
    export_path = paths.export
    raw_export_path = paths.raw_export
    sqlite_export_path = paths.sqlite_export
    export_markdown_path = paths.export_markdown
    export_html_path = paths.export_html
    title = (
        f"network-detection-run{task.run_id}-"
        f"{task.prompt_variant}-{task.reasoning_mode}"
    )
    preparation_finished_at = time.time()

    started_at = time.time()
    process = subprocess.CompletedProcess([], returncode=0)
    run_errors: list[str] = []
    continuation_commands: list[list[str]] = []
    continuation_returncodes: list[int] = []
    events: list[dict[str, Any]] = []
    final_answer, final_answer_source = final_answer_from_live_sources(
        events, session_id
    )

    for _ in range(max_continuations):
        if final_answer or run_errors:
            break
        current_repair_calls = model_call_count(events)
        if (
            config.max_model_calls is not None
            and current_repair_calls >= config.max_model_calls
        ):
            run_errors.append(
                "OpenCode repair continuation reached the configured additional "
                f"model-call limit of {config.max_model_calls} calls."
            )
            break
        continuation_command = [
            config.opencode_binary,
            "run",
            "--session",
            session_id,
            "--dir",
            str(pcap_dir),
            "--model",
            config.model_ref,
            "--format",
            "json",
            "--title",
            title,
            "--dangerously-skip-permissions",
        ]
        add_opencode_model_options(continuation_command, config)
        continuation_command.append(continuation_prompt(task.reasoning_mode))
        try:
            continuation_result = run_command_to_logs(
                command=continuation_command,
                cwd=pcap_dir,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
                timeout_seconds=config.max_runtime_seconds,
                max_model_calls=config.max_model_calls,
                initial_model_calls=current_repair_calls,
                append=bool(continuation_commands),
            )
            process = continuation_result.process
            if continuation_result.fatal_error_message:
                run_errors.append(
                    f"OpenCode fatal error: {continuation_result.fatal_error_message}"
                )
            if continuation_result.model_call_limit_reached:
                run_errors.append(
                    "OpenCode repair continuation exceeded the configured additional "
                    f"model-call limit of {config.max_model_calls} calls."
                )
        except subprocess.TimeoutExpired as error:
            process = subprocess.CompletedProcess(continuation_command, returncode=-9)
            run_errors.append(
                "OpenCode repair continuation exceeded the configured timeout "
                f"of {error.timeout} seconds."
            )
            continuation_commands.append(redact_command(continuation_command))
            continuation_returncodes.append(process.returncode)
            break
        continuation_commands.append(redact_command(continuation_command))
        continuation_returncodes.append(process.returncode)
        events = extract_json_events(stdout_path)
        if run_errors:
            break
        final_answer, final_answer_source = final_answer_from_live_sources(
            events,
            session_id,
        )

    finished_at = time.time()
    events = extract_json_events(stdout_path) if stdout_path.exists() else events
    errors = event_errors(events) + run_errors
    export_returncode = None
    export_resolution = ExportResolution(
        json_text=None,
        source=None,
        completeness_status="NONE",
        opencode_export_json_valid=None,
        opencode_export_byte_count=None,
        opencode_export_truncated_suspected=False,
        canonical_export_json_valid=False,
    )

    export_result = run_opencode_export(config.opencode_binary, session_id, pcap_dir)
    export_returncode = export_result.returncode
    raw_export_path.write_bytes(export_result.stdout_bytes)
    paths.export_stderr.write_bytes(export_result.stderr_bytes)
    export_resolution = resolve_session_export(
        cli_export_json=export_result.stdout_text,
        events=events,
        session_id=session_id,
        title=title,
        directory=str(pcap_dir),
        prompt_text=prompt,
        provider_id=config.provider_id,
        model_id=config.model_id,
        cli_export_byte_count=len(export_result.stdout_bytes),
        cli_export_truncated_suspected=(
            len(export_result.stdout_bytes) == TRUNCATED_EXPORT_BYTE_COUNT
        ),
    )
    if export_resolution.json_text:
        if export_resolution.sqlite_json_text:
            sqlite_export_path.write_text(
                export_resolution.sqlite_json_text,
                encoding="utf-8",
            )
        export_path.write_text(export_resolution.json_text, encoding="utf-8")
        exported_final_answer = extract_final_answer_from_session_export(
            export_resolution.json_text
        )
        final_answer = exported_final_answer
        final_answer_source = (
            f"{export_resolution.source}:assistant_tail"
            if exported_final_answer
            else None
        )

    if any("model-call limit" in error for error in errors):
        final_answer = None
        final_answer_source = None

    render_session_exports(
        export_json=export_resolution.json_text,
        events=events,
        output_dir=output_dir,
        final_answer=final_answer,
        title=title,
        directory=str(pcap_dir),
        prompt_text=prompt,
        provider_id=config.provider_id,
        model_id=config.model_id,
    )

    if final_answer:
        final_path.write_text(final_answer + "\n", encoding="utf-8")
    elif final_path.exists():
        final_path.unlink()

    old_model_calls = int(numeric_value(old_metadata.get("modelCallCount")) or 0)
    repair_model_calls = model_call_count(events)
    old_tool_calls = int(numeric_value(old_metadata.get("toolCallCount")) or 0)
    repair_tool_calls = tool_call_count(events)
    old_duration = numeric_value(old_metadata.get("durationSeconds")) or 0.0
    repair_duration = finished_at - started_at
    status = score_status(task.run_id, final_answer)
    postprocessing_finished_at = time.time()
    metadata = {
        "runId": task.run_id,
        "promptVariant": task.prompt_variant,
        "reasoningMode": task.reasoning_mode,
        "providerId": config.provider_id,
        "modelId": config.model_id,
        "modelSlug": config.model_slug,
        "modelRef": config.model_ref,
        "modelOutputDirectory": config.model_output_dir,
        "batchTimestamp": config.batch_timestamp,
        "batchDirectory": str(config.batch_dir),
        "pcapDirectory": str(pcap_dir),
        "captureFile": capture_file.name,
        "captureFilePath": str(capture_file),
        "pcapWorkspaceCleanupPerformed": True,
        "pcapWorkspaceRemovedEntries": removed_workspace_entries,
        "outputDirectory": str(output_dir),
        "promptPath": str(prompt_path),
        "effectivePromptPath": str(effective_prompt_path),
        "opencodePathPrefix": str(OPENCODE_PATH_PREFIX),
        "opencodeVariant": config.opencode_variant,
        "opencodeThinking": config.opencode_thinking,
        "startedAtUnix": numeric_value(old_metadata.get("startedAtUnix")) or started_at,
        "finishedAtUnix": finished_at,
        "durationSeconds": round(old_duration + repair_duration, 3),
        "workspaceLockWaitSeconds": round(
            (numeric_value(old_metadata.get("workspaceLockWaitSeconds")) or 0.0)
            + workspace_lock_wait_seconds,
            3,
        ),
        "workspacePreparationSeconds": round(
            (numeric_value(old_metadata.get("workspacePreparationSeconds")) or 0.0)
            + (preparation_finished_at - preparation_started_at),
            3,
        ),
        "openCodeSessionSeconds": round(
            (numeric_value(old_metadata.get("openCodeSessionSeconds")) or old_duration)
            + repair_duration,
            3,
        ),
        "postprocessingSeconds": round(
            (numeric_value(old_metadata.get("postprocessingSeconds")) or 0.0)
            + (postprocessing_finished_at - finished_at),
            3,
        ),
        "modelStepSeconds": round(
            (numeric_value(old_metadata.get("modelStepSeconds")) or 0.0)
            + model_step_seconds(events),
            3,
        ),
        "toolExecutionSeconds": round(
            (numeric_value(old_metadata.get("toolExecutionSeconds")) or 0.0)
            + tool_execution_seconds(events),
            3,
        ),
        "command": continuation_commands[0] if continuation_commands else [],
        "maxRuntimeSeconds": config.max_runtime_seconds,
        "maxModelCalls": config.max_model_calls,
        "repairMode": "continue",
        "previousModelCallCount": old_model_calls,
        "repairModelCallCount": repair_model_calls,
        "previousToolCallCount": old_tool_calls,
        "repairToolCallCount": repair_tool_calls,
        "previousDurationSeconds": round(old_duration, 3),
        "repairDurationSeconds": round(repair_duration, 3),
        "continuationCommands": continuation_commands,
        "returnCode": process.returncode,
        "continuationReturnCodes": continuation_returncodes,
        "sessionId": session_id,
        "exportReturnCode": export_returncode,
        "rawStdoutJsonlPath": str(stdout_path) if stdout_path.exists() else None,
        "rawStderrLogPath": str(stderr_path) if stderr_path.exists() else None,
        "rawOpencodeExportPath": str(raw_export_path)
        if raw_export_path.exists()
        else None,
        "opencodeExportStderrPath": str(paths.export_stderr)
        if paths.export_stderr.exists()
        else None,
        "sqliteExportPath": str(sqlite_export_path)
        if sqlite_export_path.exists()
        else None,
        "canonicalExportPath": str(export_path) if export_path.exists() else None,
        "exportMarkdownPath": str(export_markdown_path)
        if export_markdown_path.exists()
        else None,
        "exportHtmlPath": str(export_html_path) if export_html_path.exists() else None,
        "exportRenderSource": export_resolution.source,
        "finalAnswerSource": final_answer_source,
        "exportSource": export_resolution.source,
        "opencodeExportJsonValid": export_resolution.opencode_export_json_valid,
        "opencodeExportByteCount": export_resolution.opencode_export_byte_count,
        "opencodeExportTruncatedSuspected": (
            export_resolution.opencode_export_truncated_suspected
        ),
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
        "modelCallLimitExceeded": any("model-call limit" in error for error in errors),
        "opencodeFatalError": any(
            error.startswith("OpenCode fatal error:") for error in errors
        ),
        **import_audit,
        "finalAnswer": final_answer,
        "expectedAnswer": EXPECTED_ANSWERS.get(task.run_id),
        "scoreStatus": status,
        "conclusionStatus": "CONCLUDED" if final_answer else "NO CONCLUSION",
        "modelCallCount": old_model_calls + repair_model_calls,
        "toolCallCount": old_tool_calls + repair_tool_calls,
        "continuationCount": len(continuation_commands),
        "hadError": bool(errors),
        "errors": errors,
        "benchmarkSucceeded": process.returncode == 0
        and not errors
        and final_answer is not None,
    }
    metadata_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    emit_json(metadata)
    return metadata


def run_one_repair_continue(
    task: BenchmarkTask,
    config: MatrixConfig,
    max_continuations: int,
    old_metadata: dict[str, Any],
    *,
    workspace_lock_wait_seconds: float = 0.0,
) -> dict[str, Any]:
    if config.dry_run:
        raise ValueError("--repair-no-conclusion continue does not support --dry-run")
    if SHUTDOWN_REQUESTED.is_set():
        raise BenchmarkInterrupted("Benchmark shutdown requested before repair.")
    return _run_one_repair_continue_in_exclusive_workspace(
        task,
        config,
        max_continuations,
        old_metadata,
        workspace_lock_wait_seconds=workspace_lock_wait_seconds,
    )
