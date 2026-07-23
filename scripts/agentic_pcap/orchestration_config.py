"""Orchestrator configuration and command construction."""

from __future__ import annotations

import json
import math
import shlex
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "benchmark_orchestrator.json"
VLLM_ONLY_PROVIDER_KEYS = {"ssh", "server"}
VLLM_ONLY_MODEL_KEYS = {"commandTemplate", "maxWorkers", "thinkingToggle"}
VARIANTS = [
    "P0_signature",
    "P1_observables",
    "P2_differential",
    "P3_workflow",
    "P4_evidence_policy",
    "P5_full",
]


class OrchestratorError(RuntimeError):
    """Raised for configuration or execution errors in the orchestrator."""


@dataclass(frozen=True)
class RunnerConfig:
    python_binary: str
    script: str
    runs: str
    prompt_variants: str
    opencode_binary: str
    max_model_calls: int
    max_continuations: int


@dataclass(frozen=True)
class SshConfig:
    host_env: str
    user_env: str
    port_env: str
    password_env: str
    default_port: int
    strict_host_key_checking: str | None


@dataclass(frozen=True)
class ServerConfig:
    remote_working_directory: str
    startup_pattern: str
    startup_timeout_seconds: int
    shutdown_grace_seconds: int
    default_max_workers: int
    worker_oversubscription_factor: float
    max_concurrent_batches: int


@dataclass(frozen=True)
class VllmModelConfig:
    model_id: str
    thinking_toggle: bool
    command_template: str
    max_workers: int | None


@dataclass(frozen=True)
class VllmProviderConfig:
    enabled: bool
    ssh: SshConfig
    server: ServerConfig
    models: list[VllmModelConfig]


@dataclass(frozen=True)
class CommercialModelConfig:
    model_id: str
    variants: list[str]


@dataclass(frozen=True)
class CommercialProviderConfig:
    provider_id: str
    enabled: bool
    opencode_provider_id: str
    models: list[CommercialModelConfig]


@dataclass(frozen=True)
class OrchestratorConfig:
    version: int
    runner: RunnerConfig
    vllm: VllmProviderConfig
    commercial_providers: dict[str, CommercialProviderConfig]


@dataclass(frozen=True)
class QueueItem:
    item_id: str
    provider: str
    model_id: str
    thinking_enabled: bool
    batch_count: int
    opencode_variant: str | None = None
    max_workers: int | None = None
    max_model_calls: int | None = None
    prompt_variants: str = "all"
    repair_mode: str | None = None


def load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise OrchestratorError(f"Missing orchestrator config: {path}") from error
    except json.JSONDecodeError as error:
        raise OrchestratorError(f"Invalid JSON in {path}: {error}") from error
    if not isinstance(data, dict):
        raise OrchestratorError(f"Orchestrator config must be a JSON object: {path}")
    return data


def require_mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise OrchestratorError(f"{label} must be an object")
    return value


def require_string(value: Any, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise OrchestratorError(f"{label} must be a string")
    if not allow_empty and not value.strip():
        raise OrchestratorError(f"{label} must not be empty")
    return value


def require_int(value: Any, label: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise OrchestratorError(f"{label} must be an integer")
    if minimum is not None and value < minimum:
        raise OrchestratorError(f"{label} must be at least {minimum}")
    return value


def optional_int(value: Any, label: str, *, minimum: int | None = None) -> int | None:
    if value is None:
        return None
    return require_int(value, label, minimum=minimum)


def require_positive_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OrchestratorError(f"{label} must be a number")
    result = float(value)
    if result <= 0:
        raise OrchestratorError(f"{label} must be greater than 0")
    return result


def require_string_list(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise OrchestratorError(f"{label} must be a non-empty list")
    result: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        text = require_string(item, f"{label}[{index}]").strip()
        if text in seen:
            raise OrchestratorError(f"Duplicate value in {label}: {text}")
        seen.add(text)
        result.append(text)
    return result


PROMPT_VARIANT_ALIASES = {variant.split("_", 1)[0]: variant for variant in VARIANTS}


def normalize_prompt_variants(value: str | None, *, default: str = "all") -> str:
    text = default if value is None or not value.strip() else value.strip()
    if text == "all":
        return "all"
    normalized: list[str] = []
    seen: set[str] = set()
    for raw_item in text.split(","):
        item = raw_item.strip()
        if not item:
            continue
        variant = PROMPT_VARIANT_ALIASES.get(item, item)
        if variant not in VARIANTS:
            choices = ", ".join(["all", *VARIANTS, *PROMPT_VARIANT_ALIASES])
            raise OrchestratorError(
                f"Unknown prompt variant {item!r}. Valid values: {choices}"
            )
        if variant in seen:
            continue
        seen.add(variant)
        normalized.append(variant)
    if not normalized:
        raise OrchestratorError("Prompt variants must not be empty")
    if normalized == VARIANTS:
        return "all"
    return ",".join(normalized)


def ordered_unique(values: list[str], preferred_order: list[str]) -> list[str]:
    seen = set(values)
    ordered = [value for value in preferred_order if value in seen]
    ordered.extend(sorted(seen.difference(ordered)))
    return ordered


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> OrchestratorConfig:
    raw = load_json(path)
    version = require_int(raw.get("version"), "version", minimum=1)

    runner_raw = require_mapping(raw.get("runner"), "runner")
    runner = RunnerConfig(
        python_binary=require_string(
            runner_raw.get("pythonBinary"), "runner.pythonBinary"
        ),
        script=require_string(runner_raw.get("script"), "runner.script"),
        runs=require_string(runner_raw.get("runs"), "runner.runs"),
        prompt_variants=normalize_prompt_variants(
            require_string(
                runner_raw.get("promptVariants"),
                "runner.promptVariants",
            )
        ),
        opencode_binary=require_string(
            runner_raw.get("opencodeBinary", "opencode"),
            "runner.opencodeBinary",
        ),
        max_model_calls=require_int(
            runner_raw.get("maxModelCalls", 0),
            "runner.maxModelCalls",
            minimum=0,
        ),
        max_continuations=require_int(
            runner_raw.get("maxContinuations", 5),
            "runner.maxContinuations",
            minimum=0,
        ),
    )

    providers = require_mapping(raw.get("providers"), "providers")
    if "vllm" not in providers:
        raise OrchestratorError("providers.vllm is required")

    commercial_providers: dict[str, CommercialProviderConfig] = {}
    for provider_id, provider_raw in providers.items():
        provider = require_mapping(provider_raw, f"providers.{provider_id}")
        if provider_id == "vllm":
            continue
        invalid_keys = sorted(VLLM_ONLY_PROVIDER_KEYS.intersection(provider))
        if invalid_keys:
            joined = ", ".join(invalid_keys)
            raise OrchestratorError(
                f"providers.{provider_id} must not define vLLM-only keys: {joined}"
            )
        models_raw = provider.get("models")
        if not isinstance(models_raw, list) or not models_raw:
            raise OrchestratorError(
                f"providers.{provider_id}.models must be a non-empty list"
            )
        models: list[CommercialModelConfig] = []
        seen_models: set[str] = set()
        for index, raw_model in enumerate(models_raw):
            model_label = f"providers.{provider_id}.models[{index}]"
            model_raw = require_mapping(raw_model, model_label)
            invalid_model_keys = sorted(VLLM_ONLY_MODEL_KEYS.intersection(model_raw))
            if invalid_model_keys:
                joined = ", ".join(invalid_model_keys)
                raise OrchestratorError(
                    f"{model_label} must not define vLLM-only keys: {joined}"
                )
            model_id = require_string(
                model_raw.get("modelId"), f"{model_label}.modelId"
            ).strip()
            if model_id in seen_models:
                raise OrchestratorError(
                    f"Duplicate modelId in providers.{provider_id}: {model_id}"
                )
            seen_models.add(model_id)
            models.append(
                CommercialModelConfig(
                    model_id=model_id,
                    variants=require_string_list(
                        model_raw.get("variants"),
                        f"{model_label}.variants",
                    ),
                )
            )
        commercial_providers[provider_id] = CommercialProviderConfig(
            provider_id=provider_id,
            enabled=bool(provider.get("enabled", False)),
            opencode_provider_id=require_string(
                provider.get("opencodeProviderId"),
                f"providers.{provider_id}.opencodeProviderId",
            ).strip(),
            models=models,
        )

    vllm_raw = require_mapping(providers["vllm"], "providers.vllm")
    ssh_raw = require_mapping(vllm_raw.get("ssh"), "providers.vllm.ssh")
    server_raw = require_mapping(vllm_raw.get("server"), "providers.vllm.server")
    models_raw = vllm_raw.get("models")
    if not isinstance(models_raw, list) or not models_raw:
        raise OrchestratorError("providers.vllm.models must be a non-empty list")

    ssh = SshConfig(
        host_env=require_string(ssh_raw.get("hostEnv"), "providers.vllm.ssh.hostEnv"),
        user_env=require_string(ssh_raw.get("userEnv"), "providers.vllm.ssh.userEnv"),
        port_env=require_string(ssh_raw.get("portEnv"), "providers.vllm.ssh.portEnv"),
        password_env=require_string(
            ssh_raw.get("passwordEnv"),
            "providers.vllm.ssh.passwordEnv",
        ),
        default_port=require_int(
            ssh_raw.get("defaultPort", 22),
            "providers.vllm.ssh.defaultPort",
            minimum=1,
        ),
        strict_host_key_checking=ssh_raw.get("strictHostKeyChecking")
        if isinstance(ssh_raw.get("strictHostKeyChecking"), str)
        else None,
    )
    server = ServerConfig(
        remote_working_directory=require_string(
            server_raw.get("remoteWorkingDirectory", ""),
            "providers.vllm.server.remoteWorkingDirectory",
            allow_empty=True,
        ),
        startup_pattern=require_string(
            server_raw.get("startupPattern"),
            "providers.vllm.server.startupPattern",
        ),
        startup_timeout_seconds=require_int(
            server_raw.get("startupTimeoutSeconds", 900),
            "providers.vllm.server.startupTimeoutSeconds",
            minimum=1,
        ),
        shutdown_grace_seconds=require_int(
            server_raw.get("shutdownGraceSeconds", 30),
            "providers.vllm.server.shutdownGraceSeconds",
            minimum=1,
        ),
        default_max_workers=require_int(
            server_raw.get("defaultMaxWorkers", 1),
            "providers.vllm.server.defaultMaxWorkers",
            minimum=1,
        ),
        worker_oversubscription_factor=require_positive_number(
            server_raw.get("workerOversubscriptionFactor", 1.0),
            "providers.vllm.server.workerOversubscriptionFactor",
        ),
        max_concurrent_batches=require_int(
            server_raw.get("maxConcurrentBatches", 1),
            "providers.vllm.server.maxConcurrentBatches",
            minimum=1,
        ),
    )

    models: list[VllmModelConfig] = []
    seen_models: set[str] = set()
    for index, raw_model in enumerate(models_raw):
        model_raw = require_mapping(raw_model, f"providers.vllm.models[{index}]")
        model_id = require_string(
            model_raw.get("modelId"),
            f"providers.vllm.models[{index}].modelId",
        )
        if model_id in seen_models:
            raise OrchestratorError(f"Duplicate vLLM modelId in config: {model_id}")
        seen_models.add(model_id)
        thinking_toggle = bool(model_raw.get("thinkingToggle", False))
        command_template = require_string(
            model_raw.get("commandTemplate", ""),
            f"providers.vllm.models[{index}].commandTemplate",
            allow_empty=True,
        )
        if (
            thinking_toggle
            and command_template
            and "{thinking_json}" not in command_template
        ):
            raise OrchestratorError(
                f"vLLM model {model_id} has thinkingToggle=true but its "
                "commandTemplate does not contain {thinking_json}"
            )
        models.append(
            VllmModelConfig(
                model_id=model_id,
                thinking_toggle=thinking_toggle,
                command_template=command_template,
                max_workers=optional_int(
                    model_raw.get("maxWorkers"),
                    f"providers.vllm.models[{index}].maxWorkers",
                    minimum=1,
                ),
            )
        )

    return OrchestratorConfig(
        version=version,
        runner=runner,
        vllm=VllmProviderConfig(
            enabled=bool(vllm_raw.get("enabled", False)),
            ssh=ssh,
            server=server,
            models=models,
        ),
        commercial_providers=commercial_providers,
    )


def override_runner_runs(config: OrchestratorConfig, runs: str) -> OrchestratorConfig:
    return replace(config, runner=replace(config.runner, runs=runs))


def model_by_id(config: OrchestratorConfig, model_id: str) -> VllmModelConfig:
    for model in config.vllm.models:
        if model.model_id == model_id:
            return model
    raise OrchestratorError(f"Unknown vLLM model in queue: {model_id}")


def commercial_provider_by_id(
    config: OrchestratorConfig,
    provider_id: str,
) -> CommercialProviderConfig:
    provider = config.commercial_providers.get(provider_id)
    if provider is None:
        raise OrchestratorError(f"Unknown provider in queue: {provider_id}")
    return provider


def commercial_model_by_id(
    provider: CommercialProviderConfig,
    model_id: str,
) -> CommercialModelConfig:
    for model in provider.models:
        if model.model_id == model_id:
            return model
    raise OrchestratorError(
        f"Unknown model in queue for provider {provider.provider_id}: {model_id}"
    )


def commercial_variant_enables_thinking(variant: str) -> bool:
    return variant != "none"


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
            f"Commercial queue item {item.provider}/{item.model_id} is missing an OpenCode variant"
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
            f"Commercial queue item {item.provider}/{item.model_id} must define maxWorkers"
        )
