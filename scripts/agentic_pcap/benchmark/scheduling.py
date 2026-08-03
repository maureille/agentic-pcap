"""PCAP-aware scheduling and utilization metrics."""

from __future__ import annotations

import concurrent.futures
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..results import INVESTIGATION_PHASE_FIELDS, numeric_value
from .execution import (
    _run_one_in_exclusive_workspace,
    error_metadata_for_task,
    run_one_with_workspace_lease,
)
from .locks import PcapWorkspaceLease, try_acquire_pcap_workspace
from .models import (
    SCHEDULER_POLL_SECONDS,
    SCHEDULER_STATUS_INTERVAL_SECONDS,
    WORKSPACE_LOCK_ROOT,
    BenchmarkInterrupted,
    BenchmarkTask,
    MatrixConfig,
)
from .process import SHUTDOWN_REQUESTED, emit_json, request_shutdown


@dataclass
class SchedulerMetrics:
    max_workers: int
    distinct_workspace_count: int
    task_count: int
    started_at: float
    last_observed_at: float
    active_count: int = 0
    pending_task_count: int = 0
    lock_blocked_workspace_count: int = 0
    active_investigation_seconds: float = 0.0
    idle_worker_seconds: float = 0.0
    idle_worker_seconds_with_pending_work: float = 0.0
    workspace_lock_blocked_seconds: float = 0.0
    total_workspace_lock_wait_seconds: float = 0.0
    workspace_lock_poll_count: int = 0
    max_active_investigation_count: int = 0
    max_workspace_lock_blocked_count: int = 0

    @classmethod
    def create(
        cls,
        *,
        max_workers: int,
        distinct_workspace_count: int,
        task_count: int,
    ) -> SchedulerMetrics:
        now = time.monotonic()
        return cls(
            max_workers=max_workers,
            distinct_workspace_count=distinct_workspace_count,
            task_count=task_count,
            started_at=now,
            last_observed_at=now,
            pending_task_count=task_count,
        )

    def observe(
        self,
        *,
        active_count: int,
        pending_task_count: int,
        lock_blocked_workspace_count: int,
    ) -> None:
        now = time.monotonic()
        elapsed = max(0.0, now - self.last_observed_at)
        idle_workers = max(0, self.max_workers - self.active_count)
        self.active_investigation_seconds += self.active_count * elapsed
        self.idle_worker_seconds += idle_workers * elapsed
        if self.pending_task_count:
            self.idle_worker_seconds_with_pending_work += idle_workers * elapsed
        self.workspace_lock_blocked_seconds += (
            self.lock_blocked_workspace_count * elapsed
        )
        self.last_observed_at = now
        self.active_count = active_count
        self.pending_task_count = pending_task_count
        self.lock_blocked_workspace_count = lock_blocked_workspace_count
        self.max_active_investigation_count = max(
            self.max_active_investigation_count,
            active_count,
        )
        self.max_workspace_lock_blocked_count = max(
            self.max_workspace_lock_blocked_count,
            lock_blocked_workspace_count,
        )

    def as_dict(self) -> dict[str, Any]:
        self.observe(
            active_count=self.active_count,
            pending_task_count=self.pending_task_count,
            lock_blocked_workspace_count=self.lock_blocked_workspace_count,
        )
        duration = max(0.0, self.last_observed_at - self.started_at)
        worker_capacity_seconds = duration * self.max_workers
        workspace_capacity_seconds = duration * self.distinct_workspace_count
        return {
            "schedulerMode": "pcap-aware",
            "configuredMaxWorkers": self.max_workers,
            "distinctPcapWorkspaceCount": self.distinct_workspace_count,
            "schedulerDurationSeconds": round(duration, 3),
            "maxActiveInvestigationCount": self.max_active_investigation_count,
            "averageActiveInvestigationCount": round(
                self.active_investigation_seconds / duration,
                6,
            )
            if duration
            else 0.0,
            "activeInvestigationSeconds": round(
                self.active_investigation_seconds,
                3,
            ),
            "workerCapacitySeconds": round(worker_capacity_seconds, 3),
            "workerUtilizationPercent": round(
                self.active_investigation_seconds / worker_capacity_seconds * 100,
                6,
            )
            if worker_capacity_seconds
            else 0.0,
            "pcapWorkspaceCapacitySeconds": round(workspace_capacity_seconds, 3),
            "pcapWorkspaceUtilizationPercent": round(
                self.active_investigation_seconds / workspace_capacity_seconds * 100,
                6,
            )
            if workspace_capacity_seconds
            else 0.0,
            "idleWorkerSeconds": round(self.idle_worker_seconds, 3),
            "idleWorkerSecondsWithPendingWork": round(
                self.idle_worker_seconds_with_pending_work,
                3,
            ),
            "workspaceLockBlockedSeconds": round(
                self.workspace_lock_blocked_seconds,
                3,
            ),
            "totalWorkspaceLockWaitSeconds": round(
                self.total_workspace_lock_wait_seconds,
                3,
            ),
            "workspaceLockPollCount": self.workspace_lock_poll_count,
            "maxWorkspaceLockBlockedCount": self.max_workspace_lock_blocked_count,
        }


def scheduler_status_payload(
    metrics: SchedulerMetrics,
    *,
    active_count: int,
    pending_task_count: int,
    lock_blocked_workspace_count: int,
) -> dict[str, Any]:
    metrics.observe(
        active_count=active_count,
        pending_task_count=pending_task_count,
        lock_blocked_workspace_count=lock_blocked_workspace_count,
    )
    return {
        **metrics.as_dict(),
        "activeInvestigations": active_count,
        "pendingTasks": pending_task_count,
        "idleWorkers": max(0, metrics.max_workers - active_count),
        "workspaceLockBlockedCount": lock_blocked_workspace_count,
    }


def run_tasks_pcap_aware(
    *,
    tasks: list[BenchmarkTask],
    config: MatrixConfig,
    max_continuations: int,
    max_workers: int,
    lock_root: Path = WORKSPACE_LOCK_ROOT,
    task_runner: Callable[[BenchmarkTask, float], dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], bool, dict[str, Any]]:
    """Run tasks without occupying worker threads while PCAP locks are unavailable."""
    if max_workers < 1:
        raise ValueError("--max-workers must be at least 1")

    tasks_by_run: dict[int, deque[BenchmarkTask]] = {}
    run_order: list[int] = []
    for task in tasks:
        if task.run_id not in tasks_by_run:
            tasks_by_run[task.run_id] = deque()
            run_order.append(task.run_id)
        tasks_by_run[task.run_id].append(task)

    metrics = SchedulerMetrics.create(
        max_workers=max_workers,
        distinct_workspace_count=len(tasks_by_run),
        task_count=len(tasks),
    )
    metadatas: list[dict[str, Any]] = []
    failed = False
    active_runs: set[int] = set()
    lock_wait_started: dict[int, float] = {}
    cursor = 0
    next_status_at = time.monotonic()

    def pending_count() -> int:
        return sum(len(queue) for queue in tasks_by_run.values())

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures: dict[
            concurrent.futures.Future[dict[str, Any]],
            tuple[BenchmarkTask, float],
        ] = {}
        while pending_count() or futures:
            if SHUTDOWN_REQUESTED.is_set():
                raise BenchmarkInterrupted("Benchmark shutdown requested by scheduler.")

            while pending_count() and len(futures) < max_workers:
                scheduled = False
                for offset in range(len(run_order)):
                    run_index = (cursor + offset) % len(run_order)
                    run_id = run_order[run_index]
                    queue_for_run = tasks_by_run[run_id]
                    if not queue_for_run or run_id in active_runs:
                        continue

                    lease: PcapWorkspaceLease | None = None
                    lock_wait_seconds = 0.0
                    if not config.dry_run:
                        metrics.workspace_lock_poll_count += 1
                        lease = try_acquire_pcap_workspace(run_id, lock_root=lock_root)
                        if lease is None:
                            lock_wait_started.setdefault(run_id, time.monotonic())
                            continue
                        lock_wait_seconds = time.monotonic() - lock_wait_started.pop(
                            run_id,
                            time.monotonic(),
                        )
                        metrics.total_workspace_lock_wait_seconds += lock_wait_seconds

                    task = queue_for_run.popleft()
                    active_runs.add(run_id)
                    cursor = (run_index + 1) % len(run_order)
                    try:
                        if lease is None:
                            if task_runner is None:
                                future = executor.submit(
                                    _run_one_in_exclusive_workspace,
                                    task,
                                    config,
                                    max_continuations,
                                    workspace_lock_wait_seconds=lock_wait_seconds,
                                )
                            else:
                                future = executor.submit(
                                    task_runner,
                                    task,
                                    lock_wait_seconds,
                                )
                        else:
                            if task_runner is None:
                                future = executor.submit(
                                    run_one_with_workspace_lease,
                                    task,
                                    config,
                                    max_continuations,
                                    lease,
                                    lock_wait_seconds,
                                )
                            else:

                                def run_with_lease(
                                    scheduled_task: BenchmarkTask = task,
                                    scheduled_lease: PcapWorkspaceLease = lease,
                                    scheduled_wait: float = lock_wait_seconds,
                                ) -> dict[str, Any]:
                                    try:
                                        return task_runner(
                                            scheduled_task,
                                            scheduled_wait,
                                        )
                                    finally:
                                        scheduled_lease.release()

                                future = executor.submit(run_with_lease)
                    except Exception:
                        active_runs.discard(run_id)
                        queue_for_run.appendleft(task)
                        if lease is not None:
                            lease.release()
                        raise
                    futures[future] = (task, lock_wait_seconds)
                    scheduled = True
                    break
                if not scheduled:
                    break

            current_pending_count = pending_count()
            blocked_runs = {
                run_id
                for run_id in lock_wait_started
                if tasks_by_run[run_id] and run_id not in active_runs
            }
            metrics.observe(
                active_count=len(futures),
                pending_task_count=current_pending_count,
                lock_blocked_workspace_count=len(blocked_runs),
            )
            now = time.monotonic()
            if now >= next_status_at:
                emit_json(
                    {
                        "schedulerStatus": scheduler_status_payload(
                            metrics,
                            active_count=len(futures),
                            pending_task_count=current_pending_count,
                            lock_blocked_workspace_count=len(blocked_runs),
                        )
                    }
                )
                next_status_at = now + SCHEDULER_STATUS_INTERVAL_SECONDS

            if not futures:
                time.sleep(SCHEDULER_POLL_SECONDS)
                continue

            done, _ = concurrent.futures.wait(
                futures,
                timeout=SCHEDULER_POLL_SECONDS,
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            for future in done:
                task, lock_wait_seconds = futures.pop(future)
                active_runs.discard(task.run_id)
                try:
                    metadata = future.result()
                except BenchmarkInterrupted:
                    request_shutdown()
                    raise
                except Exception as error:
                    failed = True
                    metadata = error_metadata_for_task(
                        task,
                        config,
                        error,
                        workspace_lock_wait_seconds=lock_wait_seconds,
                    )
                metadatas.append(metadata)
                failed = failed or (
                    not config.dry_run and metadata["scoreStatus"] == "NO CONCLUSION"
                )

    final_status = scheduler_status_payload(
        metrics,
        active_count=0,
        pending_task_count=0,
        lock_blocked_workspace_count=0,
    )
    emit_json({"schedulerStatus": final_status})
    return metadatas, failed, final_status


def sequential_scheduler_metrics(
    *,
    tasks: list[BenchmarkTask],
    metadatas: list[dict[str, Any]],
    batch_duration_seconds: float,
) -> dict[str, Any]:
    active_seconds = sum(
        sum(
            numeric_value(metadata.get(field)) or 0
            for field in INVESTIGATION_PHASE_FIELDS[1:4]
        )
        for metadata in metadatas
    )
    distinct_workspace_count = len({task.run_id for task in tasks})
    worker_capacity_seconds = max(0.0, batch_duration_seconds)
    workspace_capacity_seconds = worker_capacity_seconds * distinct_workspace_count
    return {
        "schedulerMode": "sequential",
        "configuredMaxWorkers": 1,
        "distinctPcapWorkspaceCount": distinct_workspace_count,
        "schedulerDurationSeconds": round(batch_duration_seconds, 3),
        "maxActiveInvestigationCount": 1 if metadatas else 0,
        "averageActiveInvestigationCount": round(
            active_seconds / batch_duration_seconds,
            6,
        )
        if batch_duration_seconds
        else 0.0,
        "activeInvestigationSeconds": round(active_seconds, 3),
        "workerCapacitySeconds": round(worker_capacity_seconds, 3),
        "workerUtilizationPercent": round(
            active_seconds / worker_capacity_seconds * 100,
            6,
        )
        if worker_capacity_seconds
        else 0.0,
        "pcapWorkspaceCapacitySeconds": round(workspace_capacity_seconds, 3),
        "pcapWorkspaceUtilizationPercent": round(
            active_seconds / workspace_capacity_seconds * 100,
            6,
        )
        if workspace_capacity_seconds
        else 0.0,
        "idleWorkerSeconds": round(
            max(0.0, worker_capacity_seconds - active_seconds), 3
        ),
        "idleWorkerSecondsWithPendingWork": 0.0,
        "workspaceLockBlockedSeconds": 0.0,
        "workspaceLockPollCount": 0,
        "maxWorkspaceLockBlockedCount": 0,
    }
