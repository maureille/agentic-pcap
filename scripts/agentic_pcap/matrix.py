#!/usr/bin/env python3
"""Run OpenCode benchmark matrices across prompt variants and reasoning modes."""

from __future__ import annotations

import argparse
import concurrent.futures
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, TextIO

from .opencode import (
    OPENCODE_PATH_PREFIX,
    TRUNCATED_EXPORT_BYTE_COUNT,
    DefaultModel,
    ExportResolution,
    event_error_message,
    event_errors,
    extract_final_answer_from_events,
    extract_final_answer_from_session_export,
    extract_json_events,
    opencode_subprocess_env,
    redact_command,
    resolve_session_export,
    run_opencode_export,
    session_export_from_opencode_db,
    session_id_from_events,
)
from .results import (
    INVESTIGATION_PHASE_FIELDS,
    append_variant_summaries,
    model_call_count,
    model_step_seconds,
    numeric_value,
    parse_existing_outputs,
    render_global_dashboard,
    rescore_existing_outputs,
    score_status,
    tool_call_count,
    tool_execution_seconds,
    write_batch_metadata,
)
from .runs import configured_run_ids, expected_answers_by_run, parse_run_selection
from .session_render import render_session_exports
from .workspace import (
    PROJECT_ROOT,
    RunPaths,
    capture_file_for_run,
    clean_pcap_workspace,
    pcap_dir_for,
    render_prompt_for_capture,
    slugify_model_id,
)

VARIANTS = [
    "P0_signature",
    "P1_observables",
    "P2_differential",
    "P3_workflow",
    "P4_evidence_policy",
    "P5_full",
]
REASONING_MODES = ["no_thinking", "thinking"]


def prompt_path_for(
    variant: str,
    reasoning_mode: str,
    root: Path = PROJECT_ROOT,
) -> Path:
    return root / "prompts" / "variants" / variant / f"{reasoning_mode}.md"


PRINT_LOCK = threading.Lock()
ACTIVE_PROCESS_LOCK = threading.Lock()
ACTIVE_PROCESS_GROUPS: set[int] = set()
SHUTDOWN_REQUESTED = threading.Event()
RUN_ROOT = PROJECT_ROOT / "runs"
WORKSPACE_LOCK_ROOT = RUN_ROOT / "_workspace_locks"
SUMMARY_OUTPUT_LOCK_PATH = RUN_ROOT / "_summary_outputs.lock"
EXPECTED_ANSWERS = expected_answers_by_run()
SCHEDULER_POLL_SECONDS = 0.1
SCHEDULER_STATUS_INTERVAL_SECONDS = 30.0


class BenchmarkInterrupted(RuntimeError):
    """Raised when the benchmark is interrupted and active OpenCode runs are stopped."""


@dataclass(frozen=True)
class MatrixConfig:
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
    repair_mode: str | None = None


@dataclass(frozen=True)
class BenchmarkTask:
    run_id: int
    prompt_variant: str
    reasoning_mode: str


@dataclass(frozen=True)
class CommandRunResult:
    process: subprocess.CompletedProcess[str]
    model_call_limit_reached: bool
    observed_model_calls: int
    fatal_error_message: str | None = None


@dataclass(frozen=True)
class RepairPlan:
    run_ids: list[int]
    prompt_variants: list[str]
    reasoning_modes: list[str]
    all_tasks: list[BenchmarkTask]
    resumed_metadatas: list[dict[str, Any]]
    pending_tasks: list[BenchmarkTask]
    pending_old_metadatas: dict[tuple[str, str, int], dict[str, Any]]


@dataclass
class PcapWorkspaceLease:
    run_id: int
    lock_file: TextIO

    def release(self) -> None:
        if self.lock_file.closed:
            return
        try:
            fcntl.flock(self.lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            self.lock_file.close()


@dataclass
class SchedulerMetrics:
    max_workers: int
    distinct_workspace_count: int
    task_count: int
    started_at: float
    last_observed_at: float
    active_count: int = 0
    pending_task_count: int = 0
    lock_blocked_workspace_count: int = 0
    active_investigation_seconds: float = 0.0
    idle_worker_seconds: float = 0.0
    idle_worker_seconds_with_pending_work: float = 0.0
    workspace_lock_blocked_seconds: float = 0.0
    total_workspace_lock_wait_seconds: float = 0.0
    workspace_lock_poll_count: int = 0
    max_active_investigation_count: int = 0
    max_workspace_lock_blocked_count: int = 0

    @classmethod
    def create(
        cls,
        *,
        max_workers: int,
        distinct_workspace_count: int,
        task_count: int,
    ) -> SchedulerMetrics:
        now = time.monotonic()
        return cls(
            max_workers=max_workers,
            distinct_workspace_count=distinct_workspace_count,
            task_count=task_count,
            started_at=now,
            last_observed_at=now,
            pending_task_count=task_count,
        )

    def observe(
        self,
        *,
        active_count: int,
        pending_task_count: int,
        lock_blocked_workspace_count: int,
    ) -> None:
        now = time.monotonic()
        elapsed = max(0.0, now - self.last_observed_at)
        idle_workers = max(0, self.max_workers - self.active_count)
        self.active_investigation_seconds += self.active_count * elapsed
        self.idle_worker_seconds += idle_workers * elapsed
        if self.pending_task_count:
            self.idle_worker_seconds_with_pending_work += idle_workers * elapsed
        self.workspace_lock_blocked_seconds += (
            self.lock_blocked_workspace_count * elapsed
        )
        self.last_observed_at = now
        self.active_count = active_count
        self.pending_task_count = pending_task_count
        self.lock_blocked_workspace_count = lock_blocked_workspace_count
        self.max_active_investigation_count = max(
            self.max_active_investigation_count,
            active_count,
        )
        self.max_workspace_lock_blocked_count = max(
            self.max_workspace_lock_blocked_count,
            lock_blocked_workspace_count,
        )

    def as_dict(self) -> dict[str, Any]:
        self.observe(
            active_count=self.active_count,
            pending_task_count=self.pending_task_count,
            lock_blocked_workspace_count=self.lock_blocked_workspace_count,
        )
        duration = max(0.0, self.last_observed_at - self.started_at)
        worker_capacity_seconds = duration * self.max_workers
        workspace_capacity_seconds = duration * self.distinct_workspace_count
        return {
            "schedulerMode": "pcap-aware",
            "configuredMaxWorkers": self.max_workers,
            "distinctPcapWorkspaceCount": self.distinct_workspace_count,
            "schedulerDurationSeconds": round(duration, 3),
            "maxActiveInvestigationCount": self.max_active_investigation_count,
            "averageActiveInvestigationCount": round(
                self.active_investigation_seconds / duration,
                6,
            )
            if duration
            else 0.0,
            "activeInvestigationSeconds": round(
                self.active_investigation_seconds,
                3,
            ),
            "workerCapacitySeconds": round(worker_capacity_seconds, 3),
            "workerUtilizationPercent": round(
                self.active_investigation_seconds / worker_capacity_seconds * 100,
                6,
            )
            if worker_capacity_seconds
            else 0.0,
            "pcapWorkspaceCapacitySeconds": round(workspace_capacity_seconds, 3),
            "pcapWorkspaceUtilizationPercent": round(
                self.active_investigation_seconds / workspace_capacity_seconds * 100,
                6,
            )
            if workspace_capacity_seconds
            else 0.0,
            "idleWorkerSeconds": round(self.idle_worker_seconds, 3),
            "idleWorkerSecondsWithPendingWork": round(
                self.idle_worker_seconds_with_pending_work,
                3,
            ),
            "workspaceLockBlockedSeconds": round(
                self.workspace_lock_blocked_seconds,
                3,
            ),
            "totalWorkspaceLockWaitSeconds": round(
                self.total_workspace_lock_wait_seconds,
                3,
            ),
            "workspaceLockPollCount": self.workspace_lock_poll_count,
            "maxWorkspaceLockBlockedCount": self.max_workspace_lock_blocked_count,
        }


def emit_json(payload: dict[str, Any] | list[dict[str, Any]]) -> None:
    with PRINT_LOCK:
        print(json.dumps(payload, indent=2), flush=True)


def register_active_process_group(pid: int) -> None:
    with ACTIVE_PROCESS_LOCK:
        ACTIVE_PROCESS_GROUPS.add(pid)


def unregister_active_process_group(pid: int) -> None:
    with ACTIVE_PROCESS_LOCK:
        ACTIVE_PROCESS_GROUPS.discard(pid)


def process_group_exists(pid: int) -> bool:
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return False
    return True


def signal_process_group(pid: int, sig: signal.Signals) -> None:
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        return
    except OSError:
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return
        except OSError:
            return


def stop_process_group(pid: int, *, grace_seconds: float = 2.0) -> None:
    signal_process_group(pid, signal.SIGTERM)
    deadline = time.time() + grace_seconds
    while process_group_exists(pid) and time.time() < deadline:
        time.sleep(0.05)
    if process_group_exists(pid):
        signal_process_group(pid, signal.SIGKILL)


def stop_active_opencode_processes(*, grace_seconds: float = 2.0) -> None:
    with ACTIVE_PROCESS_LOCK:
        pids = sorted(ACTIVE_PROCESS_GROUPS)
    for pid in pids:
        signal_process_group(pid, signal.SIGTERM)
    deadline = time.time() + grace_seconds
    while time.time() < deadline:
        live_pids = [pid for pid in pids if process_group_exists(pid)]
        if not live_pids:
            return
        time.sleep(0.05)
    for pid in pids:
        if process_group_exists(pid):
            signal_process_group(pid, signal.SIGKILL)


def request_shutdown(signum: int | None = None) -> None:
    SHUTDOWN_REQUESTED.set()
    stop_active_opencode_processes(grace_seconds=2.0)


def install_signal_handlers() -> None:
    def handle_signal(signum: int, _frame: Any) -> None:
        request_shutdown(signum)
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)


def model_ref(provider_id: str, model_id: str) -> str:
    if not provider_id.strip():
        raise ValueError("--provider must not be empty")
    if not model_id.strip():
        raise ValueError("--model must not be empty")
    return f"{provider_id.strip()}/{model_id.strip()}"


def slugify_path_part(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-")
    return slug or "unknown"


def model_output_dir_name(provider_id: str, model_id: str) -> str:
    return f"{slugify_path_part(provider_id)}--{slugify_model_id(model_id)}"


def unique_batch_timestamp(now: datetime | None = None) -> str:
    base = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    return base


def unique_batch_dir(model_dir: Path, timestamp: str) -> tuple[str, Path]:
    model_dir.mkdir(parents=True, exist_ok=True)
    candidate = model_dir / timestamp
    try:
        candidate.mkdir()
        return timestamp, candidate
    except FileExistsError:
        pass
    index = 2
    while True:
        suffixed = model_dir / f"{timestamp}-{index}"
        try:
            suffixed.mkdir()
            return f"{timestamp}-{index}", suffixed
        except FileExistsError:
            pass
        index += 1


def resume_batch_dir(model_dir: Path, value: str) -> tuple[str, Path]:
    path = Path(value)
    if not path.is_absolute():
        path = (PROJECT_ROOT / path).resolve()
    else:
        path = path.resolve()
    model_root = model_dir.resolve()
    try:
        relative = path.relative_to(model_root)
    except ValueError as error:
        raise ValueError(
            f"--resume-batch-dir must be inside {model_root}: {path}"
        ) from error
    if len(relative.parts) != 1:
        raise ValueError(
            f"--resume-batch-dir must point to one batch directory: {path}"
        )
    path.mkdir(parents=True, exist_ok=True)
    return path.name, path


def discover_run_ids() -> list[int]:
    return configured_run_ids()


def parse_requested_runs(value: str) -> list[int]:
    if value.strip().lower() == "all":
        return parse_run_selection(value, all_run_ids=discover_run_ids())
    return parse_run_selection(value)


def validate_requested_runs(run_ids: list[int]) -> None:
    missing_expected = [run_id for run_id in run_ids if run_id not in EXPECTED_ANSWERS]
    if missing_expected:
        run_list = ", ".join(f"run{run_id}" for run_id in missing_expected)
        raise ValueError(
            "Missing expected attack mapping for "
            f"{run_list}. Add each run to config/benchmark_runs.csv before benchmarking."
        )

    for run_id in run_ids:
        pcap_dir_for(run_id)


@contextmanager
def exclusive_pcap_workspace(
    run_id: int,
    *,
    lock_root: Path = WORKSPACE_LOCK_ROOT,
) -> Any:
    """Serialize all live investigations that can inspect one PCAP workspace."""
    lease: PcapWorkspaceLease | None = None
    while lease is None:
        if SHUTDOWN_REQUESTED.is_set():
            raise BenchmarkInterrupted(
                "Benchmark shutdown requested while waiting for a PCAP workspace."
            )
        lease = try_acquire_pcap_workspace(run_id, lock_root=lock_root)
        if lease is None:
            time.sleep(SCHEDULER_POLL_SECONDS)
    try:
        yield
    finally:
        lease.release()


def try_acquire_pcap_workspace(
    run_id: int,
    *,
    lock_root: Path = WORKSPACE_LOCK_ROOT,
) -> PcapWorkspaceLease | None:
    """Acquire one PCAP workspace without blocking a matrix worker."""
    lock_root.mkdir(parents=True, exist_ok=True)
    lock_path = lock_root / f"pcap-env-{run_id}.lock"
    lock_file = lock_path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return None
    except Exception:
        lock_file.close()
        raise
    return PcapWorkspaceLease(run_id=run_id, lock_file=lock_file)


@contextmanager
def exclusive_summary_outputs(
    lock_path: Path = SUMMARY_OUTPUT_LOCK_PATH,
) -> Any:
    """Serialize shared summary CSV and dashboard writes across matrix runners."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def parse_choice_list(
    value: str, *, all_values: list[str], option_name: str
) -> list[str]:
    if value == "all":
        return list(all_values)
    requested: list[str] = []
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        if item not in all_values:
            choices = ", ".join(all_values + ["all"])
            raise ValueError(
                f"Unknown {option_name} value {item!r}. Valid values: {choices}"
            )
        requested.append(item)
    if not requested:
        raise ValueError(f"--{option_name} must not be empty")
    return requested


def session_id_from_export_json(export_json: str | None) -> str | None:
    if not export_json:
        return None
    try:
        data = json.loads(export_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    info = data.get("info")
    if isinstance(info, dict):
        value = info.get("id")
        if isinstance(value, str) and value.startswith("ses_"):
            return value
    for key in ("id", "sessionID", "sessionId", "session_id"):
        value = data.get(key)
        if isinstance(value, str) and value.startswith("ses_"):
            return value
    messages = data.get("messages")
    if isinstance(messages, list):
        for message in messages:
            if not isinstance(message, dict):
                continue
            message_info = message.get("info")
            if isinstance(message_info, dict):
                value = message_info.get("sessionID")
                if isinstance(value, str) and value.startswith("ses_"):
                    return value
    return None


def valid_export_file(path: Path) -> bool:
    try:
        json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (FileNotFoundError, json.JSONDecodeError):
        return False
    return True


def repair_export_file(output_dir: Path) -> Path | None:
    for filename in ("session_export.sqlite.json", "session_export.json"):
        path = output_dir / filename
        if valid_export_file(path):
            return path
    return None


def ensure_repair_session_id(
    *,
    output_dir: Path,
    old_metadata: dict[str, Any],
    events: list[dict[str, Any]],
    opencode_binary: str,
    cwd: Path,
) -> tuple[str | None, dict[str, Any]]:
    audit: dict[str, Any] = {"opencodeImportUsed": False}
    session_id = old_metadata.get("sessionId")
    if not isinstance(session_id, str):
        session_id = session_id_from_events(events)

    if session_id and session_export_from_opencode_db(session_id):
        return session_id, audit

    export_path = repair_export_file(output_dir)
    if export_path is None:
        audit["opencodeImportError"] = "No valid saved session export found."
        return None, audit

    export_text = export_path.read_text(encoding="utf-8", errors="replace")
    export_session_id = session_id_from_export_json(export_text)
    if export_session_id:
        session_id = export_session_id

    result = subprocess.run(
        [opencode_binary, "import", str(export_path)],
        cwd=cwd,
        env=opencode_subprocess_env(),
        text=True,
        capture_output=True,
        check=False,
    )
    audit.update(
        {
            "opencodeImportUsed": True,
            "opencodeImportCommand": redact_command(
                [opencode_binary, "import", str(export_path)]
            ),
            "opencodeImportPath": str(export_path),
            "opencodeImportReturnCode": result.returncode,
        }
    )
    imported_session_ids = re.findall(
        r"ses_[A-Za-z0-9_-]+",
        "\n".join([result.stdout or "", result.stderr or ""]),
    )
    if imported_session_ids:
        session_id = imported_session_ids[-1]
    if session_id and session_export_from_opencode_db(session_id):
        return session_id, audit

    audit["opencodeImportError"] = (
        "Imported export but could not locate a restored OpenCode session."
    )
    return None, audit


def final_answer_from_live_sources(
    events: list[dict[str, Any]], session_id: str | None
) -> tuple[str | None, str | None]:
    """Prefer OpenCode SQLite state, then fall back to streamed JSONL events."""
    if session_id:
        db_export = session_export_from_opencode_db(session_id)
        if db_export:
            try:
                final_answer = extract_final_answer_from_session_export(db_export)
            except (json.JSONDecodeError, TypeError, ValueError):
                final_answer = None
            if final_answer:
                return final_answer, "opencode_sqlite:assistant_tail"

    final_answer = extract_final_answer_from_events(events)
    if final_answer:
        return final_answer, "opencode_stdout_jsonl:assistant_tail"
    return None, None


def continuation_prompt(reasoning_mode: str) -> str:
    allowed_answers = "\n".join(
        [f"Attack {attack_id} detected" for attack_id in range(1, 12)]
        + ["No attack detected"]
    )
    return (
        "Continue the investigation only if another command is still necessary. "
        "If the investigation is already complete, do not run another command; "
        "finalize immediately with exactly one line and no other text.\n\n"
        "Allowed final answer lines:\n"
        f"{allowed_answers}\n\n"
        "If more evidence is still required, execute the next necessary command "
        "with the available tools. Do not ask for input."
    )


def add_opencode_model_options(command: list[str], config: MatrixConfig) -> None:
    if config.opencode_variant:
        command.extend(["--variant", config.opencode_variant])
    if config.opencode_thinking:
        command.append("--thinking")


def is_fatal_opencode_error(message: str) -> bool:
    normalized = message.lower()
    fatal_fragments = (
        "model not found",
        "provider not found",
        "unknown provider",
        "missing api key",
        "invalid api key",
        "unauthorized",
        "authentication",
        "not configured",
    )
    return any(fragment in normalized for fragment in fatal_fragments)


def run_command_to_logs(
    *,
    command: list[str],
    cwd: Path,
    stdout_path: Path,
    stderr_path: Path,
    timeout_seconds: int | None,
    max_model_calls: int | None,
    initial_model_calls: int,
    append: bool,
) -> CommandRunResult:
    if SHUTDOWN_REQUESTED.is_set():
        raise BenchmarkInterrupted(
            "Benchmark shutdown requested before launching OpenCode."
        )
    mode = "a" if append else "w"
    with (
        stdout_path.open(mode, encoding="utf-8") as stdout_file,
        stderr_path.open(mode, encoding="utf-8") as stderr_file,
    ):
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=opencode_subprocess_env(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=1,
            start_new_session=True,
        )
        register_active_process_group(process.pid)
        observed_model_calls = initial_model_calls
        model_call_limit_reached = False
        fatal_error_message: str | None = None
        state_lock = threading.Lock()

        def request_stop_for_model_limit() -> None:
            with state_lock:
                if process.poll() is not None:
                    return
                signal_process_group(process.pid, signal.SIGKILL)

        def request_stop_for_fatal_error(message: str) -> None:
            nonlocal fatal_error_message
            with state_lock:
                if fatal_error_message is None:
                    fatal_error_message = message
                if process.poll() is not None:
                    return
                signal_process_group(process.pid, signal.SIGTERM)

        def read_stdout() -> None:
            nonlocal observed_model_calls, model_call_limit_reached
            assert process.stdout is not None
            for line in process.stdout:
                stdout_file.write(line)
                stdout_file.flush()
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                message = event_error_message(event)
                if message and is_fatal_opencode_error(message):
                    request_stop_for_fatal_error(message)
                    continue
                if event.get("type") != "step_start":
                    continue
                with state_lock:
                    observed_model_calls += 1
                    if (
                        max_model_calls is not None
                        and observed_model_calls > max_model_calls
                        and not model_call_limit_reached
                    ):
                        model_call_limit_reached = True
                if model_call_limit_reached:
                    request_stop_for_model_limit()

        def read_stderr() -> None:
            assert process.stderr is not None
            for line in process.stderr:
                stderr_file.write(line)
                stderr_file.flush()

        stdout_thread = threading.Thread(target=read_stdout, daemon=True)
        stderr_thread = threading.Thread(target=read_stderr, daemon=True)
        stdout_thread.start()
        stderr_thread.start()
        try:
            try:
                return_code = process.wait(timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                stop_process_group(process.pid, grace_seconds=2.0)
                process.wait()
                raise
            if SHUTDOWN_REQUESTED.is_set():
                raise BenchmarkInterrupted(
                    "Benchmark shutdown requested while OpenCode was running."
                )
        finally:
            if process.poll() is None:
                stop_process_group(process.pid, grace_seconds=2.0)
                process.wait()
            unregister_active_process_group(process.pid)
            stdout_thread.join(timeout=5)
            stderr_thread.join(timeout=5)
            if process.stdout is not None and not process.stdout.closed:
                process.stdout.close()
            if process.stderr is not None and not process.stderr.closed:
                process.stderr.close()
        if model_call_limit_reached and return_code == 0:
            return_code = -10
        if fatal_error_message and return_code == 0:
            return_code = -11
        return CommandRunResult(
            process=subprocess.CompletedProcess(command, returncode=return_code),
            model_call_limit_reached=model_call_limit_reached,
            observed_model_calls=observed_model_calls,
            fatal_error_message=fatal_error_message,
        )


def task_output_dir(task: BenchmarkTask, config: MatrixConfig) -> Path:
    return (
        config.batch_dir
        / task.prompt_variant
        / task.reasoning_mode
        / f"run{task.run_id}"
    )


def task_key(task: BenchmarkTask) -> tuple[str, str, int]:
    return task.prompt_variant, task.reasoning_mode, task.run_id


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
                "Benchmark shutdown requested before starting an acquired PCAP workspace."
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


def scheduler_status_payload(
    metrics: SchedulerMetrics,
    *,
    active_count: int,
    pending_task_count: int,
    lock_blocked_workspace_count: int,
) -> dict[str, Any]:
    metrics.observe(
        active_count=active_count,
        pending_task_count=pending_task_count,
        lock_blocked_workspace_count=lock_blocked_workspace_count,
    )
    return {
        **metrics.as_dict(),
        "activeInvestigations": active_count,
        "pendingTasks": pending_task_count,
        "idleWorkers": max(0, metrics.max_workers - active_count),
        "workspaceLockBlockedCount": lock_blocked_workspace_count,
    }


def run_tasks_pcap_aware(
    *,
    tasks: list[BenchmarkTask],
    config: MatrixConfig,
    max_continuations: int,
    max_workers: int,
    lock_root: Path = WORKSPACE_LOCK_ROOT,
    task_runner: Callable[[BenchmarkTask, float], dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], bool, dict[str, Any]]:
    """Run tasks without occupying worker threads while PCAP locks are unavailable."""
    if max_workers < 1:
        raise ValueError("--max-workers must be at least 1")

    tasks_by_run: dict[int, deque[BenchmarkTask]] = {}
    run_order: list[int] = []
    for task in tasks:
        if task.run_id not in tasks_by_run:
            tasks_by_run[task.run_id] = deque()
            run_order.append(task.run_id)
        tasks_by_run[task.run_id].append(task)

    metrics = SchedulerMetrics.create(
        max_workers=max_workers,
        distinct_workspace_count=len(tasks_by_run),
        task_count=len(tasks),
    )
    metadatas: list[dict[str, Any]] = []
    failed = False
    active_runs: set[int] = set()
    lock_wait_started: dict[int, float] = {}
    cursor = 0
    next_status_at = time.monotonic()

    def pending_count() -> int:
        return sum(len(queue) for queue in tasks_by_run.values())

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures: dict[
            concurrent.futures.Future[dict[str, Any]],
            tuple[BenchmarkTask, float],
        ] = {}
        while pending_count() or futures:
            if SHUTDOWN_REQUESTED.is_set():
                raise BenchmarkInterrupted("Benchmark shutdown requested by scheduler.")

            while pending_count() and len(futures) < max_workers:
                scheduled = False
                for offset in range(len(run_order)):
                    run_index = (cursor + offset) % len(run_order)
                    run_id = run_order[run_index]
                    queue_for_run = tasks_by_run[run_id]
                    if not queue_for_run or run_id in active_runs:
                        continue

                    lease: PcapWorkspaceLease | None = None
                    lock_wait_seconds = 0.0
                    if not config.dry_run:
                        metrics.workspace_lock_poll_count += 1
                        lease = try_acquire_pcap_workspace(run_id, lock_root=lock_root)
                        if lease is None:
                            lock_wait_started.setdefault(run_id, time.monotonic())
                            continue
                        lock_wait_seconds = time.monotonic() - lock_wait_started.pop(
                            run_id,
                            time.monotonic(),
                        )
                        metrics.total_workspace_lock_wait_seconds += lock_wait_seconds

                    task = queue_for_run.popleft()
                    active_runs.add(run_id)
                    cursor = (run_index + 1) % len(run_order)
                    try:
                        if lease is None:
                            if task_runner is None:
                                future = executor.submit(
                                    _run_one_in_exclusive_workspace,
                                    task,
                                    config,
                                    max_continuations,
                                    workspace_lock_wait_seconds=lock_wait_seconds,
                                )
                            else:
                                future = executor.submit(
                                    task_runner,
                                    task,
                                    lock_wait_seconds,
                                )
                        else:
                            if task_runner is None:
                                future = executor.submit(
                                    run_one_with_workspace_lease,
                                    task,
                                    config,
                                    max_continuations,
                                    lease,
                                    lock_wait_seconds,
                                )
                            else:

                                def run_with_lease(
                                    scheduled_task: BenchmarkTask = task,
                                    scheduled_lease: PcapWorkspaceLease = lease,
                                    scheduled_wait: float = lock_wait_seconds,
                                ) -> dict[str, Any]:
                                    try:
                                        return task_runner(
                                            scheduled_task,
                                            scheduled_wait,
                                        )
                                    finally:
                                        scheduled_lease.release()

                                future = executor.submit(run_with_lease)
                    except Exception:
                        active_runs.discard(run_id)
                        queue_for_run.appendleft(task)
                        if lease is not None:
                            lease.release()
                        raise
                    futures[future] = (task, lock_wait_seconds)
                    scheduled = True
                    break
                if not scheduled:
                    break

            current_pending_count = pending_count()
            blocked_runs = {
                run_id
                for run_id in lock_wait_started
                if tasks_by_run[run_id] and run_id not in active_runs
            }
            metrics.observe(
                active_count=len(futures),
                pending_task_count=current_pending_count,
                lock_blocked_workspace_count=len(blocked_runs),
            )
            now = time.monotonic()
            if now >= next_status_at:
                emit_json(
                    {
                        "schedulerStatus": scheduler_status_payload(
                            metrics,
                            active_count=len(futures),
                            pending_task_count=current_pending_count,
                            lock_blocked_workspace_count=len(blocked_runs),
                        )
                    }
                )
                next_status_at = now + SCHEDULER_STATUS_INTERVAL_SECONDS

            if not futures:
                time.sleep(SCHEDULER_POLL_SECONDS)
                continue

            done, _ = concurrent.futures.wait(
                futures,
                timeout=SCHEDULER_POLL_SECONDS,
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            for future in done:
                task, lock_wait_seconds = futures.pop(future)
                active_runs.discard(task.run_id)
                try:
                    metadata = future.result()
                except BenchmarkInterrupted:
                    request_shutdown()
                    raise
                except Exception as error:
                    failed = True
                    metadata = error_metadata_for_task(
                        task,
                        config,
                        error,
                        workspace_lock_wait_seconds=lock_wait_seconds,
                    )
                metadatas.append(metadata)
                failed = failed or (
                    not config.dry_run and metadata["scoreStatus"] == "NO CONCLUSION"
                )

    final_status = scheduler_status_payload(
        metrics,
        active_count=0,
        pending_task_count=0,
        lock_blocked_workspace_count=0,
    )
    emit_json({"schedulerStatus": final_status})
    return metadatas, failed, final_status


def sequential_scheduler_metrics(
    *,
    tasks: list[BenchmarkTask],
    metadatas: list[dict[str, Any]],
    batch_duration_seconds: float,
) -> dict[str, Any]:
    active_seconds = sum(
        sum(
            numeric_value(metadata.get(field)) or 0
            for field in INVESTIGATION_PHASE_FIELDS[1:4]
        )
        for metadata in metadatas
    )
    distinct_workspace_count = len({task.run_id for task in tasks})
    worker_capacity_seconds = max(0.0, batch_duration_seconds)
    workspace_capacity_seconds = worker_capacity_seconds * distinct_workspace_count
    return {
        "schedulerMode": "sequential",
        "configuredMaxWorkers": 1,
        "distinctPcapWorkspaceCount": distinct_workspace_count,
        "schedulerDurationSeconds": round(batch_duration_seconds, 3),
        "maxActiveInvestigationCount": 1 if metadatas else 0,
        "averageActiveInvestigationCount": round(
            active_seconds / batch_duration_seconds,
            6,
        )
        if batch_duration_seconds
        else 0.0,
        "activeInvestigationSeconds": round(active_seconds, 3),
        "workerCapacitySeconds": round(worker_capacity_seconds, 3),
        "workerUtilizationPercent": round(
            active_seconds / worker_capacity_seconds * 100,
            6,
        )
        if worker_capacity_seconds
        else 0.0,
        "pcapWorkspaceCapacitySeconds": round(workspace_capacity_seconds, 3),
        "pcapWorkspaceUtilizationPercent": round(
            active_seconds / workspace_capacity_seconds * 100,
            6,
        )
        if workspace_capacity_seconds
        else 0.0,
        "idleWorkerSeconds": round(
            max(0.0, worker_capacity_seconds - active_seconds), 3
        ),
        "idleWorkerSecondsWithPendingWork": 0.0,
        "workspaceLockBlockedSeconds": 0.0,
        "workspaceLockPollCount": 0,
        "maxWorkspaceLockBlockedCount": 0,
    }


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


def clear_runs_directory() -> None:
    if RUN_ROOT.is_symlink():
        raise ValueError(f"Refusing to clear a symlinked runs directory: {RUN_ROOT}")
    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    if RUN_ROOT.resolve() != (PROJECT_ROOT / "runs").resolve():
        raise ValueError(f"Unexpected runs directory: {RUN_ROOT}")
    for child in RUN_ROOT.iterdir():
        if child.name == ".gitkeep":
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def main() -> int:
    install_signal_handlers()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runs",
        required=True,
        help=(
            'Run ids to evaluate: "all", "1234", "run1234", "1234,1235", '
            'or ranges like "1235,1250-1253,1255-1257". '
            '"all" means every run configured in config/benchmark_runs.csv.'
        ),
    )
    parser.add_argument(
        "--provider",
        required=True,
        help="OpenCode provider id passed through --model.",
    )
    parser.add_argument(
        "--model",
        required=True,
        help="OpenCode model id passed through --model.",
    )
    parser.add_argument(
        "--prompt-variants",
        default="P0_signature",
        help=(
            "Comma-separated prompt variants or 'all'. Valid values: "
            + ", ".join(VARIANTS)
        ),
    )
    parser.add_argument(
        "--thinking-mode",
        choices=REASONING_MODES,
        default="no_thinking",
        help=(
            "External vLLM thinking mode label for this benchmark batch. "
            "Restart vLLM yourself with the matching native setting before running. "
            "Default: no_thinking."
        ),
    )
    parser.add_argument(
        "--opencode-binary",
        default="opencode",
        help="OpenCode binary to execute.",
    )
    parser.add_argument(
        "--opencode-variant",
        default=None,
        help=(
            "Optional value passed to 'opencode run --variant'. This is "
            "provider-specific, for example an OpenAI reasoning effort such as "
            "medium. Not supported with provider vLLM."
        ),
    )
    parser.add_argument(
        "--opencode-thinking",
        action="store_true",
        help=(
            "Pass 'opencode run --thinking' so OpenCode requests and exports "
            "native thinking blocks when the selected provider/model supports it. "
            "Not supported with provider vLLM."
        ),
    )
    parser.add_argument(
        "--max-runtime-seconds",
        type=int,
        default=None,
        help=(
            "Optional maximum runtime per OpenCode session. "
            "Default: no timeout; the runner waits until OpenCode exits."
        ),
    )
    parser.add_argument(
        "--max-model-calls",
        type=int,
        default=0,
        help=(
            "Optional maximum OpenCode model calls allowed per investigation "
            "before the runner stops the process and marks the task as "
            "NO CONCLUSION. Default: unlimited. Use a positive integer such "
            "as 30 to enable this limit."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Create output directories and metadata without launching OpenCode.",
    )
    parser.add_argument(
        "--resume-batch-dir",
        default=None,
        help=(
            "Reuse an existing batch directory and skip investigations that already "
            "have complete metadata. Incomplete investigations are rerun."
        ),
    )
    parser.add_argument(
        "--repair-no-conclusion",
        choices=("scratch", "continue"),
        default=None,
        help=(
            "With --resume-batch-dir, repair only completed investigations whose "
            "scoreStatus is NO CONCLUSION. 'scratch' reruns them from a clean "
            "workspace; 'continue' restores/continues their OpenCode sessions."
        ),
    )
    parser.add_argument(
        "--max-continuations",
        type=int,
        default=5,
        help="Maximum number of continuation prompts when no final conclusion is found.",
    )
    parser.add_argument(
        "--max-workers",
        type=int,
        default=None,
        help=(
            "Maximum number of matrix tasks to execute in parallel. Defaults to one "
            "worker per requested matrix task."
        ),
    )
    parser.add_argument(
        "--sequential",
        action="store_true",
        help="Run matrix tasks one after another instead of in parallel.",
    )
    parser.add_argument(
        "--parse-existing",
        action="store_true",
        help="Parse existing output folders for the selected model and matrix filters.",
    )
    parser.add_argument(
        "--rescore-existing",
        action="store_true",
        help=(
            "Rebuild canonical exports and rescore existing output folders for the "
            "selected model and matrix filters without launching OpenCode."
        ),
    )
    parser.add_argument(
        "--no-summary",
        action="store_true",
        help="Do not append per-prompt-variant CSV summaries.",
    )
    parser.add_argument(
        "--clear-runs",
        action="store_true",
        help="Delete all existing files and directories under runs/ before starting.",
    )
    args = parser.parse_args()

    try:
        run_ids = parse_requested_runs(args.runs)
        prompt_variants = parse_choice_list(
            args.prompt_variants,
            all_values=VARIANTS,
            option_name="prompt-variants",
        )
        model_ref_value = model_ref(args.provider, args.model)
    except (FileNotFoundError, ValueError) as error:
        parser.error(str(error))
    reasoning_modes = [args.thinking_mode]

    selected_model = DefaultModel(
        provider_id=args.provider.strip(),
        model_id=args.model.strip(),
        model_slug=slugify_model_id(args.model),
    )
    opencode_variant = args.opencode_variant.strip() if args.opencode_variant else None
    opencode_thinking = bool(args.opencode_thinking)
    if selected_model.provider_id.lower() == "vllm" and (
        opencode_variant or opencode_thinking
    ):
        parser.error(
            "--opencode-variant and --opencode-thinking are OpenCode provider-native "
            "options and are not supported with --provider vllm. For vLLM, restart "
            "the server with the desired native thinking setting and record the "
            "condition with --thinking-mode only."
        )
    if args.repair_no_conclusion and not args.resume_batch_dir:
        parser.error("--repair-no-conclusion requires --resume-batch-dir")
    if args.repair_no_conclusion and args.dry_run:
        parser.error("--repair-no-conclusion does not support --dry-run")
    if args.clear_runs and args.resume_batch_dir:
        parser.error("--clear-runs cannot be combined with --resume-batch-dir")
    if args.clear_runs and args.repair_no_conclusion:
        parser.error("--clear-runs cannot be combined with --repair-no-conclusion")
    if args.max_workers is not None and args.max_workers < 1:
        parser.error("--max-workers must be at least 1")
    if args.max_continuations < 0:
        parser.error("--max-continuations must be at least 0")
    if args.max_runtime_seconds is not None and args.max_runtime_seconds <= 0:
        parser.error("--max-runtime-seconds must be greater than 0")
    try:
        validate_requested_runs(run_ids)
    except (FileNotFoundError, ValueError) as error:
        parser.error(str(error))
    model_dir_name = model_output_dir_name(
        selected_model.provider_id or "", selected_model.model_id
    )

    if args.parse_existing:
        parsed = parse_existing_outputs(
            run_ids=run_ids,
            model_output_dir=model_dir_name,
            prompt_variants=prompt_variants,
            reasoning_modes=reasoning_modes,
        )
        emit_json(parsed)
        return 0

    if args.rescore_existing:
        fallback_config = MatrixConfig(
            opencode_binary=args.opencode_binary,
            opencode_variant=opencode_variant,
            opencode_thinking=opencode_thinking,
            max_runtime_seconds=args.max_runtime_seconds,
            max_model_calls=None if args.max_model_calls <= 0 else args.max_model_calls,
            dry_run=False,
            provider_id=selected_model.provider_id or "",
            model_id=selected_model.model_id,
            model_slug=selected_model.model_slug,
            model_ref=model_ref_value,
            model_output_dir=model_dir_name,
            batch_timestamp="rescore",
            batch_dir=RUN_ROOT / model_dir_name,
            repair_mode=None,
        )
        rescored = rescore_existing_outputs(
            run_ids=run_ids,
            model_output_dir=model_dir_name,
            prompt_variants=prompt_variants,
            reasoning_modes=reasoning_modes,
            opencode_binary=args.opencode_binary,
        )
        rescored.sort(
            key=lambda metadata: (
                str(metadata.get("batchTimestamp", "")),
                str(metadata.get("promptVariant", "")),
                str(metadata.get("reasoningMode", "")),
                int(metadata.get("runId", 0)),
            )
        )
        emit_json({"rescoredCount": len(rescored), "rescored": rescored})
        refresh_summaries_for_rescored(
            metadatas=rescored,
            fallback_config=fallback_config,
            no_summary=args.no_summary,
        )
        return 0

    if args.clear_runs:
        try:
            clear_runs_directory()
        except ValueError as error:
            parser.error(str(error))

    model_dir = RUN_ROOT / model_dir_name
    if args.resume_batch_dir:
        timestamp, batch_dir = resume_batch_dir(model_dir, args.resume_batch_dir)
    else:
        timestamp, batch_dir = unique_batch_dir(model_dir, unique_batch_timestamp())
    config = MatrixConfig(
        opencode_binary=args.opencode_binary,
        opencode_variant=opencode_variant,
        opencode_thinking=opencode_thinking,
        max_runtime_seconds=args.max_runtime_seconds,
        max_model_calls=None if args.max_model_calls <= 0 else args.max_model_calls,
        dry_run=args.dry_run,
        provider_id=selected_model.provider_id or "",
        model_id=selected_model.model_id,
        model_slug=selected_model.model_slug,
        model_ref=model_ref_value,
        model_output_dir=model_dir_name,
        batch_timestamp=timestamp,
        batch_dir=batch_dir,
        repair_mode=args.repair_no_conclusion,
    )

    all_tasks = [
        BenchmarkTask(
            run_id=run_id,
            prompt_variant=prompt_variant,
            reasoning_mode=reasoning_mode,
        )
        for prompt_variant in prompt_variants
        for reasoning_mode in reasoning_modes
        for run_id in run_ids
    ]
    resumed_metadatas: list[dict[str, Any]] = []
    repair_old_metadatas: dict[tuple[str, str, int], dict[str, Any]] = {}
    tasks = all_tasks
    if args.repair_no_conclusion:
        repair_plan = repair_no_conclusion_plan(config)
        run_ids = repair_plan.run_ids
        prompt_variants = repair_plan.prompt_variants
        reasoning_modes = repair_plan.reasoning_modes
        all_tasks = repair_plan.all_tasks
        tasks = repair_plan.pending_tasks
        resumed_metadatas = repair_plan.resumed_metadatas
        repair_old_metadatas = repair_plan.pending_old_metadatas
        validate_requested_runs(run_ids)
    elif args.resume_batch_dir and not args.dry_run:
        resumed_metadatas, tasks = split_resume_tasks(all_tasks, config)
    sequential_mode = args.sequential or len(tasks) <= 1
    max_workers = (
        1
        if sequential_mode
        else args.max_workers
        if args.max_workers is not None
        else len(tasks)
    )
    distinct_workspace_count = len({task.run_id for task in tasks})

    emit_json(
        {
            "providerId": config.provider_id,
            "modelId": config.model_id,
            "modelSlug": config.model_slug,
            "modelRef": config.model_ref,
            "modelOutputDirectory": str(RUN_ROOT / config.model_output_dir),
            "batchTimestamp": config.batch_timestamp,
            "batchDirectory": str(config.batch_dir),
            "promptVariants": prompt_variants,
            "reasoningModes": reasoning_modes,
            "runIds": run_ids,
            "taskCount": len(all_tasks),
            "resumeCompletedCount": len(resumed_metadatas),
            "pendingTaskCount": len(tasks),
            "resumeBatchDirectory": str(config.batch_dir)
            if args.resume_batch_dir
            else None,
            "repairMode": args.repair_no_conclusion,
            "schedulerMode": "sequential" if sequential_mode else "pcap-aware",
            "maxWorkers": max_workers,
            "distinctPcapWorkspaceCount": distinct_workspace_count,
        }
    )

    batch_started_at = time.time()
    failed = any(
        not args.dry_run and metadata.get("scoreStatus") == "NO CONCLUSION"
        for metadata in resumed_metadatas
    )
    metadatas: list[dict[str, Any]] = list(resumed_metadatas)
    scheduler_metrics: dict[str, Any] | None = None
    try:
        if not tasks:
            emit_json(
                {
                    "resumeComplete": True,
                    "message": "All requested investigations already have complete metadata.",
                }
            )
        elif sequential_mode:
            for task in tasks:
                if args.repair_no_conclusion == "continue":
                    metadata = run_one_repair_continue(
                        task,
                        config,
                        args.max_continuations,
                        repair_old_metadatas[task_key(task)],
                    )
                else:
                    metadata = run_one(task, config, args.max_continuations)
                    if args.repair_no_conclusion == "scratch":
                        metadata = write_accumulated_repair_metadata(
                            metadata,
                            repair_old_metadatas[task_key(task)],
                            repair_mode="scratch",
                        )
                metadatas.append(metadata)
                failed = failed or (
                    not args.dry_run and metadata["scoreStatus"] == "NO CONCLUSION"
                )
        else:
            emit_json({"parallelTaskCount": len(tasks), "maxWorkers": max_workers})
            task_runner = None
            if args.repair_no_conclusion == "continue":

                def task_runner(
                    task: BenchmarkTask,
                    workspace_lock_wait_seconds: float,
                ) -> dict[str, Any]:
                    return run_one_repair_continue(
                        task,
                        config,
                        args.max_continuations,
                        repair_old_metadatas[task_key(task)],
                        workspace_lock_wait_seconds=workspace_lock_wait_seconds,
                    )

            new_metadatas, new_failed, scheduler_metrics = run_tasks_pcap_aware(
                tasks=tasks,
                config=config,
                max_continuations=args.max_continuations,
                max_workers=max_workers,
                task_runner=task_runner,
            )
            if args.repair_no_conclusion == "scratch":
                new_metadatas = [
                    write_accumulated_repair_metadata(
                        metadata,
                        repair_old_metadatas[key],
                        repair_mode="scratch",
                    )
                    if (key := task_key_from_metadata(metadata)) in repair_old_metadatas
                    else metadata
                    for metadata in new_metadatas
                ]
            metadatas.extend(new_metadatas)
            failed = failed or new_failed
    except (KeyboardInterrupt, BenchmarkInterrupted):
        request_shutdown()
        emit_json(
            {
                "interrupted": True,
                "message": "Benchmark interrupted; active OpenCode process groups were stopped.",
            }
        )
        return 130

    batch_finished_at = time.time()
    if scheduler_metrics is None:
        scheduler_metrics = sequential_scheduler_metrics(
            tasks=all_tasks,
            metadatas=metadatas,
            batch_duration_seconds=batch_finished_at - batch_started_at,
        )
    metadatas.sort(
        key=lambda metadata: (
            str(metadata.get("promptVariant", "")),
            str(metadata.get("reasoningMode", "")),
            int(metadata.get("runId", 0)),
        )
    )

    batch_metadata = None
    if not args.dry_run:
        batch_metadata = write_batch_metadata(
            config=config,
            run_ids=run_ids,
            prompt_variants=prompt_variants,
            reasoning_modes=reasoning_modes,
            metadatas=metadatas,
            batch_started_at=batch_started_at,
            batch_finished_at=batch_finished_at,
            scheduler_metrics=scheduler_metrics,
        )
        emit_json({"batchMetadata": batch_metadata})

    if not args.dry_run and not args.no_summary:
        with exclusive_summary_outputs():
            summaries = append_variant_summaries(
                timestamp=config.batch_timestamp,
                config=config,
                run_ids=run_ids,
                prompt_variants=prompt_variants,
                reasoning_modes=reasoning_modes,
                metadatas=metadatas,
            )
            global_dashboard = render_global_dashboard()
        emit_json({"summaries": summaries, "globalDashboard": global_dashboard})

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
