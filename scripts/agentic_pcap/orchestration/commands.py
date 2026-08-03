"""Benchmark and vLLM command construction."""

from __future__ import annotations

import math
import shlex
from typing import Any

from .config import (
    commercial_model_by_id,
    commercial_provider_by_id,
    commercial_variant_enables_thinking,
    model_by_id,
    normalize_prompt_variants,
)
from .models import (
    OrchestratorConfig,
    OrchestratorError,
    QueueItem,
    ServerConfig,
    VllmModelConfig,
)


def is_model_runnable(model: VllmModelConfig) -> bool:
    template = model.command_template.strip()
    return (
        bool(template)
        and not template.upper().startswith("TODO")
        and "REPLACE_" not in template
    )


def render_vllm_command(
    model: VllmModelConfig,
    *,
    thinking_enabled: bool,
) -> str:
    if thinking_enabled and not model.thinking_toggle:
        raise OrchestratorError(
            f"Model {model.model_id} does not expose a vLLM thinking toggle"
        )
    if not is_model_runnable(model):
        raise OrchestratorError(
            f"Model {model.model_id} has no runnable vLLM commandTemplate in config"
        )
    rendered = model.command_template
    replacements = {
        "{thinking_json}": "true" if thinking_enabled else "false",
        "{model_id}": model.model_id,
        "{served_model_name}": model.model_id,
    }
    for token, value in replacements.items():
        rendered = rendered.replace(token, value)
    return rendered


def derive_max_workers(
    rendered_vllm_command: str,
    model: VllmModelConfig,
    server: ServerConfig,
) -> int:
    if model.max_workers is not None:
        return model.max_workers

    try:
        tokens = shlex.split(rendered_vllm_command, posix=True)
    except ValueError:
        tokens = rendered_vllm_command.replace("\\\n", " ").split()

    normalized_tokens = [token.strip() for token in tokens]
    for index, token in enumerate(normalized_tokens):
        if token == "--max-num-seqs" and index + 1 < len(tokens):
            try:
                value = int(normalized_tokens[index + 1])
            except ValueError:
                continue
            if value > 0:
                return max(1, math.ceil(value * server.worker_oversubscription_factor))
        if token.startswith("--max-num-seqs="):
            try:
                value = int(token.split("=", 1)[1])
            except ValueError:
                continue
            if value > 0:
                return max(1, math.ceil(value * server.worker_oversubscription_factor))
    return server.default_max_workers


def build_benchmark_command(
    config: OrchestratorConfig,
    item: QueueItem,
    *,
    max_workers: int,
    runs: str | None = None,
) -> list[str]:
    validate_queue_item(config, item)
    if (
        isinstance(max_workers, bool)
        or not isinstance(max_workers, int)
        or max_workers < 1
    ):
        raise OrchestratorError("max_workers must be at least 1")
    if item.provider != "vllm" and item.max_workers != max_workers:
        raise OrchestratorError(
            f"Commercial queue item {item.provider}/{item.model_id} has "
            f"maxWorkers={item.max_workers}, not {max_workers}"
        )

    provider_id = item.provider
    reasoning_mode = "thinking" if item.thinking_enabled else "no_thinking"
    if item.provider != "vllm":
        provider = commercial_provider_by_id(config, item.provider)
        provider_id = provider.opencode_provider_id

    command = [
        config.runner.python_binary,
        config.runner.script,
        "--runs",
        runs if runs is not None else config.runner.runs,
        "--provider",
        provider_id,
        "--model",
        item.model_id,
        "--prompt-variants",
        normalize_prompt_variants(
            item.prompt_variants, default=config.runner.prompt_variants
        ),
        "--thinking-mode",
        reasoning_mode,
        "--max-workers",
        str(max_workers),
    ]
    if item.opencode_variant is not None:
        command.extend(["--opencode-variant", item.opencode_variant])
        if item.thinking_enabled:
            command.append("--opencode-thinking")
    if config.runner.opencode_binary != "opencode":
        command.extend(["--opencode-binary", config.runner.opencode_binary])
    max_model_calls = effective_max_model_calls(config, item)
    if max_model_calls > 0:
        command.extend(["--max-model-calls", str(max_model_calls)])
    if config.runner.max_continuations != 5:
        command.extend(["--max-continuations", str(config.runner.max_continuations)])
    return command


def runner_runs_for_batch(
    config: OrchestratorConfig,
    state: dict[str, Any],
    batch: dict[str, Any],
) -> str:
    batch_runs = batch.get("runnerRuns")
    if isinstance(batch_runs, str) and batch_runs.strip():
        return batch_runs
    state_runs = state.get("runnerRuns")
    if isinstance(state_runs, str) and state_runs.strip():
        return state_runs
    return config.runner.runs


def effective_max_model_calls(config: OrchestratorConfig, item: QueueItem) -> int:
    if item.max_model_calls is None:
        return config.runner.max_model_calls
    return item.max_model_calls


def validate_queue_item(config: OrchestratorConfig, item: QueueItem) -> None:
    if item.max_model_calls is not None and (
        isinstance(item.max_model_calls, bool)
        or not isinstance(item.max_model_calls, int)
        or item.max_model_calls < 0
    ):
        raise OrchestratorError("maxModelCalls must be a non-negative integer")
    if item.max_workers is not None and (
        isinstance(item.max_workers, bool)
        or not isinstance(item.max_workers, int)
        or item.max_workers < 1
    ):
        raise OrchestratorError("maxWorkers must be a positive integer")
    normalize_prompt_variants(item.prompt_variants)

    if item.provider == "vllm":
        if not config.vllm.enabled:
            raise OrchestratorError("vLLM provider is disabled in config")
        model = model_by_id(config, item.model_id)
        if item.opencode_variant is not None:
            raise OrchestratorError(
                "vLLM queue items must not define an OpenCode variant"
            )
        if item.thinking_enabled and not model.thinking_toggle:
            raise OrchestratorError(
                f"Model {item.model_id} does not support vLLM thinking toggle"
            )
        if not is_model_runnable(model):
            raise OrchestratorError(
                f"Model {item.model_id} does not have a runnable commandTemplate. "
                "Edit the selected orchestrator config before running it."
            )
        return

    provider = commercial_provider_by_id(config, item.provider)
    if not provider.enabled:
        raise OrchestratorError(f"Provider {item.provider!r} is disabled in config")
    model = commercial_model_by_id(provider, item.model_id)
    if item.opencode_variant is None:
        raise OrchestratorError(
            f"Commercial queue item {item.provider}/{item.model_id} "
            "is missing an OpenCode variant"
        )
    if item.opencode_variant not in model.variants:
        raise OrchestratorError(
            f"Unsupported variant {item.opencode_variant!r} for "
            f"{item.provider}/{item.model_id}"
        )
    expected_thinking = commercial_variant_enables_thinking(item.opencode_variant)
    if item.thinking_enabled != expected_thinking:
        raise OrchestratorError(
            f"Variant {item.opencode_variant!r} for {item.provider}/{item.model_id} "
            f"requires thinkingEnabled={str(expected_thinking).lower()}"
        )
    if (
        isinstance(item.max_workers, bool)
        or not isinstance(item.max_workers, int)
        or item.max_workers < 1
    ):
        raise OrchestratorError(
            f"Commercial queue item {item.provider}/{item.model_id} "
            "must define maxWorkers"
        )


__all__ = [
    "build_benchmark_command",
    "derive_max_workers",
    "effective_max_model_calls",
    "is_model_runnable",
    "render_vllm_command",
    "runner_runs_for_batch",
    "validate_queue_item",
]
