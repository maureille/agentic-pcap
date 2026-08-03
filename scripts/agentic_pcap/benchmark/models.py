"""Benchmark configuration, task models, and stable naming helpers."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ..paths import PROJECT_ROOT
from ..runs import configured_run_ids, expected_answers_by_run, parse_run_selection
from ..workspace import pcap_dir_for, slugify_model_id

VARIANTS = [
    "P0_signature",
    "P1_observables",
    "P2_differential",
    "P3_workflow",
    "P4_evidence_policy",
    "P5_full",
]
REASONING_MODES = ["no_thinking", "thinking"]

RUN_ROOT = PROJECT_ROOT / "runs"
WORKSPACE_LOCK_ROOT = RUN_ROOT / "_workspace_locks"
SUMMARY_OUTPUT_LOCK_PATH = RUN_ROOT / "_summary_outputs.lock"
EXPECTED_ANSWERS = expected_answers_by_run()
SCHEDULER_POLL_SECONDS = 0.1
SCHEDULER_STATUS_INTERVAL_SECONDS = 30.0


def prompt_path_for(
    variant: str,
    reasoning_mode: str,
    root: Path = PROJECT_ROOT,
) -> Path:
    return root / "prompts" / "variants" / variant / f"{reasoning_mode}.md"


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
    missing_expected = [
        run_id for run_id in run_ids if run_id not in EXPECTED_ANSWERS
    ]
    if missing_expected:
        run_list = ", ".join(f"run{run_id}" for run_id in missing_expected)
        raise ValueError(
            "Missing expected attack mapping for "
            f"{run_list}. Add each run to config/benchmark_runs.csv before "
            "benchmarking."
        )

    for run_id in run_ids:
        pcap_dir_for(run_id)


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


def task_output_dir(task: BenchmarkTask, config: MatrixConfig) -> Path:
    return (
        config.batch_dir
        / task.prompt_variant
        / task.reasoning_mode
        / f"run{task.run_id}"
    )


def task_key(task: BenchmarkTask) -> tuple[str, str, int]:
    return task.prompt_variant, task.reasoning_mode, task.run_id
