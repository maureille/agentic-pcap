"""Orchestrator configuration loading and validation."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from ..paths import PROJECT_ROOT
from .models import (
    CommercialModelConfig,
    CommercialProviderConfig,
    OrchestratorConfig,
    OrchestratorError,
    RunnerConfig,
    ServerConfig,
    SshConfig,
    VllmModelConfig,
    VllmProviderConfig,
)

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


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "PROMPT_VARIANT_ALIASES",
    "VARIANTS",
    "VLLM_ONLY_MODEL_KEYS",
    "VLLM_ONLY_PROVIDER_KEYS",
    "commercial_model_by_id",
    "commercial_provider_by_id",
    "commercial_variant_enables_thinking",
    "load_config",
    "load_json",
    "model_by_id",
    "normalize_prompt_variants",
    "optional_int",
    "ordered_unique",
    "override_runner_runs",
    "require_int",
    "require_mapping",
    "require_positive_number",
    "require_string",
    "require_string_list",
]
