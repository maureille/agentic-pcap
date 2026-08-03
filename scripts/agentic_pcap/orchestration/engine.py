"""Execution engine for queued orchestration batches."""

from __future__ import annotations

import concurrent.futures
import subprocess
from pathlib import Path
from typing import Any

from .commands import (
    build_benchmark_command,
    derive_max_workers,
    effective_max_model_calls,
    render_vllm_command,
    runner_runs_for_batch,
    validate_queue_item,
)
from .config import model_by_id, normalize_prompt_variants
from .interaction import (
    batch_label,
    model_call_limit_label,
    vllm_identity_label,
)
from .models import (
    OrchestratorConfig,
    OrchestratorError,
    QueueItem,
    RemoteVllmHandle,
    SshConnection,
    VllmServerIdentity,
)
from .remote import (
    resolve_ssh_connection,
    start_remote_vllm_server,
    stop_active_runner_processes,
    stop_remote_vllm_server,
)
from .runner_protocol import run_benchmark_batch
from .state import (
    STATE_LOCK,
    hydrate_state_runner_runs,
    is_complete_batch_directory,
    log_status,
    now_utc_label,
    save_state,
)


def desired_identity(batch: dict[str, Any], ssh: SshConnection) -> VllmServerIdentity:
    return VllmServerIdentity(
        model_id=str(batch["modelId"]),
        thinking_enabled=bool(batch.get("thinkingEnabled")),
        host=ssh.host,
        user=ssh.user,
        ssh_port=ssh.port,
    )


def item_for_batch(batch: dict[str, Any]) -> QueueItem:
    max_workers = batch.get("maxWorkers")
    max_model_calls = batch.get("maxModelCalls")
    prompt_variants = batch.get("promptVariants")
    if max_model_calls is not None and (
        isinstance(max_model_calls, bool)
        or not isinstance(max_model_calls, int)
        or max_model_calls < 0
    ):
        raise OrchestratorError(
            f"Batch {batch.get('batchId', 'unknown')} has invalid maxModelCalls"
        )
    return QueueItem(
        item_id=str(batch.get("queueItemId") or batch["batchId"]),
        provider=str(batch["provider"]),
        model_id=str(batch["modelId"]),
        thinking_enabled=bool(batch.get("thinkingEnabled")),
        batch_count=1,
        opencode_variant=(
            str(batch["opencodeVariant"])
            if isinstance(batch.get("opencodeVariant"), str)
            else None
        ),
        max_workers=(
            max_workers
            if isinstance(max_workers, int) and not isinstance(max_workers, bool)
            else None
        ),
        max_model_calls=max_model_calls,
        prompt_variants=normalize_prompt_variants(
            prompt_variants if isinstance(prompt_variants, str) else None
        ),
        repair_mode=(
            str(batch["repairMode"])
            if isinstance(batch.get("repairMode"), str)
            else None
        ),
    )


def vllm_batch_compatibility_key(batch: dict[str, Any]) -> tuple[str, bool] | None:
    if batch.get("provider") != "vllm":
        return None
    return str(batch.get("modelId")), bool(batch.get("thinkingEnabled"))


def prepare_batch_run(
    *,
    config: OrchestratorConfig,
    batch: dict[str, Any],
    max_workers: int,
    state: dict[str, Any],
    state_path: Path,
    batch_number: int,
    total_batches: int,
) -> list[str]:
    with STATE_LOCK:
        batch["status"] = "running"
        batch["startedAtUtc"] = now_utc_label()
        batch["maxWorkers"] = max_workers
        batch["maxModelCalls"] = effective_max_model_calls(
            config, item_for_batch(batch)
        )
        runner_runs = runner_runs_for_batch(config, state, batch)
        batch["runnerRuns"] = runner_runs
        command = build_benchmark_command(
            config,
            item_for_batch(batch),
            max_workers=max_workers,
            runs=runner_runs,
        )
        resume_batch_directory = batch.get("resumeBatchDirectory")
        if isinstance(resume_batch_directory, str) and resume_batch_directory:
            command.extend(["--resume-batch-dir", resume_batch_directory])
        repair_mode = batch.get("repairMode")
        if isinstance(repair_mode, str) and repair_mode:
            command.extend(["--repair-no-conclusion", repair_mode])
        batch["benchmarkCommand"] = command
        save_state(state, state_path)
    log_status(
        f"Running batch {batch_number}/{total_batches}: "
        f"{batch_label(batch)}, max workers {max_workers}, "
        f"max model calls {model_call_limit_label(batch['maxModelCalls'])}.",
        state_path=state_path,
    )
    return command


def finalize_batch_run(
    *,
    batch: dict[str, Any],
    result: subprocess.CompletedProcess[str],
    state: dict[str, Any],
    state_path: Path,
    batch_number: int,
    total_batches: int,
) -> None:
    with STATE_LOCK:
        batch["returnCode"] = result.returncode
        batch["finishedAtUtc"] = now_utc_label()
        batch_dir = batch.get("batchDirectory")
        complete = (
            isinstance(batch_dir, str)
            and batch_dir
            and is_complete_batch_directory(Path(batch_dir))
        )
        batch["status"] = "completed" if complete else "failed"
        save_state(state, state_path)
    if complete:
        log_status(
            f"Batch {batch_number}/{total_batches} completed: {batch_label(batch)}.",
            state_path=state_path,
        )
        return
    log_status(
        f"Batch {batch_number}/{total_batches} failed: "
        f"{batch_label(batch)} did not produce complete metadata.",
        state_path=state_path,
    )
    raise OrchestratorError(
        f"Batch {batch_number}/{total_batches} did not produce complete metadata"
    )


def mark_batch_failed(
    *,
    batch: dict[str, Any],
    error: Exception,
    state: dict[str, Any],
    state_path: Path,
    batch_number: int,
    total_batches: int,
) -> None:
    with STATE_LOCK:
        batch["status"] = "failed"
        batch["finishedAtUtc"] = now_utc_label()
        batch["runnerError"] = str(error)
        save_state(state, state_path)
    log_status(
        f"Batch {batch_number}/{total_batches} failed: {batch_label(batch)}: {error}",
        state_path=state_path,
    )


def run_batch_group(
    *,
    config: OrchestratorConfig,
    entries: list[tuple[int, dict[str, Any], int]],
    state: dict[str, Any],
    state_path: Path,
    logs_dir: Path,
    total_batches: int,
    max_parallel_batches: int,
) -> None:
    if not entries:
        raise OrchestratorError("Cannot run an empty batch group")
    if max_parallel_batches < 1:
        raise OrchestratorError("max_parallel_batches must be at least 1")

    def run_entry(
        entry: tuple[int, dict[str, Any], int],
    ) -> subprocess.CompletedProcess[str]:
        batch_number, batch, max_workers = entry
        command = prepare_batch_run(
            config=config,
            batch=batch,
            max_workers=max_workers,
            state=state,
            state_path=state_path,
            batch_number=batch_number,
            total_batches=total_batches,
        )
        return run_benchmark_batch(
            command=command,
            batch=batch,
            state=state,
            state_path=state_path,
            logs_dir=logs_dir,
            batch_number=batch_number,
            total_batches=total_batches,
        )

    failures: list[Exception] = []
    executor = concurrent.futures.ThreadPoolExecutor(
        max_workers=min(max_parallel_batches, len(entries))
    )
    futures: dict[
        concurrent.futures.Future[subprocess.CompletedProcess[str]],
        tuple[int, dict[str, Any]],
    ] = {}
    try:
        for entry in entries:
            futures[executor.submit(run_entry, entry)] = (entry[0], entry[1])
        for future in concurrent.futures.as_completed(futures):
            batch_number, batch = futures[future]
            try:
                result = future.result()
                finalize_batch_run(
                    batch=batch,
                    result=result,
                    state=state,
                    state_path=state_path,
                    batch_number=batch_number,
                    total_batches=total_batches,
                )
            except Exception as error:
                failures.append(error)
                if batch.get("status") != "failed":
                    mark_batch_failed(
                        batch=batch,
                        error=error,
                        state=state,
                        state_path=state_path,
                        batch_number=batch_number,
                        total_batches=total_batches,
                    )
                for other_future in futures:
                    if other_future is not future:
                        other_future.cancel()
                stop_active_runner_processes(grace_seconds=5.0)
    except BaseException:
        for future in futures:
            future.cancel()
        stop_active_runner_processes(grace_seconds=5.0)
        raise
    finally:
        executor.shutdown(wait=True, cancel_futures=True)
    if failures:
        raise OrchestratorError(str(failures[0]))


def execute_state(
    config: OrchestratorConfig,
    state: dict[str, Any],
    state_path: Path,
) -> int:
    hydrate_state_runner_runs(state)
    logs_dir = state_path.parent / "logs"
    ssh: SshConnection | None = None
    current_server: RemoteVllmHandle | None = None
    total_batches = len(state["batches"])
    batch_index = 0
    try:
        while batch_index < total_batches:
            batch = state["batches"][batch_index]
            if batch.get("status") == "completed":
                batch_index += 1
                continue
            item = item_for_batch(batch)
            validate_queue_item(config, item)

            if item.provider == "vllm":
                if ssh is None:
                    ssh = resolve_ssh_connection(config.vllm.ssh)
                model = model_by_id(config, item.model_id)
                identity = desired_identity(batch, ssh)
                rendered_vllm_command = render_vllm_command(
                    model,
                    thinking_enabled=identity.thinking_enabled,
                )
                max_workers = derive_max_workers(
                    rendered_vllm_command,
                    model,
                    config.vllm.server,
                )
                if item.max_workers is not None:
                    max_workers = item.max_workers
                if current_server is None or current_server.identity != identity:
                    if current_server is not None:
                        log_status(
                            "Stopping vLLM server before switching server identity: "
                            f"{vllm_identity_label(current_server.identity)}.",
                            state_path=state_path,
                        )
                        stop_remote_vllm_server(
                            current_server,
                            grace_seconds=config.vllm.server.shutdown_grace_seconds,
                        )
                        current_server = None
                    log_status(
                        f"Starting vLLM server: {batch_label(batch)}.",
                        state_path=state_path,
                    )
                    current_server = start_remote_vllm_server(
                        identity=identity,
                        ssh=ssh,
                        rendered_vllm_command=rendered_vllm_command,
                        server=config.vllm.server,
                        log_path=logs_dir / f"{batch['batchId']}.vllm.log",
                    )
                    log_status(
                        f"vLLM startup complete: {batch_label(batch)}.",
                        state_path=state_path,
                    )

                compatibility_key = vllm_batch_compatibility_key(batch)
                entries: list[tuple[int, dict[str, Any], int]] = []
                next_index = batch_index
                while next_index < total_batches:
                    candidate = state["batches"][next_index]
                    if candidate.get("status") == "completed":
                        break
                    if vllm_batch_compatibility_key(candidate) != compatibility_key:
                        break
                    candidate_item = item_for_batch(candidate)
                    validate_queue_item(config, candidate_item)
                    entries.append((next_index + 1, candidate, max_workers))
                    next_index += 1
                if len(entries) > 1:
                    log_status(
                        f"Running {len(entries)} compatible vLLM batches with up to "
                        f"{config.vllm.server.max_concurrent_batches} "
                        "concurrent runners: "
                        f"{batch_label(batch)}.",
                        state_path=state_path,
                    )
                run_batch_group(
                    config=config,
                    entries=entries,
                    state=state,
                    state_path=state_path,
                    logs_dir=logs_dir,
                    total_batches=total_batches,
                    max_parallel_batches=config.vllm.server.max_concurrent_batches,
                )
                batch_index = next_index
                continue
            else:
                if current_server is not None:
                    log_status(
                        "Stopping vLLM server before commercial batch "
                        f"{batch_label(batch)}: "
                        f"{vllm_identity_label(current_server.identity)}.",
                        state_path=state_path,
                    )
                    stop_remote_vllm_server(
                        current_server,
                        grace_seconds=config.vllm.server.shutdown_grace_seconds,
                    )
                    current_server = None
                if item.max_workers is None:
                    raise OrchestratorError(
                        f"Commercial batch {batch_label(batch)} is missing maxWorkers"
                    )
                max_workers = item.max_workers

            run_batch_group(
                config=config,
                entries=[(batch_index + 1, batch, max_workers)],
                state=state,
                state_path=state_path,
                logs_dir=logs_dir,
                total_batches=total_batches,
                max_parallel_batches=1,
            )
            batch_index += 1
        if current_server is not None:
            log_status(
                "Stopping vLLM server after final batch: "
                f"{vllm_identity_label(current_server.identity)}.",
                state_path=state_path,
            )
            stop_remote_vllm_server(
                current_server,
                grace_seconds=config.vllm.server.shutdown_grace_seconds,
            )
            current_server = None
        state["status"] = "completed"
        save_state(state, state_path)
        log_status("All orchestrated batches completed.", state_path=state_path)
        return 0
    except KeyboardInterrupt:
        stop_active_runner_processes(grace_seconds=5.0)
        log_status(
            "Interrupted. Stopping active benchmark and vLLM processes.",
            state_path=state_path,
        )
        state["status"] = "interrupted"
        save_state(state, state_path)
        return 130
    except OrchestratorError as error:
        log_status(f"Orchestration failed: {error}", state_path=state_path)
        state["status"] = "failed"
        save_state(state, state_path)
        raise
    except Exception as error:
        log_status(
            f"Orchestration failed with unexpected error: {error}",
            state_path=state_path,
        )
        state["status"] = "failed"
        save_state(state, state_path)
        raise
    finally:
        stop_active_runner_processes(grace_seconds=5.0)
        if current_server is not None:
            log_status(
                "Stopping vLLM server after interrupted or failed orchestration: "
                f"{vllm_identity_label(current_server.identity)}.",
                state_path=state_path,
            )
            stop_remote_vllm_server(
                current_server,
                grace_seconds=config.vllm.server.shutdown_grace_seconds,
            )


__all__ = [
    "desired_identity",
    "item_for_batch",
    "vllm_batch_compatibility_key",
    "prepare_batch_run",
    "finalize_batch_run",
    "mark_batch_failed",
    "run_batch_group",
    "execute_state",
]
