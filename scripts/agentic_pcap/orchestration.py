#!/usr/bin/env python3
"""Interactively orchestrate benchmark batches across configured providers.

The orchestrator starts and stops vLLM servers when needed, then delegates
benchmark execution to the matrix runner so scoring, exports, PCAP cleanup, and
dashboard generation remain centralized in the runner.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .orchestration_config import (
    DEFAULT_CONFIG_PATH,
    VARIANTS,
    CommercialModelConfig,
    CommercialProviderConfig,
    OrchestratorConfig,
    OrchestratorError,
    QueueItem,
    VllmModelConfig,
    build_benchmark_command,
    commercial_provider_by_id,
    commercial_variant_enables_thinking,
    derive_max_workers,
    effective_max_model_calls,
    is_model_runnable,
    load_config,
    load_json,
    model_by_id,
    normalize_prompt_variants,
    ordered_unique,
    override_runner_runs,
    render_vllm_command,
    runner_runs_for_batch,
    validate_queue_item,
)
from .orchestration_remote import (
    RemoteVllmHandle,
    SshConnection,
    VllmServerIdentity,
    copy_stream_to_log,
    register_active_runner_process,
    resolve_ssh_connection,
    start_remote_vllm_server,
    stop_active_runner_processes,
    stop_local_process,
    stop_remote_vllm_server,
    unregister_active_runner_process,
)
from .runs import parse_run_selection

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUN_ROOT = PROJECT_ROOT / "runs"
ORCHESTRATOR_ROOT = RUN_ROOT / "_orchestrator"
ACTIVE_STATE_PATH = ORCHESTRATOR_ROOT / "active_state.json"
STATUS_LOG_LOCK = threading.Lock()
STATE_LOCK = threading.RLock()


@dataclass(frozen=True)
class RepairCandidate:
    run_id: int
    prompt_variant: str
    reasoning_mode: str
    model_call_count: int
    output_directory: Path


@dataclass
class RunnerProgress:
    task_count: int = 0
    completed_count: int = 0
    batch_directory: str | None = None
    batch_timestamp: str | None = None
    batch_metadata: dict[str, Any] | None = None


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


def resolve_batch_directory(value: str, *, runs_root: Path = RUN_ROOT) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = (PROJECT_ROOT / path).resolve()
    else:
        path = path.resolve()
    if not path_is_under(path, runs_root):
        raise OrchestratorError(f"Batch directory must be inside runs/: {path}")
    if not path.is_dir():
        raise OrchestratorError(f"Batch directory does not exist: {path}")
    return path


def completed_investigation_metadata_entries(
    path: Path,
) -> list[tuple[Path, dict[str, Any]]]:
    entries: list[tuple[Path, dict[str, Any]]] = []
    for metadata_path in sorted(path.rglob("metadata.json")):
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if is_complete_investigation_metadata(metadata):
            entries.append((metadata_path, metadata))
    return entries


def unique_metadata_string(
    entries: list[tuple[Path, dict[str, Any]]],
    field: str,
) -> str | None:
    values = sorted(
        {
            value.strip()
            for _, metadata in entries
            if isinstance(value := metadata.get(field), str) and value.strip()
        }
    )
    if len(values) > 1:
        raise OrchestratorError(
            f"Repair mode found multiple {field} values in completed investigations: "
            f"{', '.join(values)}"
        )
    return values[0] if values else None


def load_repair_batch_metadata(path: Path) -> dict[str, Any]:
    metadata_path = path / "batch_metadata.json"
    metadata: dict[str, Any] = {}
    try:
        loaded = json.loads(metadata_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        loaded = {}
    except json.JSONDecodeError:
        loaded = {}
    if isinstance(loaded, dict):
        metadata = dict(loaded)
    else:
        raise OrchestratorError(f"Batch metadata must be an object: {metadata_path}")

    task_count = metadata.get("taskCount")
    if task_count is not None and (
        isinstance(task_count, bool)
        or not isinstance(task_count, int)
        or task_count <= 0
    ):
        raise OrchestratorError(
            f"Repair batch metadata has invalid taskCount: {metadata_path}"
        )
    completed_count = metadata.get("completedInvestigationCount")
    if completed_count is not None and (
        isinstance(completed_count, bool)
        or not isinstance(completed_count, int)
        or completed_count < 0
    ):
        raise OrchestratorError(
            f"Repair batch metadata has invalid completedInvestigationCount: {metadata_path}"
        )

    entries = completed_investigation_metadata_entries(path)
    provider = metadata.get("providerId")
    if not isinstance(provider, str) or not provider.strip():
        provider = unique_metadata_string(entries, "providerId")
        if provider:
            metadata["providerId"] = provider
    model_id = metadata.get("modelId")
    if not isinstance(model_id, str) or not model_id.strip():
        model_id = unique_metadata_string(entries, "modelId")
        if model_id:
            metadata["modelId"] = model_id
    if not isinstance(metadata.get("reasoningModes"), list):
        reasoning_modes = ordered_unique(
            [
                str(value)
                for _, item in entries
                if isinstance(value := item.get("reasoningMode"), str)
            ],
            ["no_thinking", "thinking"],
        )
        if reasoning_modes:
            metadata["reasoningModes"] = reasoning_modes
    if not isinstance(metadata.get("opencodeVariant"), str):
        opencode_variant = unique_metadata_string(entries, "opencodeVariant")
        if opencode_variant:
            metadata["opencodeVariant"] = opencode_variant
    if "runIds" not in metadata:
        run_ids: list[int] = []
        for _, item in entries:
            try:
                run_ids.append(int(item.get("runId")))
            except (TypeError, ValueError):
                continue
        run_ids = sorted(set(run_ids))
        if run_ids:
            metadata["runIds"] = run_ids
    if "taskCount" not in metadata and entries:
        metadata["taskCount"] = len(entries)
    if "completedInvestigationCount" not in metadata and entries:
        metadata["completedInvestigationCount"] = len(entries)
    if not metadata and not entries:
        raise OrchestratorError(
            "Repair mode requires batch metadata or at least one completed "
            f"investigation metadata under: {path}"
        )
    return metadata


def repair_candidates_for_batch(path: Path) -> list[RepairCandidate]:
    candidates: list[RepairCandidate] = []
    for metadata_path, metadata in completed_investigation_metadata_entries(path):
        if metadata.get("scoreStatus") != "NO CONCLUSION":
            continue
        run_id = metadata.get("runId")
        prompt_variant = metadata.get("promptVariant")
        reasoning_mode = metadata.get("reasoningMode")
        model_call_count = metadata.get("modelCallCount")
        if (
            not isinstance(run_id, int)
            or not isinstance(prompt_variant, str)
            or not isinstance(reasoning_mode, str)
            or not isinstance(model_call_count, int)
        ):
            continue
        candidates.append(
            RepairCandidate(
                run_id=run_id,
                prompt_variant=prompt_variant,
                reasoning_mode=reasoning_mode,
                model_call_count=model_call_count,
                output_directory=metadata_path.parent,
            )
        )
    return candidates


def print_repair_candidates(candidates: list[RepairCandidate]) -> None:
    print("\nNO CONCLUSION investigations eligible for repair:")
    for index, candidate in enumerate(candidates, start=1):
        print(
            f"  {index}. {candidate.prompt_variant}/{candidate.reasoning_mode}/"
            f"run{candidate.run_id}: model calls {candidate.model_call_count}, "
            f"output {candidate.output_directory}"
        )


def choose_repair_mode() -> str | None:
    while True:
        choice = (
            input("Repair mode: scratch, continue, or cancel [s/c/q]: ").strip().lower()
        )
        if choice in {"s", "scratch", "rerun", "restart"}:
            return "scratch"
        if choice in {"c", "continue", "resume"}:
            return "continue"
        if choice in {"q", "quit", "cancel"}:
            return None
        print("Please enter s, c, or q.")


def scalar_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OrchestratorError(f"Repair batch metadata is missing {label}")
    return value.strip()


def repair_queue_item_from_batch(
    *,
    batch_metadata: dict[str, Any],
    candidates: list[RepairCandidate],
    repair_mode: str,
    max_workers: int,
    max_model_calls: int,
) -> QueueItem:
    provider = scalar_string(batch_metadata.get("providerId"), "providerId")
    model_id = scalar_string(batch_metadata.get("modelId"), "modelId")
    reasoning_modes = batch_metadata.get("reasoningModes")
    if not isinstance(reasoning_modes, list) or len(reasoning_modes) != 1:
        raise OrchestratorError(
            "Repair mode requires exactly one reasoning mode in batch_metadata.json."
        )
    reasoning_mode = scalar_string(reasoning_modes[0], "reasoningModes[0]")
    prompt_variants = ",".join(
        variant
        for variant in VARIANTS
        if any(candidate.prompt_variant == variant for candidate in candidates)
    )
    opencode_variant = (
        str(batch_metadata["opencodeVariant"])
        if isinstance(batch_metadata.get("opencodeVariant"), str)
        else None
    )
    return QueueItem(
        item_id="repair-0001",
        provider=provider,
        model_id=model_id,
        thinking_enabled=reasoning_mode == "thinking",
        batch_count=1,
        opencode_variant=opencode_variant,
        max_workers=max_workers,
        max_model_calls=max_model_calls,
        prompt_variants=normalize_prompt_variants(prompt_variants or "all"),
        repair_mode=repair_mode,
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


def prompt_incomplete_batch_resume_mode(batch: dict[str, Any], path: Path) -> str:
    complete, partial_or_error = incomplete_batch_progress(path)
    print(
        "\nIncomplete batch found: "
        f"{batch.get('batchId', 'unknown')} {batch_label(batch)}"
    )
    print(f"  Directory: {path}")
    print(f"  Complete investigations found: {complete}")
    print(f"  Partial/error metadata files found: {partial_or_error}")
    print("  Non-started investigations will be detected by the runner.")
    while True:
        choice = (
            input(
                "Restore completed investigations and rerun only missing/partial ones? "
                "[r restore / z zero]: "
            )
            .strip()
            .lower()
        )
        if choice in {"r", "restore", "resume", "partial", "y", "yes"}:
            return "partial"
        if choice in {"z", "zero", "restart", "fresh", "n", "no"}:
            return "restart"
        print("Please enter r or z.")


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


def format_seconds(seconds: float | int | None) -> str:
    if seconds is None:
        return "unknown"
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h{minutes:02d}m{secs:02d}s"
    if minutes:
        return f"{minutes}m{secs:02d}s"
    return f"{secs}s"


def item_batch_label(item: QueueItem) -> str:
    if item.provider == "vllm":
        thinking = "ON" if item.thinking_enabled else "OFF"
        return f"{item.provider}/{item.model_id} thinking {thinking}"
    variant = item.opencode_variant or "unknown"
    return f"{item.provider}/{item.model_id} variant {variant}"


def batch_label(batch: dict[str, Any]) -> str:
    provider = str(batch.get("provider") or "unknown")
    model_id = str(batch.get("modelId") or "unknown")
    if provider == "vllm":
        thinking = "ON" if batch.get("thinkingEnabled") else "OFF"
        return f"{provider}/{model_id} thinking {thinking}"
    variant = str(batch.get("opencodeVariant") or "unknown")
    return f"{provider}/{model_id} variant {variant}"


def vllm_identity_label(identity: VllmServerIdentity) -> str:
    thinking = "ON" if identity.thinking_enabled else "OFF"
    return f"vllm/{identity.model_id} thinking {thinking}"


def model_call_limit_label(max_model_calls: int) -> str:
    return "unlimited" if max_model_calls == 0 else str(max_model_calls)


def queue_label(item: QueueItem) -> str:
    workers = (
        f", max workers {item.max_workers}" if item.max_workers is not None else ""
    )
    model_calls = (
        f", max model calls {model_call_limit_label(item.max_model_calls)}"
        if item.max_model_calls is not None
        else ""
    )
    prompt_variants = normalize_prompt_variants(item.prompt_variants)
    repair = f", repair {item.repair_mode}" if item.repair_mode else ""
    return (
        f"{item_batch_label(item)}, prompts {prompt_variants}"
        f"{workers}{model_calls}{repair} x {item.batch_count} batch(es)"
    )


def print_queue(items: list[QueueItem]) -> None:
    if not items:
        print("Queue is empty.")
        return
    print("\nCurrent queue:")
    for index, item in enumerate(items, start=1):
        print(f"  {index}. {queue_label(item)}")


def read_int(prompt: str, *, minimum: int = 1) -> int:
    while True:
        value = input(prompt).strip()
        try:
            number = int(value)
        except ValueError:
            print(f"Please enter an integer >= {minimum}.")
            continue
        if number < minimum:
            print(f"Please enter an integer >= {minimum}.")
            continue
        return number


def read_max_model_calls() -> int:
    while True:
        value = input("Maximum model calls per investigation [unlimited]: ").strip()
        if value in {"", "0"}:
            return 0
        try:
            number = int(value)
        except ValueError:
            number = -1
        if number > 0:
            return number
        print("Please enter a positive integer, 0, or press Enter for unlimited.")


def read_prompt_variants(default: str = "all") -> str:
    while True:
        value = input(f"Prompt variants [{default}]: ").strip()
        try:
            return normalize_prompt_variants(value, default=default)
        except OrchestratorError as error:
            print(error)


def read_runner_runs(default: str) -> str:
    print("\nBenchmark runs:")
    print("  Use all, comma lists like 1234,1248,1250, or ranges like 1250-1253.")
    while True:
        value = input(f"Runs [{default}]: ").strip() or default
        try:
            run_ids = parse_run_selection(value)
        except ValueError as error:
            print(error)
            continue
        count_label = "run" if len(run_ids) == 1 else "runs"
        print(f"Using runs: {value} ({len(run_ids)} {count_label}).")
        return value


def choose_provider(config: OrchestratorConfig) -> str | None:
    provider_ids = ["vllm"] + list(config.commercial_providers)
    while True:
        print("\nProviders:")
        for index, provider_id in enumerate(provider_ids, start=1):
            if provider_id == "vllm":
                status = "enabled" if config.vllm.enabled else "disabled"
            else:
                status = (
                    "enabled"
                    if config.commercial_providers[provider_id].enabled
                    else "disabled"
                )
            print(f"  {index}. {provider_id} ({status})")
        print("  0. Back")
        choice = read_int("Choose provider: ", minimum=0)
        if choice == 0:
            return None
        if 1 <= choice <= len(provider_ids):
            provider_id = provider_ids[choice - 1]
            if provider_id == "vllm" and not config.vllm.enabled:
                print("vLLM provider is disabled in config.")
                continue
            if (
                provider_id != "vllm"
                and not config.commercial_providers[provider_id].enabled
            ):
                print(f"{provider_id} provider is disabled in config.")
                continue
            return provider_id
        print("Invalid provider number.")


def choose_vllm_model(config: OrchestratorConfig) -> VllmModelConfig | None:
    while True:
        print("\nvLLM models:")
        for index, model in enumerate(config.vllm.models, start=1):
            toggle = (
                "thinking toggle" if model.thinking_toggle else "no thinking toggle"
            )
            status = "configured" if is_model_runnable(model) else "not ready"
            print(f"  {index}. {model.model_id} ({toggle}, {status})")
        print("  0. Back")
        choice = read_int("Choose model: ", minimum=0)
        if choice == 0:
            return None
        if 1 <= choice <= len(config.vllm.models):
            model = config.vllm.models[choice - 1]
            if not is_model_runnable(model):
                print(
                    f"{model.model_id} is not ready for execution. "
                    "Edit the selected orchestrator config before selecting it."
                )
                continue
            return model
        print("Invalid model number.")


def choose_thinking(model: VllmModelConfig) -> bool:
    if not model.thinking_toggle:
        print("This model has no vLLM thinking toggle; using thinking OFF.")
        return False
    while True:
        value = input("Enable vLLM thinking for this server? [y/n]: ").strip().lower()
        if value in {"y", "yes"}:
            return True
        if value in {"n", "no"}:
            return False
        print("Please enter y or n.")


def choose_commercial_model(
    provider: CommercialProviderConfig,
) -> CommercialModelConfig | None:
    while True:
        print(f"\n{provider.provider_id} models:")
        for index, model in enumerate(provider.models, start=1):
            print(f"  {index}. {model.model_id}")
        print("  0. Back")
        choice = read_int("Choose model: ", minimum=0)
        if choice == 0:
            return None
        if 1 <= choice <= len(provider.models):
            return provider.models[choice - 1]
        print("Invalid model number.")


def choose_commercial_variant(model: CommercialModelConfig) -> str | None:
    while True:
        print(f"\nOpenCode variants for {model.model_id}:")
        for index, variant in enumerate(model.variants, start=1):
            print(f"  {index}. {variant}")
        print("  0. Back")
        choice = read_int("Choose variant: ", minimum=0)
        if choice == 0:
            return None
        if 1 <= choice <= len(model.variants):
            return model.variants[choice - 1]
        print("Invalid variant number.")


def build_queue_interactive(config: OrchestratorConfig) -> list[QueueItem]:
    items: list[QueueItem] = []
    next_item_number = 1
    while True:
        print_queue(items)
        action = input("\nAction: add, remove N, up N, down N, start, quit: ").strip()
        if action == "add":
            provider = choose_provider(config)
            if provider is None:
                continue
            if provider == "vllm":
                model = choose_vllm_model(config)
                if model is None:
                    continue
                model_id = model.model_id
                thinking_enabled = choose_thinking(model)
                opencode_variant = None
                max_workers = None
            else:
                commercial_provider = commercial_provider_by_id(config, provider)
                commercial_model = choose_commercial_model(commercial_provider)
                if commercial_model is None:
                    continue
                opencode_variant = choose_commercial_variant(commercial_model)
                if opencode_variant is None:
                    continue
                model_id = commercial_model.model_id
                thinking_enabled = commercial_variant_enables_thinking(opencode_variant)
                max_workers = read_int("Maximum concurrent workers: ", minimum=1)
            prompt_variants = read_prompt_variants(config.runner.prompt_variants)
            max_model_calls = read_max_model_calls()
            batch_count = read_int("Number of batches: ", minimum=1)
            items.append(
                QueueItem(
                    item_id=f"item-{next_item_number:04d}",
                    provider=provider,
                    model_id=model_id,
                    thinking_enabled=thinking_enabled,
                    batch_count=batch_count,
                    opencode_variant=opencode_variant,
                    max_workers=max_workers,
                    max_model_calls=max_model_calls,
                    prompt_variants=prompt_variants,
                )
            )
            next_item_number += 1
            continue
        if action == "start":
            if not items:
                print("Add at least one batch before starting.")
                continue
            return items
        if action == "quit":
            return []
        match = re.fullmatch(r"(remove|up|down)\s+(\d+)", action)
        if not match:
            print("Unknown action.")
            continue
        verb, number_text = match.groups()
        index = int(number_text) - 1
        if index < 0 or index >= len(items):
            print("Queue item number is out of range.")
            continue
        if verb == "remove":
            items.pop(index)
        elif verb == "up" and index > 0:
            items[index - 1], items[index] = items[index], items[index - 1]
        elif verb == "down" and index + 1 < len(items):
            items[index + 1], items[index] = items[index], items[index + 1]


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
                f"investigations, pending {pending_count if pending_count is not None else '?'}.",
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
                        f"{config.vllm.server.max_concurrent_batches} concurrent runners: "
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


def prompt_resume_or_new() -> str:
    while True:
        choice = (
            input(
                "Incomplete orchestrator state found. Resume it? [y resume / n new]: "
            )
            .strip()
            .lower()
        )
        if choice in {"y", "yes", "resume"}:
            return "resume"
        if choice in {"n", "no", "new"}:
            return "new"
        print("Please enter y or n.")


def run_repair_batch_interactive(
    config: OrchestratorConfig, batch_dir_value: str
) -> int:
    batch_dir = resolve_batch_directory(batch_dir_value)
    candidates = repair_candidates_for_batch(batch_dir)
    if not candidates:
        print(status_line("No completed NO CONCLUSION investigations found."))
        return 0
    batch_metadata = load_repair_batch_metadata(batch_dir)
    print_repair_candidates(candidates)
    repair_mode = choose_repair_mode()
    if repair_mode is None:
        print(status_line("No repair orchestration started."), flush=True)
        return 0
    max_workers = read_int("Maximum concurrent workers: ", minimum=1)
    max_model_calls = read_max_model_calls()
    item = repair_queue_item_from_batch(
        batch_metadata=batch_metadata,
        candidates=candidates,
        repair_mode=repair_mode,
        max_workers=max_workers,
        max_model_calls=max_model_calls,
    )
    validate_queue_item(config, item)
    state, state_path = create_state([item], runner_runs=config.runner.runs)
    batch = state["batches"][0]
    batch["batchDirectory"] = str(batch_dir)
    batch["batchTimestamp"] = batch_dir.name
    batch["resumeBatchDirectory"] = str(batch_dir)
    batch["repairBatchDirectory"] = str(batch_dir)
    batch["repairCandidateCount"] = len(candidates)
    save_state(state, state_path)
    return execute_state(config, state, state_path)


def command_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
        help="Path to benchmark_orchestrator.json.",
    )
    parser.add_argument(
        "--runs",
        default=None,
        help=(
            "Override runner.runs from the config. Use 'all', a comma-separated "
            "list such as '1234,1248,1250', or ranges such as "
            "'1235,1250-1253,1255-1257'."
        ),
    )
    parser.add_argument(
        "--repair-batch-dir",
        default=None,
        help=(
            "Repair completed NO CONCLUSION investigations in an existing batch "
            "directory, including partial batches, instead of creating a new queue."
        ),
    )
    args = parser.parse_args(argv)
    config = load_config(Path(args.config))
    if args.runs is not None:
        try:
            parse_run_selection(args.runs)
        except ValueError as error:
            parser.error(str(error))
        config = override_runner_runs(config, args.runs)

    if args.repair_batch_dir:
        return run_repair_batch_interactive(config, args.repair_batch_dir)

    active = load_active_state()
    if active is not None:
        state, state_path = active
        if prompt_resume_or_new() == "resume":
            has_work = prepare_state_for_resume(state, incomplete_batch_policy="ask")
            if args.runs is not None and has_work:
                override_state_runner_runs(state, config.runner.runs)
            save_state(state, state_path)
            if not has_work:
                state["status"] = "completed"
                save_state(state, state_path)
                log_status(
                    "Previous orchestration was already complete.",
                    state_path=state_path,
                )
                return 0
            return execute_state(config, state, state_path)

    if args.runs is None:
        config = override_runner_runs(config, read_runner_runs(config.runner.runs))

    queue_items = build_queue_interactive(config)
    if not queue_items:
        print(status_line("No orchestration started."), flush=True)
        return 0
    for item in queue_items:
        validate_queue_item(config, item)
    state, state_path = create_state(queue_items, runner_runs=config.runner.runs)
    save_state(state, state_path)
    return execute_state(config, state, state_path)


def main() -> int:
    try:
        return command_main()
    except OrchestratorError as error:
        print(status_line(f"Error: {error}"), file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
