"""Data models shared by orchestration components."""

from __future__ import annotations

import queue
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any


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


@dataclass(frozen=True)
class SshConnection:
    host: str
    user: str
    port: int
    password: str | None
    strict_host_key_checking: str | None


@dataclass(frozen=True)
class VllmServerIdentity:
    model_id: str
    thinking_enabled: bool
    host: str
    user: str
    ssh_port: int


@dataclass
class RemoteVllmHandle:
    identity: VllmServerIdentity
    process: subprocess.Popen[str]
    line_queue: queue.Queue[str]
    log_path: Path
    ssh: SshConnection
    remote_pgid: int | None = None


__all__ = [
    "CommercialModelConfig",
    "CommercialProviderConfig",
    "OrchestratorConfig",
    "OrchestratorError",
    "QueueItem",
    "RemoteVllmHandle",
    "RepairCandidate",
    "RunnerConfig",
    "RunnerProgress",
    "ServerConfig",
    "SshConfig",
    "SshConnection",
    "VllmModelConfig",
    "VllmProviderConfig",
    "VllmServerIdentity",
]
