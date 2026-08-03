"""Persistent orchestration state and completion checks."""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..paths import PROJECT_ROOT
from .config import load_json, normalize_prompt_variants
from .models import OrchestratorError, QueueItem

RUN_ROOT = PROJECT_ROOT / "runs"
ORCHESTRATOR_ROOT = RUN_ROOT / "_orchestrator"
ACTIVE_STATE_PATH = ORCHESTRATOR_ROOT / "active_state.json"
STATUS_LOG_LOCK = threading.Lock()
STATE_LOCK = threading.RLock()


def state_timestamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def now_utc_label() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def state_path_for(orchestration_id: str, root: Path = ORCHESTRATOR_ROOT) -> Path:
    return root / orchestration_id / "state.json"


def status_log_path(state_path: Path) -> Path:
    return state_path.parent / "orchestrator.log"


def status_line(message: str) -> str:
    return f"[{now_utc_label()}] {message}"


def log_status(message: str, *, state_path: Path) -> str:
    line = status_line(message)
    with STATUS_LOG_LOCK:
        print(line, flush=True)
        log_path = status_log_path(state_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as log_file:
            log_file.write(line + "\n")
    return line


def _write_json_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        with temporary.open("w", encoding="utf-8") as output:
            json.dump(value, output, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save_state(state: dict[str, Any], state_path: Path) -> None:
    with STATE_LOCK:
        state["updatedAtUtc"] = now_utc_label()
        _write_json_atomic(state_path, state)
        _write_json_atomic(
            ACTIVE_STATE_PATH,
            {"statePath": str(state_path), "status": state.get("status")},
        )


def load_state(path: Path) -> dict[str, Any]:
    data = load_json(path)
    if not isinstance(data.get("batches"), list):
        raise OrchestratorError(f"Invalid orchestrator state, missing batches: {path}")
    return data


def command_runs_value(command: Any) -> str | None:
    if not isinstance(command, list):
        return None
    for index, token in enumerate(command):
        if token == "--runs" and index + 1 < len(command):
            value = command[index + 1]
            if isinstance(value, str) and value.strip():
                return value
    return None


def hydrate_state_runner_runs(state: dict[str, Any]) -> None:
    state_runs = state.get("runnerRuns")
    if not isinstance(state_runs, str) or not state_runs.strip():
        for batch in state.get("batches", []):
            if not isinstance(batch, dict):
                continue
            command_runs = command_runs_value(batch.get("benchmarkCommand"))
            if command_runs is not None:
                state["runnerRuns"] = command_runs
                state_runs = command_runs
                break
    if not isinstance(state_runs, str) or not state_runs.strip():
        return
    for batch in state.get("batches", []):
        if isinstance(batch, dict) and not batch.get("runnerRuns"):
            batch["runnerRuns"] = state_runs


def override_state_runner_runs(state: dict[str, Any], runs: str) -> None:
    state["runnerRuns"] = runs
    for batch in state.get("batches", []):
        if isinstance(batch, dict) and batch.get("status") != "completed":
            batch["runnerRuns"] = runs


def load_active_state() -> tuple[dict[str, Any], Path] | None:
    if not ACTIVE_STATE_PATH.exists():
        return None
    pointer = load_json(ACTIVE_STATE_PATH)
    state_path_value = pointer.get("statePath")
    if not isinstance(state_path_value, str) or not state_path_value.strip():
        return None
    state_path = Path(state_path_value)
    if not state_path.exists():
        return None
    state = load_state(state_path)
    hydrate_state_runner_runs(state)
    if state.get("status") == "completed":
        return None
    if all(batch.get("status") == "completed" for batch in state.get("batches", [])):
        return None
    return state, state_path


def create_state(
    queue_items: list[QueueItem],
    *,
    runner_runs: str | None = None,
) -> tuple[dict[str, Any], Path]:
    orchestration_id = state_timestamp()
    expanded_batches: list[dict[str, Any]] = []
    batch_number = 1
    for item in queue_items:
        for repeat_index in range(1, item.batch_count + 1):
            expanded_batches.append(
                {
                    "batchId": f"batch-{batch_number:04d}",
                    "queueItemId": item.item_id,
                    "provider": item.provider,
                    "modelId": item.model_id,
                    "thinkingEnabled": item.thinking_enabled,
                    "opencodeVariant": item.opencode_variant,
                    "maxWorkers": item.max_workers,
                    "maxModelCalls": item.max_model_calls,
                    "runnerRuns": runner_runs,
                    "promptVariants": normalize_prompt_variants(
                        item.prompt_variants,
                    ),
                    "repairMode": item.repair_mode,
                    "repeatIndex": repeat_index,
                    "repeatCount": item.batch_count,
                    "status": "pending",
                    "batchDirectory": None,
                    "batchTimestamp": None,
                    "startedAtUtc": None,
                    "finishedAtUtc": None,
                    "returnCode": None,
                    "orchestrationId": orchestration_id,
                }
            )
            batch_number += 1
    state = {
        "version": 1,
        "orchestrationId": orchestration_id,
        "status": "running",
        "createdAtUtc": now_utc_label(),
        "updatedAtUtc": now_utc_label(),
        "runnerRuns": runner_runs,
        "queue": [
            {
                "itemId": item.item_id,
                "provider": item.provider,
                "modelId": item.model_id,
                "thinkingEnabled": item.thinking_enabled,
                "opencodeVariant": item.opencode_variant,
                "maxWorkers": item.max_workers,
                "maxModelCalls": item.max_model_calls,
                "promptVariants": normalize_prompt_variants(item.prompt_variants),
                "repairMode": item.repair_mode,
                "batchCount": item.batch_count,
            }
            for item in queue_items
        ],
        "batches": expanded_batches,
    }
    return state, state_path_for(orchestration_id)


def path_is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def is_complete_batch_directory(path: Path) -> bool:
    metadata_path = path / "batch_metadata.json"
    if not metadata_path.exists():
        return False
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    task_count = metadata.get("taskCount")
    completed = metadata.get("completedInvestigationCount")
    return (
        isinstance(task_count, int)
        and isinstance(completed, int)
        and task_count > 0
        and completed == task_count
    )


def is_complete_investigation_metadata(metadata: Any) -> bool:
    if not isinstance(metadata, dict):
        return False
    if metadata.get("conclusionStatus") == "ERROR":
        return False
    return (
        metadata.get("scoreStatus") is not None
        and isinstance(metadata.get("durationSeconds"), (int, float))
        and not isinstance(metadata.get("durationSeconds"), bool)
        and isinstance(metadata.get("modelCallCount"), int)
        and not isinstance(metadata.get("modelCallCount"), bool)
    )


def incomplete_batch_progress(path: Path) -> tuple[int, int]:
    complete = 0
    partial_or_error = 0
    investigation_dirs: set[Path] = set()
    for child in path.rglob("*"):
        if child.is_dir() and re.fullmatch(r"run\d+", child.name):
            investigation_dirs.add(child)
    for metadata_path in path.rglob("metadata.json"):
        investigation_dirs.add(metadata_path.parent)

    for investigation_dir in investigation_dirs:
        metadata_path = investigation_dir / "metadata.json"
        if not metadata_path.exists():
            if any(investigation_dir.iterdir()):
                partial_or_error += 1
            continue
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            partial_or_error += 1
            continue
        if is_complete_investigation_metadata(metadata):
            complete += 1
        else:
            partial_or_error += 1
    return complete, partial_or_error


def delete_orchestrator_owned_batch(
    batch: dict[str, Any], *, runs_root: Path = RUN_ROOT
) -> None:
    batch_directory = batch.get("batchDirectory")
    if not isinstance(batch_directory, str) or not batch_directory:
        return
    path = Path(batch_directory).resolve()
    root = runs_root.resolve()
    if not path_is_under(path, root):
        raise OrchestratorError(f"Refusing to delete batch outside runs/: {path}")
    rel_parts = path.relative_to(root).parts
    if len(rel_parts) < 2:
        raise OrchestratorError(f"Refusing to delete non-batch path: {path}")
    if not path.exists():
        return
    shutil.rmtree(path)
    batch["batchDirectory"] = None
    batch["batchTimestamp"] = None


def prepare_state_for_resume(
    state: dict[str, Any],
    *,
    runs_root: Path = RUN_ROOT,
    incomplete_batch_policy: str = "restart",
) -> bool:
    """Validate completed batches and clean every incomplete active batch.

    Returns True when there is still work to do.
    """

    batches = state.get("batches", [])
    has_pending_work = False
    for batch in batches:
        if batch.get("status") == "completed":
            continue
        batch_directory = batch.get("batchDirectory")
        if isinstance(batch_directory, str) and batch_directory:
            path = Path(batch_directory)
            if is_complete_batch_directory(path):
                batch["status"] = "completed"
                batch["finishedAtUtc"] = batch.get("finishedAtUtc") or now_utc_label()
                continue
            policy = incomplete_batch_policy
            if policy == "ask":
                from .interaction import prompt_incomplete_batch_resume_mode

                policy = prompt_incomplete_batch_resume_mode(batch, path)
            if policy == "partial":
                batch["resumeBatchDirectory"] = str(path)
            else:
                delete_orchestrator_owned_batch(batch, runs_root=runs_root)
                batch.pop("resumeBatchDirectory", None)
        else:
            batch.pop("resumeBatchDirectory", None)
        batch["status"] = "pending"
        batch["startedAtUtc"] = None
        batch["finishedAtUtc"] = None
        batch["returnCode"] = None
        batch.pop("runnerError", None)
        has_pending_work = True
    return has_pending_work


__all__ = [
    "ACTIVE_STATE_PATH",
    "ORCHESTRATOR_ROOT",
    "RUN_ROOT",
    "STATE_LOCK",
    "STATUS_LOG_LOCK",
    "command_runs_value",
    "create_state",
    "delete_orchestrator_owned_batch",
    "hydrate_state_runner_runs",
    "incomplete_batch_progress",
    "is_complete_batch_directory",
    "is_complete_investigation_metadata",
    "load_active_state",
    "load_state",
    "log_status",
    "now_utc_label",
    "override_state_runner_runs",
    "path_is_under",
    "prepare_state_for_resume",
    "save_state",
    "state_path_for",
    "state_timestamp",
    "status_line",
    "status_log_path",
]
