"""Run OpenCode benchmark matrices across prompt variants and reasoning modes."""

from __future__ import annotations

import argparse
import shutil
import time
from typing import Any

from ..opencode import DefaultModel
from ..paths import PROJECT_ROOT
from ..results import (
    append_variant_summaries,
    parse_existing_outputs,
    render_global_dashboard,
    rescore_existing_outputs,
    write_batch_metadata,
)
from ..workspace import slugify_model_id
from .execution import run_one
from .locks import exclusive_summary_outputs
from .models import (
    REASONING_MODES,
    RUN_ROOT,
    VARIANTS,
    BenchmarkInterrupted,
    BenchmarkTask,
    MatrixConfig,
    model_output_dir_name,
    model_ref,
    parse_choice_list,
    parse_requested_runs,
    resume_batch_dir,
    task_key,
    unique_batch_dir,
    unique_batch_timestamp,
    validate_requested_runs,
)
from .process import emit_json, install_signal_handlers, request_shutdown
from .repair import (
    refresh_summaries_for_rescored,
    repair_no_conclusion_plan,
    split_resume_tasks,
    task_key_from_metadata,
    write_accumulated_repair_metadata,
)
from .repair_execution import run_one_repair_continue
from .scheduling import run_tasks_pcap_aware, sequential_scheduler_metrics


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
        help=(
            "Maximum number of continuation prompts when no final conclusion "
            "is found."
        ),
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
                    "message": (
                        "All requested investigations already have complete metadata."
                    ),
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
                "message": (
                    "Benchmark interrupted; active OpenCode process groups were "
                    "stopped."
                ),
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
