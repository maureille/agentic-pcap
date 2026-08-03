"""Interactive prompts and human-readable orchestration labels."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..runs import parse_run_selection
from .commands import is_model_runnable
from .config import (
    commercial_provider_by_id,
    commercial_variant_enables_thinking,
    normalize_prompt_variants,
)
from .models import (
    CommercialModelConfig,
    CommercialProviderConfig,
    OrchestratorConfig,
    OrchestratorError,
    QueueItem,
    RepairCandidate,
    VllmModelConfig,
    VllmServerIdentity,
)
from .state import incomplete_batch_progress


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


__all__ = [
    "print_repair_candidates",
    "choose_repair_mode",
    "prompt_incomplete_batch_resume_mode",
    "format_seconds",
    "item_batch_label",
    "batch_label",
    "vllm_identity_label",
    "model_call_limit_label",
    "queue_label",
    "print_queue",
    "read_int",
    "read_max_model_calls",
    "read_prompt_variants",
    "read_runner_runs",
    "choose_provider",
    "choose_vllm_model",
    "choose_thinking",
    "choose_commercial_model",
    "choose_commercial_variant",
    "build_queue_interactive",
    "prompt_resume_or_new",
]
