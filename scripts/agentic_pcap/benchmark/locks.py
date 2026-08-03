"""File-lock coordination for benchmark workspaces and shared summaries."""

from __future__ import annotations

import fcntl
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from .models import (
    BenchmarkInterrupted,
    SCHEDULER_POLL_SECONDS,
    SUMMARY_OUTPUT_LOCK_PATH,
    WORKSPACE_LOCK_ROOT,
)
from .process import SHUTDOWN_REQUESTED


@dataclass
class PcapWorkspaceLease:
    run_id: int
    lock_file: TextIO

    def release(self) -> None:
        if self.lock_file.closed:
            return
        try:
            fcntl.flock(self.lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            self.lock_file.close()


@contextmanager
def exclusive_pcap_workspace(
    run_id: int,
    *,
    lock_root: Path = WORKSPACE_LOCK_ROOT,
) -> Any:
    """Serialize all live investigations that can inspect one PCAP workspace."""
    lease: PcapWorkspaceLease | None = None
    while lease is None:
        if SHUTDOWN_REQUESTED.is_set():
            raise BenchmarkInterrupted(
                "Benchmark shutdown requested while waiting for a PCAP workspace."
            )
        lease = try_acquire_pcap_workspace(run_id, lock_root=lock_root)
        if lease is None:
            time.sleep(SCHEDULER_POLL_SECONDS)
    try:
        yield
    finally:
        lease.release()


def try_acquire_pcap_workspace(
    run_id: int,
    *,
    lock_root: Path = WORKSPACE_LOCK_ROOT,
) -> PcapWorkspaceLease | None:
    """Acquire one PCAP workspace without blocking a matrix worker."""
    lock_root.mkdir(parents=True, exist_ok=True)
    lock_path = lock_root / f"pcap-env-{run_id}.lock"
    lock_file = lock_path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return None
    except Exception:
        lock_file.close()
        raise
    return PcapWorkspaceLease(run_id=run_id, lock_file=lock_file)


@contextmanager
def exclusive_summary_outputs(
    lock_path: Path = SUMMARY_OUTPUT_LOCK_PATH,
) -> Any:
    """Serialize shared summary CSV and dashboard writes across matrix runners."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
