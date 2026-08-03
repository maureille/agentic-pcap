"""Pure aggregation functions for benchmark result rows."""

from __future__ import annotations

from collections import defaultdict
from statistics import mean

from .formatting import number, numeric, pct


def average(values: list[float]) -> float | None:
    return mean(values) if values else None


def status_summary(items: list[dict[str, str]]) -> dict[str, str]:
    total = len(items)
    success = sum(1 for item in items if item.get("scoreStatus") == "SUCCESS")
    not_detected = sum(
        1 for item in items if item.get("scoreStatus") == "NOT DETECTED"
    )
    wrong = sum(1 for item in items if item.get("scoreStatus") == "WRONG")
    no_conclusion = sum(
        1 for item in items if item.get("scoreStatus") == "NO CONCLUSION"
    )
    return {
        "successCount": str(success),
        "successRate": pct(success, total),
        "notDetectedCount": str(not_detected),
        "notDetectedRate": pct(not_detected, total),
        "wrongCount": str(wrong),
        "wrongRate": pct(wrong, total),
        "noConclusionCount": str(no_conclusion),
        "noConclusionRate": pct(no_conclusion, total),
    }


def attack_average_rows(
    investigations: list[dict[str, str]],
) -> list[dict[str, str]]:
    groups: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for row in investigations:
        groups[(row["runId"], row["expectedAttack"])].append(row)

    rows: list[dict[str, str]] = []
    for (run_id, expected_attack), items in sorted(groups.items()):
        statuses = status_summary(items)
        requests = [
            value
            for item in items
            if (value := numeric(item.get("modelCallCount"))) is not None
        ]
        durations = [
            value
            for item in items
            if (value := numeric(item.get("durationSeconds"))) is not None
        ]
        estimates = [
            value
            for item in items
            if (value := numeric(item.get("estimatedProcessingSeconds"))) is not None
        ]
        rows.append(
            {
                "runId": run_id,
                "expectedAttack": expected_attack,
                "investigationCount": str(len(items)),
                "detectedCount": statuses["successCount"],
                "notDetectedCount": statuses["notDetectedCount"],
                "wrongCount": statuses["wrongCount"],
                "noConclusionCount": statuses["noConclusionCount"],
                "successCount": statuses["successCount"],
                "successRate": statuses["successRate"],
                "averageModelRequests": number(average(requests), 6),
                "averageTaskDurationSeconds": number(average(durations), 6),
                "averageEstimatedProcessingSeconds": number(average(estimates), 6),
            }
        )
    return rows


def variant_mode_average_rows(
    investigations: list[dict[str, str]],
) -> list[dict[str, str]]:
    groups: dict[tuple[str, str, str, str, str], list[dict[str, str]]] = (
        defaultdict(list)
    )
    for row in investigations:
        key = (
            row["provider"],
            row["model"],
            row["modelRef"],
            row["promptVariant"],
            row["reasoningMode"],
        )
        groups[key].append(row)

    rows: list[dict[str, str]] = []
    for (
        provider,
        model,
        model_ref,
        prompt_variant,
        reasoning_mode,
    ), items in sorted(groups.items()):
        requests = [
            value
            for item in items
            if (value := numeric(item.get("modelCallCount"))) is not None
        ]
        durations = [
            value
            for item in items
            if (value := numeric(item.get("durationSeconds"))) is not None
        ]
        estimates = [
            value
            for item in items
            if (value := numeric(item.get("estimatedProcessingSeconds"))) is not None
        ]
        rows.append(
            {
                "provider": provider,
                "model": model,
                "modelRef": model_ref,
                "promptVariant": prompt_variant,
                "reasoningMode": reasoning_mode,
                "investigationCount": str(len(items)),
                **status_summary(items),
                "totalModelCallCount": str(int(sum(requests))),
                "averageModelRequests": number(average(requests), 6),
                "averageTaskDurationSeconds": number(average(durations), 6),
                "averageEstimatedProcessingSeconds": number(average(estimates), 6),
            }
        )
    return rows


def aggregate_metrics(
    items: list[dict[str, str]],
) -> dict[str, float | int]:
    successes = sum(1 for item in items if item.get("scoreStatus") == "SUCCESS")
    requests = [
        value
        for item in items
        if (value := numeric(item.get("modelCallCount"))) is not None
    ]
    estimates = [
        value
        for item in items
        if (value := numeric(item.get("estimatedProcessingSeconds"))) is not None
    ]
    return {
        "count": len(items),
        "successes": successes,
        "successRate": successes / len(items) * 100 if items else 0.0,
        "totalRequests": sum(requests),
        "averageRequests": mean(requests) if requests else 0.0,
        "averageEstimatedSeconds": mean(estimates) if estimates else 0.0,
    }


def thinking_mode_tables(
    investigations: list[dict[str, str]],
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    model_groups: dict[tuple[str, str, str], list[dict[str, str]]] = defaultdict(
        list
    )
    for row in investigations:
        model_groups[(row["provider"], row["model"], row["modelRef"])].append(row)

    comparison_rows: list[dict[str, str]] = []
    single_mode_rows: list[dict[str, str]] = []
    for (provider, model, model_ref), rows in sorted(model_groups.items()):
        modes = sorted(
            {row["reasoningMode"] for row in rows if row.get("reasoningMode")}
        )
        by_mode = {
            mode: [row for row in rows if row.get("reasoningMode") == mode]
            for mode in modes
        }
        if {"no_thinking", "thinking"}.issubset(set(modes)):
            no_thinking = aggregate_metrics(by_mode["no_thinking"])
            thinking = aggregate_metrics(by_mode["thinking"])
            comparison_rows.append(
                {
                    "provider": provider,
                    "model": model,
                    "modelRef": model_ref,
                    "noThinkingInvestigationCount": str(no_thinking["count"]),
                    "thinkingInvestigationCount": str(thinking["count"]),
                    "noThinkingSuccessRate": f"{no_thinking['successRate']:.1f}%",
                    "thinkingSuccessRate": f"{thinking['successRate']:.1f}%",
                    "successRateDelta": (
                        f"{thinking['successRate'] - no_thinking['successRate']:.1f} pp"
                    ),
                    "noThinkingAverageRequests": number(
                        no_thinking["averageRequests"],
                        6,
                    ),
                    "thinkingAverageRequests": number(
                        thinking["averageRequests"],
                        6,
                    ),
                    "requestDelta": number(
                        thinking["averageRequests"] - no_thinking["averageRequests"],
                        6,
                    ),
                    "noThinkingAverageEstimatedSeconds": number(
                        no_thinking["averageEstimatedSeconds"],
                        6,
                    ),
                    "thinkingAverageEstimatedSeconds": number(
                        thinking["averageEstimatedSeconds"],
                        6,
                    ),
                    "estimatedSecondsDelta": number(
                        thinking["averageEstimatedSeconds"]
                        - no_thinking["averageEstimatedSeconds"],
                        6,
                    ),
                }
            )
        else:
            metrics = aggregate_metrics(rows)
            single_mode_rows.append(
                {
                    "provider": provider,
                    "model": model,
                    "modelRef": model_ref,
                    "availableReasoningModes": ",".join(modes),
                    "investigationCount": str(metrics["count"]),
                    **status_summary(rows),
                    "totalModelCallCount": str(int(metrics["totalRequests"])),
                    "averageModelRequests": number(
                        metrics["averageRequests"],
                        6,
                    ),
                    "averageEstimatedProcessingSeconds": number(
                        metrics["averageEstimatedSeconds"],
                        6,
                    ),
                    "note": (
                        "No thinking toggle comparison available for this model."
                    ),
                }
            )
    return comparison_rows, single_mode_rows


def aggregate_rows(
    investigations: list[dict[str, str]],
    group_fields: list[str],
) -> list[dict[str, str]]:
    groups: dict[tuple[str, ...], list[dict[str, str]]] = defaultdict(list)
    for row in investigations:
        groups[tuple(row.get(field, "") for field in group_fields)].append(row)

    rows: list[dict[str, str]] = []
    for key, items in sorted(groups.items()):
        requests = [
            value
            for item in items
            if (value := numeric(item.get("modelCallCount"))) is not None
        ]
        durations = [
            value
            for item in items
            if (value := numeric(item.get("durationSeconds"))) is not None
        ]
        estimates = [
            value
            for item in items
            if (value := numeric(item.get("estimatedProcessingSeconds"))) is not None
        ]
        row = {field: value for field, value in zip(group_fields, key)}
        row.update(
            {
                "investigationCount": str(len(items)),
                **status_summary(items),
                "totalModelCallCount": str(int(sum(requests))),
                "averageModelRequests": number(average(requests), 6),
                "averageTaskDurationSeconds": number(average(durations), 6),
                "averageEstimatedProcessingSeconds": number(average(estimates), 6),
            }
        )
        rows.append(row)
    return rows


def model_rows(
    investigations: list[dict[str, str]],
    batches: list[dict[str, str]],
) -> list[dict[str, str]]:
    rows = aggregate_rows(investigations, ["provider", "model", "modelRef"])
    batch_groups: dict[str, list[dict[str, str]]] = defaultdict(list)
    for batch in batches:
        batch_groups[batch.get("modelRef", "")].append(batch)
    for row in rows:
        batches_for_model = batch_groups.get(row.get("modelRef", ""), [])
        batch_request_total = sum(
            numeric(batch.get("totalModelCallCount")) or 0
            for batch in batches_for_model
        )
        row["batchCount"] = str(len(batches_for_model))
        row["batchDurationSeconds"] = number(
            sum(
                numeric(batch.get("batchDurationSeconds")) or 0
                for batch in batches_for_model
            ),
            6,
        )
        if batches_for_model:
            row["totalModelCallCount"] = str(int(batch_request_total))
            investigation_count = numeric(row.get("investigationCount")) or 0
            row["averageModelRequests"] = number(
                (
                    batch_request_total / investigation_count
                    if investigation_count
                    else None
                ),
                6,
            )
        row["averageSecondsPerModelRequest"] = number(
            (
                sum(
                    numeric(batch.get("batchDurationSeconds")) or 0
                    for batch in batches_for_model
                )
                / batch_request_total
            )
            if batch_request_total
            else None,
            6,
        )
    return sorted(
        rows,
        key=lambda item: (
            (
                -numeric(item.get("successRate").rstrip("%"))
                if item.get("successRate")
                else 0
            ),
            item.get("modelRef", ""),
        ),
    )
