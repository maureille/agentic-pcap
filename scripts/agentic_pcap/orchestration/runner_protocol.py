"""JSON stdout protocol used by benchmark runner subprocesses."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from ..paths import PROJECT_ROOT
from .interaction import batch_label, format_seconds
from .models import RunnerProgress
from .remote import (
    copy_stream_to_log,
    register_active_runner_process,
    stop_local_process,
    unregister_active_runner_process,
)
from .state import STATE_LOCK, log_status, save_state


class JsonObjectStream:
    """Incrementally parse pretty-printed JSON objects from stdout chunks."""

    def __init__(self) -> None:
        self.decoder = json.JSONDecoder()
        self.buffer = ""

    def feed(self, text: str) -> list[Any]:
        self.buffer += text
        objects: list[Any] = []
        while True:
            stripped = self.buffer.lstrip()
            if stripped != self.buffer:
                self.buffer = stripped
            if not self.buffer:
                break
            if self.buffer[0] not in "[{":
                newline = self.buffer.find("\n")
                if newline == -1:
                    self.buffer = ""
                else:
                    self.buffer = self.buffer[newline + 1 :]
                continue
            try:
                item, index = self.decoder.raw_decode(self.buffer)
            except json.JSONDecodeError:
                break
            objects.append(item)
            self.buffer = self.buffer[index:]
        return objects


def handle_runner_payload(
    payload: Any,
    progress: RunnerProgress,
    batch: dict[str, Any],
    state: dict[str, Any],
    state_path: Path,
    *,
    batch_number: int,
    total_batches: int,
    batch_started_at: float,
) -> None:
    with STATE_LOCK:
        _handle_runner_payload_unlocked(
            payload,
            progress,
            batch,
            state,
            state_path,
            batch_number=batch_number,
            total_batches=total_batches,
            batch_started_at=batch_started_at,
        )


def _handle_runner_payload_unlocked(
    payload: Any,
    progress: RunnerProgress,
    batch: dict[str, Any],
    state: dict[str, Any],
    state_path: Path,
    *,
    batch_number: int,
    total_batches: int,
    batch_started_at: float,
) -> None:
    if not isinstance(payload, dict):
        return
    scheduler_status = payload.get("schedulerStatus")
    if isinstance(scheduler_status, dict):
        active = scheduler_status.get("activeInvestigations")
        max_workers = scheduler_status.get("configuredMaxWorkers")
        pending = scheduler_status.get("pendingTasks")
        blocked = scheduler_status.get("workspaceLockBlockedCount")
        log_status(
            "Scheduler: "
            f"batch {batch_number}/{total_batches} {batch_label(batch)}, "
            f"active {active}/{max_workers}, pending {pending}, "
            f"PCAP locks blocked {blocked}.",
            state_path=state_path,
        )
        return
    if "batchDirectory" in payload and "taskCount" in payload:
        batch_directory = payload.get("batchDirectory")
        if isinstance(batch_directory, str):
            progress.batch_directory = batch_directory
            batch["batchDirectory"] = batch_directory
        timestamp = payload.get("batchTimestamp")
        if isinstance(timestamp, str):
            progress.batch_timestamp = timestamp
            batch["batchTimestamp"] = timestamp
        if isinstance(payload.get("taskCount"), int):
            progress.task_count = payload["taskCount"]
        resume_completed = payload.get("resumeCompletedCount")
        pending_count = payload.get("pendingTaskCount")
        if isinstance(resume_completed, int) and resume_completed > 0:
            progress.completed_count = max(progress.completed_count, resume_completed)
            log_status(
                "Resuming batch: "
                f"batch {batch_number}/{total_batches} {batch_label(batch)}, "
                f"restored {resume_completed}/{progress.task_count or '?'} complete "
                "investigations, pending "
                f"{pending_count if pending_count is not None else '?'}.",
                state_path=state_path,
            )
        save_state(state, state_path)
        return
    if "runId" in payload and "scoreStatus" in payload:
        progress.completed_count += 1
        elapsed = time.time() - batch_started_at
        eta: float | None = None
        if progress.task_count and progress.completed_count:
            eta = (
                elapsed
                / progress.completed_count
                * (progress.task_count - progress.completed_count)
            )
        model_calls = payload.get("modelCallCount")
        tool_calls = payload.get("toolCallCount")
        final_answer = payload.get("finalAnswer")
        final_label = f", final {final_answer}" if isinstance(final_answer, str) else ""
        log_status(
            "Progress: "
            f"batch {batch_number}/{total_batches} {batch_label(batch)}, "
            f"investigations {progress.completed_count}/{progress.task_count or '?'}, "
            f"result {payload.get('scoreStatus')}/{payload.get('conclusionStatus')}, "
            f"model calls {model_calls if model_calls is not None else '?'}, "
            f"tool calls {tool_calls if tool_calls is not None else '?'}"
            f"{final_label}, "
            f"elapsed {format_seconds(elapsed)}, eta {format_seconds(eta)}",
            state_path=state_path,
        )
        save_state(state, state_path)
        return
    metadata = payload.get("batchMetadata")
    if isinstance(metadata, dict):
        progress.batch_metadata = metadata
        batch_directory = metadata.get("batchDirectory")
        if isinstance(batch_directory, str):
            progress.batch_directory = batch_directory
            batch["batchDirectory"] = batch_directory
        timestamp = metadata.get("batchTimestamp")
        if isinstance(timestamp, str):
            progress.batch_timestamp = timestamp
            batch["batchTimestamp"] = timestamp
        task_count = metadata.get("taskCount")
        completed = metadata.get("completedInvestigationCount")
        if isinstance(task_count, int):
            progress.task_count = task_count
        if isinstance(completed, int):
            progress.completed_count = completed
        save_state(state, state_path)


def run_benchmark_batch(
    *,
    command: list[str],
    batch: dict[str, Any],
    state: dict[str, Any],
    state_path: Path,
    logs_dir: Path,
    batch_number: int,
    total_batches: int,
) -> subprocess.CompletedProcess[str]:
    stdout_parser = JsonObjectStream()
    progress = RunnerProgress()
    batch_started_at = time.time()
    stderr_path = logs_dir / f"{batch['batchId']}.runner.stderr.log"
    stderr_path.parent.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(
        command,
        cwd=PROJECT_ROOT,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=1,
        start_new_session=True,
    )
    register_active_runner_process(process)
    if process.stderr is not None:
        threading.Thread(
            target=copy_stream_to_log,
            args=(process.stderr, stderr_path),
            daemon=True,
        ).start()
    try:
        if process.stdout is not None:
            for line in process.stdout:
                for payload in stdout_parser.feed(line):
                    handle_runner_payload(
                        payload,
                        progress,
                        batch,
                        state,
                        state_path,
                        batch_number=batch_number,
                        total_batches=total_batches,
                        batch_started_at=batch_started_at,
                    )
    except BaseException:
        stop_local_process(process, grace_seconds=5.0)
        raise
    finally:
        if process.poll() is None:
            process.wait()
        unregister_active_runner_process(process)
    return subprocess.CompletedProcess(command, process.returncode)


__all__ = [
    "JsonObjectStream",
    "handle_runner_payload",
    "run_benchmark_batch",
]
