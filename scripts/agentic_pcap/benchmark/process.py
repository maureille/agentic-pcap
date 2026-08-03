"""OpenCode process lifecycle and session-export helpers."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from ..opencode import (
    event_error_message,
    extract_final_answer_from_events,
    extract_final_answer_from_session_export,
    opencode_subprocess_env,
    redact_command,
    session_export_from_opencode_db,
    session_id_from_events,
)
from .models import BenchmarkInterrupted, CommandRunResult, MatrixConfig

PRINT_LOCK = threading.Lock()
ACTIVE_PROCESS_LOCK = threading.Lock()
ACTIVE_PROCESS_GROUPS: set[int] = set()
SHUTDOWN_REQUESTED = threading.Event()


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
