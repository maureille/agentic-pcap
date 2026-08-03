"""Interactively orchestrate benchmark batches across configured providers.

The orchestrator starts and stops vLLM servers when needed, then delegates
benchmark execution to the matrix runner so scoring, exports, PCAP cleanup, and
dashboard generation remain centralized in the runner.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..runs import parse_run_selection
from .commands import validate_queue_item
from .config import DEFAULT_CONFIG_PATH, load_config, override_runner_runs
from .engine import execute_state
from .interaction import (
    build_queue_interactive,
    choose_repair_mode,
    print_repair_candidates,
    prompt_resume_or_new,
    read_int,
    read_max_model_calls,
    read_runner_runs,
)
from .models import OrchestratorConfig, OrchestratorError
from .repair import (
    load_repair_batch_metadata,
    repair_candidates_for_batch,
    repair_queue_item_from_batch,
    resolve_batch_directory,
)
from .state import (
    create_state,
    load_active_state,
    log_status,
    override_state_runner_runs,
    prepare_state_for_resume,
    save_state,
    status_line,
)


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


__all__ = ["command_main", "main", "run_repair_batch_interactive"]
