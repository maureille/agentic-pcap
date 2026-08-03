"""Remote vLLM process management."""

from __future__ import annotations

import os
import queue
import shlex
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from ..paths import PROJECT_ROOT
from .models import (
    OrchestratorError,
    RemoteVllmHandle,
    ServerConfig,
    SshConfig,
    SshConnection,
    VllmServerIdentity,
)

REMOTE_PID_PREFIX = "__BENCHMARK_VLLM_PID__="
REMOTE_VLLM_ERROR_TAIL_LINES = 40
REMOTE_VLLM_ERROR_TAIL_CHARS = 12_000
ACTIVE_RUNNER_LOCK = threading.Lock()
ACTIVE_RUNNER_PROCESSES: set[subprocess.Popen[str]] = set()


def resolve_ssh_connection(
    config: SshConfig, env: dict[str, str] | None = None
) -> SshConnection:
    source = os.environ if env is None else env
    host = source.get(config.host_env, "").strip()
    user = source.get(config.user_env, "").strip()
    if not host:
        raise OrchestratorError(
            f"Missing required environment variable: {config.host_env}"
        )
    if not user:
        raise OrchestratorError(
            f"Missing required environment variable: {config.user_env}"
        )
    port_value = source.get(config.port_env, "").strip()
    if port_value:
        try:
            port = int(port_value)
        except ValueError as error:
            raise OrchestratorError(
                f"{config.port_env} must be an integer SSH port"
            ) from error
    else:
        port = config.default_port
    password = source.get(config.password_env)
    return SshConnection(
        host=host,
        user=user,
        port=port,
        password=password if password else None,
        strict_host_key_checking=config.strict_host_key_checking,
    )


def build_ssh_base_command(ssh: SshConnection) -> tuple[list[str], dict[str, str]]:
    env = os.environ.copy()
    command: list[str] = []
    if ssh.password:
        if shutil.which("sshpass") is None:
            raise OrchestratorError(
                "BENCHMARK_VLLM_SSH_PASSWORD is set, but sshpass is not installed"
            )
        env["SSHPASS"] = ssh.password
        command.extend(["sshpass", "-e"])
    command.extend(
        [
            "ssh",
            "-p",
            str(ssh.port),
            "-o",
            "ServerAliveInterval=30",
            "-o",
            "ServerAliveCountMax=3",
        ]
    )
    if ssh.password:
        command.extend(
            [
                "-o",
                "UserKnownHostsFile=/tmp/benchmark_known_hosts",
                "-o",
                "PreferredAuthentications=password",
                "-o",
                "PubkeyAuthentication=no",
            ]
        )
    if ssh.strict_host_key_checking:
        command.extend(["-o", f"StrictHostKeyChecking={ssh.strict_host_key_checking}"])
    return command, env


def ssh_destination(ssh: SshConnection) -> str:
    return f"{ssh.user}@{ssh.host}"


def build_remote_vllm_command(
    ssh: SshConnection,
    *,
    rendered_vllm_command: str,
    remote_working_directory: str,
) -> tuple[list[str], dict[str, str]]:
    base, env = build_ssh_base_command(ssh)
    body = rendered_vllm_command
    if remote_working_directory.strip():
        body = f"cd {shlex.quote(remote_working_directory.strip())}\n{body}"
    script = "\n".join(
        [
            "set -e",
            f"setsid bash -lc {shlex.quote(body)} &",
            "pid=$!",
            f"echo {shlex.quote(REMOTE_PID_PREFIX)}$pid",
            "wait $pid",
        ]
    )
    command = base + [ssh_destination(ssh), "bash", "-lc", shlex.quote(script)]
    return command, env


def build_remote_kill_command(
    ssh: SshConnection,
    *,
    remote_pgid: int,
    sig: str,
) -> tuple[list[str], dict[str, str]]:
    base, env = build_ssh_base_command(ssh)
    script = (
        f"kill -{shlex.quote(sig)} -{remote_pgid} 2>/dev/null "
        f"|| kill -{shlex.quote(sig)} {remote_pgid} 2>/dev/null || true"
    )
    return base + [ssh_destination(ssh), "bash", "-lc", shlex.quote(script)], env


def copy_stream_to_log(stream: Any, log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log_file:
        for line in stream:
            log_file.write(line)
            log_file.flush()


def read_remote_vllm_output(
    process: subprocess.Popen[str],
    line_queue: queue.Queue[str],
    log_path: Path,
) -> None:
    if process.stdout is None:
        return
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log_file:
        for line in process.stdout:
            log_file.write(line)
            log_file.flush()
            try:
                line_queue.put_nowait(line)
            except queue.Full:
                pass


def read_text_tail(path: Path, *, max_lines: int, max_chars: int) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""
    text = text.rstrip()
    if not text:
        return ""
    lines = text.splitlines()
    if len(lines) > max_lines:
        text = "\n".join(lines[-max_lines:])
    if len(text) > max_chars:
        text = text[-max_chars:].lstrip()
    return text


def format_remote_vllm_startup_exit_error(
    *,
    returncode: int | None,
    log_path: Path,
) -> str:
    message = f"vLLM SSH command exited before startup with code {returncode}"
    output_tail = read_text_tail(
        log_path,
        max_lines=REMOTE_VLLM_ERROR_TAIL_LINES,
        max_chars=REMOTE_VLLM_ERROR_TAIL_CHARS,
    )
    if not output_tail:
        return f"{message}. No SSH/vLLM output was captured. See {log_path}"
    return f"{message}. Recent combined SSH/vLLM output from {log_path}:\n{output_tail}"


def stop_local_process(
    process: subprocess.Popen[str], *, grace_seconds: float = 5.0
) -> None:
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGINT)
    except ProcessLookupError:
        return
    except OSError:
        process.terminate()
    deadline = time.time() + grace_seconds
    while time.time() < deadline:
        if process.poll() is not None:
            return
        time.sleep(0.2)
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        except OSError:
            process.terminate()
    deadline = time.time() + 2.0
    while time.time() < deadline:
        if process.poll() is not None:
            return
        time.sleep(0.2)
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        except OSError:
            process.kill()


def register_active_runner_process(process: subprocess.Popen[str]) -> None:
    with ACTIVE_RUNNER_LOCK:
        ACTIVE_RUNNER_PROCESSES.add(process)


def unregister_active_runner_process(process: subprocess.Popen[str]) -> None:
    with ACTIVE_RUNNER_LOCK:
        ACTIVE_RUNNER_PROCESSES.discard(process)


def stop_active_runner_processes(*, grace_seconds: float = 5.0) -> None:
    with ACTIVE_RUNNER_LOCK:
        processes = list(ACTIVE_RUNNER_PROCESSES)
    for process in processes:
        stop_local_process(process, grace_seconds=grace_seconds)


def start_remote_vllm_server(
    *,
    identity: VllmServerIdentity,
    ssh: SshConnection,
    rendered_vllm_command: str,
    server: ServerConfig,
    log_path: Path,
) -> RemoteVllmHandle:
    command, env = build_remote_vllm_command(
        ssh,
        rendered_vllm_command=rendered_vllm_command,
        remote_working_directory=server.remote_working_directory,
    )
    line_queue: queue.Queue[str] = queue.Queue(maxsize=1000)
    process = subprocess.Popen(
        command,
        cwd=PROJECT_ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=1,
        start_new_session=True,
    )
    output_thread = threading.Thread(
        target=read_remote_vllm_output,
        args=(process, line_queue, log_path),
        daemon=True,
    )
    output_thread.start()
    handle = RemoteVllmHandle(
        identity=identity,
        process=process,
        line_queue=line_queue,
        log_path=log_path,
        ssh=ssh,
    )
    try:
        deadline = time.time() + server.startup_timeout_seconds
        while time.time() < deadline:
            if process.poll() is not None:
                output_thread.join(timeout=1)
                raise OrchestratorError(
                    format_remote_vllm_startup_exit_error(
                        returncode=process.returncode,
                        log_path=log_path,
                    )
                )
            try:
                line = line_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if line.startswith(REMOTE_PID_PREFIX):
                pid_value = line.removeprefix(REMOTE_PID_PREFIX).strip()
                if pid_value.isdigit():
                    handle.remote_pgid = int(pid_value)
            if server.startup_pattern in line:
                if handle.remote_pgid is None:
                    raise OrchestratorError(
                        "vLLM startup completed before remote PID was captured"
                    )
                return handle
        raise OrchestratorError(
            "Timed out waiting for vLLM startup pattern: "
            f"{server.startup_pattern!r}. See {log_path}"
        )
    except Exception:
        stop_remote_vllm_server(handle, grace_seconds=server.shutdown_grace_seconds)
        raise


def stop_remote_vllm_server(handle: RemoteVllmHandle, *, grace_seconds: int) -> None:
    if handle.remote_pgid is not None:
        for sig, wait_seconds in [("INT", grace_seconds), ("TERM", 5), ("KILL", 0)]:
            if handle.process.poll() is not None:
                break
            command, env = build_remote_kill_command(
                handle.ssh,
                remote_pgid=handle.remote_pgid,
                sig=sig,
            )
            subprocess.run(
                command,
                cwd=PROJECT_ROOT,
                env=env,
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            deadline = time.time() + wait_seconds
            while time.time() < deadline:
                if handle.process.poll() is not None:
                    break
                time.sleep(0.2)
    stop_local_process(handle.process, grace_seconds=2.0)


__all__ = [
    "ACTIVE_RUNNER_LOCK",
    "ACTIVE_RUNNER_PROCESSES",
    "REMOTE_PID_PREFIX",
    "REMOTE_VLLM_ERROR_TAIL_CHARS",
    "REMOTE_VLLM_ERROR_TAIL_LINES",
    "RemoteVllmHandle",
    "SshConnection",
    "VllmServerIdentity",
    "build_remote_kill_command",
    "build_remote_vllm_command",
    "build_ssh_base_command",
    "copy_stream_to_log",
    "format_remote_vllm_startup_exit_error",
    "read_remote_vllm_output",
    "read_text_tail",
    "register_active_runner_process",
    "resolve_ssh_connection",
    "ssh_destination",
    "start_remote_vllm_server",
    "stop_active_runner_processes",
    "stop_local_process",
    "stop_remote_vllm_server",
    "unregister_active_runner_process",
]
