"""Execution of new benchmark investigations."""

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
    session_id_from_events,
)
from ..results import (
    model_call_count,
    model_step_seconds,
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
from .locks import PcapWorkspaceLease, exclusive_pcap_workspace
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
    final_answer_from_live_sources,
    run_command_to_logs,
)


def _run_one_in_exclusive_workspace(
    task: BenchmarkTask,
    config: MatrixConfig,
    max_continuations: int,
    *,
    workspace_lock_wait_seconds: float = 0.0,
) -> dict[str, Any]:
    preparation_started_at = time.time()
    pcap_dir = pcap_dir_for(task.run_id)
    capture_file = capture_file_for_run(task.run_id, pcap_dir)
    removed_workspace_entries = (
        [] if config.dry_run else clean_pcap_workspace(pcap_dir, capture_file)
    )
    output_dir = task_output_dir(task, config)
    output_dir.mkdir(parents=True, exist_ok=True)

    prompt_path = prompt_path_for(task.prompt_variant, task.reasoning_mode)
    prompt_template = prompt_path.read_text(encoding="utf-8")
    prompt = render_prompt_for_capture(prompt_template, capture_file)
    paths = RunPaths(output_dir)
    paths.validate(root=config.batch_dir)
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
    if not config.dry_run:
        paths.clean_audit_files(root=config.batch_dir)

    command = [
        config.opencode_binary,
        "run",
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
    add_opencode_model_options(command, config)
    command.append(prompt)
    preparation_finished_at = time.time()

    if config.dry_run:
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
            "pcapWorkspaceCleanupPerformed": False,
            "pcapWorkspaceRemovedEntries": [],
            "outputDirectory": str(output_dir),
            "promptPath": str(prompt_path),
            "effectivePromptPath": str(effective_prompt_path),
            "opencodePathPrefix": str(OPENCODE_PATH_PREFIX),
            "opencodeVariant": config.opencode_variant,
            "opencodeThinking": config.opencode_thinking,
            "workspaceLockWaitSeconds": round(workspace_lock_wait_seconds, 3),
            "workspacePreparationSeconds": round(
                preparation_finished_at - preparation_started_at,
                3,
            ),
            "openCodeSessionSeconds": 0.0,
            "postprocessingSeconds": 0.0,
            "modelStepSeconds": 0.0,
            "toolExecutionSeconds": 0.0,
            "command": redact_command(command),
            "maxRuntimeSeconds": config.max_runtime_seconds,
            "maxModelCalls": config.max_model_calls,
            "repairMode": config.repair_mode,
            "dryRun": True,
            "expectedAnswer": EXPECTED_ANSWERS.get(task.run_id),
            "finalAnswer": None,
            "scoreStatus": "NO CONCLUSION",
            "conclusionStatus": "DRY RUN",
            "modelCallCount": None,
            "toolCallCount": None,
            "continuationCount": 0,
            "benchmarkSucceeded": True,
        }
        metadata_path.write_text(
            json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
        )
        emit_json(metadata)
        return metadata

    started_at = time.time()
    run_errors: list[str] = []
    try:
        command_result = run_command_to_logs(
            command=command,
            cwd=pcap_dir,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            timeout_seconds=config.max_runtime_seconds,
            max_model_calls=config.max_model_calls,
            initial_model_calls=0,
            append=False,
        )
        process = command_result.process
        if command_result.fatal_error_message:
            run_errors.append(
                f"OpenCode fatal error: {command_result.fatal_error_message}"
            )
        if command_result.model_call_limit_reached:
            run_errors.append(
                "OpenCode run exceeded the configured model-call limit "
                f"of {config.max_model_calls} calls."
            )
    except subprocess.TimeoutExpired as error:
        process = subprocess.CompletedProcess(command, returncode=-9)
        run_errors.append(
            f"OpenCode run exceeded the configured timeout of {error.timeout} seconds."
        )
    events = extract_json_events(stdout_path)
    errors = event_errors(events) + run_errors
    session_id = session_id_from_events(events)
    final_answer, final_answer_source = final_answer_from_live_sources(
        events, session_id
    )
    continuation_commands: list[list[str]] = []
    continuation_returncodes: list[int] = []

    for _ in range(max_continuations):
        if run_errors or not session_id:
            break
        final_answer, final_answer_source = final_answer_from_live_sources(
            events,
            session_id,
        )
        if final_answer:
            break
        current_model_calls = model_call_count(events)
        if (
            config.max_model_calls is not None
            and current_model_calls >= config.max_model_calls
        ):
            run_errors.append(
                "OpenCode session reached the configured model-call limit "
                f"of {config.max_model_calls} calls before conclusion."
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
                initial_model_calls=current_model_calls,
                append=True,
            )
            continuation_process = continuation_result.process
            if continuation_result.fatal_error_message:
                run_errors.append(
                    f"OpenCode fatal error: {continuation_result.fatal_error_message}"
                )
            if continuation_result.model_call_limit_reached:
                run_errors.append(
                    "OpenCode session exceeded the configured model-call limit "
                    f"of {config.max_model_calls} calls."
                )
        except subprocess.TimeoutExpired as error:
            continuation_process = subprocess.CompletedProcess(
                continuation_command,
                returncode=-9,
            )
            run_errors.append(
                "OpenCode continuation exceeded the configured timeout "
                f"of {error.timeout} seconds."
            )
            continuation_commands.append(redact_command(continuation_command))
            continuation_returncodes.append(continuation_process.returncode)
            process = continuation_process
            break
        continuation_commands.append(redact_command(continuation_command))
        continuation_returncodes.append(continuation_process.returncode)
        process = continuation_process
        events = extract_json_events(stdout_path)
        errors = event_errors(events) + run_errors
        if run_errors:
            break
        final_answer, final_answer_source = final_answer_from_live_sources(
            events,
            session_id,
        )

    finished_at = time.time()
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

    if session_id:
        export_result = run_opencode_export(
            config.opencode_binary, session_id, pcap_dir
        )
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

    calls = model_call_count(events)
    tools = tool_call_count(events)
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
        "startedAtUnix": started_at,
        "finishedAtUnix": finished_at,
        "durationSeconds": round(finished_at - started_at, 3),
        "workspaceLockWaitSeconds": round(workspace_lock_wait_seconds, 3),
        "workspacePreparationSeconds": round(
            preparation_finished_at - preparation_started_at,
            3,
        ),
        "openCodeSessionSeconds": round(finished_at - started_at, 3),
        "postprocessingSeconds": round(
            postprocessing_finished_at - finished_at,
            3,
        ),
        "modelStepSeconds": round(model_step_seconds(events), 3),
        "toolExecutionSeconds": round(tool_execution_seconds(events), 3),
        "command": redact_command(command),
        "maxRuntimeSeconds": config.max_runtime_seconds,
        "maxModelCalls": config.max_model_calls,
        "repairMode": config.repair_mode,
        "continuationCommands": continuation_commands,
        "returnCode": process.returncode,
        "continuationReturnCodes": continuation_returncodes,
        "sessionId": session_id,
        "exportReturnCode": export_returncode,
        "rawStdoutJsonlPath": str(stdout_path),
        "rawStderrLogPath": str(stderr_path),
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
        "finalAnswer": final_answer,
        "expectedAnswer": EXPECTED_ANSWERS.get(task.run_id),
        "scoreStatus": status,
        "conclusionStatus": "CONCLUDED" if final_answer else "NO CONCLUSION",
        "modelCallCount": calls,
        "toolCallCount": tools,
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


def run_one(
    task: BenchmarkTask,
    config: MatrixConfig,
    max_continuations: int,
) -> dict[str, Any]:
    if config.dry_run:
        return _run_one_in_exclusive_workspace(task, config, max_continuations)
    lock_wait_started_at = time.monotonic()
    with exclusive_pcap_workspace(task.run_id):
        if SHUTDOWN_REQUESTED.is_set():
            raise BenchmarkInterrupted(
                "Benchmark shutdown requested before acquiring the PCAP workspace."
            )
        return _run_one_in_exclusive_workspace(
            task,
            config,
            max_continuations,
            workspace_lock_wait_seconds=time.monotonic() - lock_wait_started_at,
        )


def run_one_with_workspace_lease(
    task: BenchmarkTask,
    config: MatrixConfig,
    max_continuations: int,
    lease: PcapWorkspaceLease,
    workspace_lock_wait_seconds: float,
) -> dict[str, Any]:
    try:
        if SHUTDOWN_REQUESTED.is_set():
            raise BenchmarkInterrupted(
                "Benchmark shutdown requested before starting an acquired "
                "PCAP workspace."
            )
        return _run_one_in_exclusive_workspace(
            task,
            config,
            max_continuations,
            workspace_lock_wait_seconds=workspace_lock_wait_seconds,
        )
    finally:
        lease.release()


def error_metadata_for_task(
    task: BenchmarkTask,
    config: MatrixConfig,
    error: Exception,
    *,
    workspace_lock_wait_seconds: float = 0.0,
) -> dict[str, Any]:
    output_dir = task_output_dir(task, config)
    output_dir.mkdir(parents=True, exist_ok=True)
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
        "outputDirectory": str(output_dir),
        "workspaceLockWaitSeconds": round(workspace_lock_wait_seconds, 3),
        "expectedAnswer": EXPECTED_ANSWERS.get(task.run_id),
        "scoreStatus": "NO CONCLUSION",
        "conclusionStatus": "ERROR",
        "modelCallCount": None,
        "toolCallCount": None,
        "benchmarkSucceeded": False,
        "errors": [str(error)],
    }
    RunPaths(output_dir).metadata.write_text(
        json.dumps(metadata, indent=2) + "\n",
        encoding="utf-8",
    )
    emit_json(metadata)
    return metadata
