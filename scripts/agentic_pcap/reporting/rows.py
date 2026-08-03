"""Construction of normalized batch and investigation CSV rows."""

from __future__ import annotations

from typing import Any

from . import config
from .artifacts import run_id_value
from .formatting import csv_value, number, numeric
from .tokens import empty_token_summary, token_counts_from_export


def batch_row(
    metadata: dict[str, Any],
    token_summary: dict[str, int] | None = None,
    status: dict[str, str] | None = None,
) -> dict[str, str]:
    from .aggregates import status_summary

    run_ids = metadata.get("runIds")
    if not isinstance(run_ids, list):
        run_ids = []
    token_summary = token_summary or empty_token_summary()
    status = status or status_summary([])
    tokenized_count = token_summary.get("tokenizedInvestigationCount", 0)
    open_code_costed_count = token_summary.get(
        "openCodeCostedInvestigationCount",
        0,
    )
    open_code_cost = token_summary.get("openCodeCostUsdMicros", 0) / 1_000_000

    def avg_token(field: str) -> str:
        return (
            number(token_summary.get(field, 0) / tokenized_count, 6)
            if tokenized_count
            else ""
        )

    reasoning_share = (
        token_summary.get("reasoning", 0)
        / (token_summary.get("output", 0) + token_summary.get("reasoning", 0))
        * 100
        if token_summary.get("output", 0) or token_summary.get("reasoning", 0)
        else None
    )

    return {
        "timestamp": csv_value(metadata.get("batchTimestamp")),
        "provider": csv_value(metadata.get("providerId")),
        "model": csv_value(metadata.get("modelId")),
        "modelRef": csv_value(metadata.get("modelRef")),
        "modelOutputDirectory": csv_value(metadata.get("modelOutputDirectory")),
        "batchDirectory": csv_value(metadata.get("batchDirectory")),
        "promptVariants": csv_value(metadata.get("promptVariants")),
        "reasoningModes": csv_value(metadata.get("reasoningModes")),
        "opencodeVariant": csv_value(metadata.get("opencodeVariant")),
        "opencodeThinking": csv_value(metadata.get("opencodeThinking")),
        "runCount": csv_value(len(run_ids)),
        "taskCount": csv_value(metadata.get("taskCount")),
        "completedInvestigationCount": csv_value(
            metadata.get("completedInvestigationCount")
        ),
        "concludedInvestigationCount": csv_value(
            metadata.get("concludedInvestigationCount")
        ),
        "schedulerMode": csv_value(metadata.get("schedulerMode")),
        "configuredMaxWorkers": csv_value(metadata.get("configuredMaxWorkers")),
        "distinctPcapWorkspaceCount": csv_value(
            metadata.get("distinctPcapWorkspaceCount")
        ),
        "maxActiveInvestigationCount": csv_value(
            metadata.get("maxActiveInvestigationCount")
        ),
        "averageActiveInvestigationCount": number(
            metadata.get("averageActiveInvestigationCount"),
            6,
        ),
        "workerUtilizationPercent": number(
            metadata.get("workerUtilizationPercent"),
            6,
        ),
        "pcapWorkspaceUtilizationPercent": number(
            metadata.get("pcapWorkspaceUtilizationPercent"),
            6,
        ),
        "idleWorkerSecondsWithPendingWork": number(
            metadata.get("idleWorkerSecondsWithPendingWork")
        ),
        "workspaceLockBlockedSeconds": number(
            metadata.get("workspaceLockBlockedSeconds")
        ),
        "totalWorkspaceLockWaitSeconds": number(
            metadata.get("totalWorkspaceLockWaitSeconds")
        ),
        "totalWorkspacePreparationSeconds": number(
            metadata.get("totalWorkspacePreparationSeconds")
        ),
        "totalOpenCodeSessionSeconds": number(
            metadata.get("totalOpenCodeSessionSeconds")
        ),
        "totalPostprocessingSeconds": number(
            metadata.get("totalPostprocessingSeconds")
        ),
        "totalModelStepSeconds": number(metadata.get("totalModelStepSeconds")),
        "totalToolExecutionSeconds": number(
            metadata.get("totalToolExecutionSeconds")
        ),
        **status,
        "rawBatchDurationSeconds": number(metadata.get("rawBatchDurationSeconds")),
        "batchDurationAdjustmentSeconds": number(
            metadata.get("batchDurationAdjustmentSeconds")
        ),
        "batchDurationAdjustmentReason": csv_value(
            metadata.get("batchDurationAdjustmentReason")
        ),
        "batchDurationSeconds": number(metadata.get("batchDurationSeconds")),
        "rawTotalModelCallCount": csv_value(
            metadata.get("rawTotalModelCallCount")
        ),
        "batchModelCallAdjustment": csv_value(
            metadata.get("batchModelCallAdjustment")
        ),
        "batchModelCallAdjustmentReason": csv_value(
            metadata.get("batchModelCallAdjustmentReason")
        ),
        "totalModelCallCount": csv_value(metadata.get("totalModelCallCount")),
        "totalToolCallCount": csv_value(metadata.get("totalToolCallCount")),
        "averageSecondsPerModelRequest": number(
            metadata.get("averageSecondsPerModelRequest"),
            6,
        ),
        "averageRequestsPerInvestigation": number(
            metadata.get("averageRequestsPerInvestigation"),
            6,
        ),
        "estimatedSecondsPerInvestigation": number(
            metadata.get("estimatedSecondsPerInvestigation"),
            6,
        ),
        "tokenizedInvestigationCount": csv_value(tokenized_count),
        "totalInputTokens": csv_value(token_summary.get("input", 0)),
        "totalOutputTokens": csv_value(token_summary.get("output", 0)),
        "totalReasoningTokens": csv_value(token_summary.get("reasoning", 0)),
        "totalCacheReadTokens": csv_value(token_summary.get("cacheRead", 0)),
        "totalProviderCacheReadTokens": csv_value(
            token_summary.get("providerCacheRead", 0)
        ),
        "totalCacheWriteTokens": csv_value(token_summary.get("cacheWrite", 0)),
        "totalTokens": csv_value(token_summary.get("total", 0)),
        "totalOpenCodeCostUsd": (
            number(open_code_cost, 12) if open_code_costed_count else ""
        ),
        "averageOpenCodeCostPerInvestigation": (
            number(
                open_code_cost / open_code_costed_count,
                12,
            )
            if open_code_costed_count
            else ""
        ),
        "averageInputTokensPerInvestigation": avg_token("input"),
        "averageOutputTokensPerInvestigation": avg_token("output"),
        "averageReasoningTokensPerInvestigation": avg_token("reasoning"),
        "averageCacheReadTokensPerInvestigation": avg_token("cacheRead"),
        "averageProviderCacheReadTokensPerInvestigation": avg_token(
            "providerCacheRead"
        ),
        "averageCacheWriteTokensPerInvestigation": avg_token("cacheWrite"),
        "averageTokensPerInvestigation": avg_token("total"),
        "averageReasoningTokenShare": number(reasoning_share, 6),
    }


def predicted_attack_label(final_answer: str, score_status: str) -> str:
    if final_answer == "No attack detected" or score_status == "NOT DETECTED":
        return "No attack detected"
    if final_answer.startswith("Attack ") and final_answer.endswith(" detected"):
        return final_answer.removesuffix(" detected")
    if score_status == "NO CONCLUSION":
        return "No conclusion"
    return final_answer or "No conclusion"


def investigation_row(
    metadata: dict[str, Any],
    batch_seconds_per_request: float | None,
) -> dict[str, str]:
    run_id = run_id_value(metadata)
    model_calls = numeric(metadata.get("modelCallCount"))
    estimated = (
        model_calls * batch_seconds_per_request
        if model_calls is not None and batch_seconds_per_request is not None
        else None
    )
    final_answer = csv_value(metadata.get("finalAnswer"))
    score_status = csv_value(metadata.get("scoreStatus"))
    predicted_attack = predicted_attack_label(final_answer, score_status)
    run_categories = config.categories_for_run(run_id)
    token_counts = token_counts_from_export(metadata)
    return {
        "timestamp": csv_value(metadata.get("batchTimestamp")),
        "provider": csv_value(metadata.get("providerId")),
        "model": csv_value(metadata.get("modelId")),
        "modelRef": csv_value(metadata.get("modelRef")),
        "promptVariant": csv_value(metadata.get("promptVariant")),
        "reasoningMode": csv_value(metadata.get("reasoningMode")),
        "opencodeVariant": csv_value(metadata.get("opencodeVariant")),
        "opencodeThinking": csv_value(metadata.get("opencodeThinking")),
        "runId": f"run{run_id}" if run_id is not None else "",
        "expectedAttack": (
            config.EXPECTED_ATTACKS.get(run_id, "") if run_id is not None else ""
        ),
        "runCategoryIds": csv_value(
            [category["id"] for category in run_categories]
        ),
        "runCategories": csv_value(
            [category["label"] for category in run_categories]
        ),
        "finalAnswer": final_answer,
        "predictedAttack": predicted_attack,
        "scoreStatus": score_status,
        "conclusionStatus": csv_value(metadata.get("conclusionStatus")),
        "durationSeconds": number(metadata.get("durationSeconds")),
        "workspaceLockWaitSeconds": number(
            metadata.get("workspaceLockWaitSeconds")
        ),
        "workspacePreparationSeconds": number(
            metadata.get("workspacePreparationSeconds")
        ),
        "openCodeSessionSeconds": number(metadata.get("openCodeSessionSeconds")),
        "postprocessingSeconds": number(
            metadata.get("postprocessingSeconds")
        ),
        "modelStepSeconds": number(metadata.get("modelStepSeconds")),
        "toolExecutionSeconds": number(metadata.get("toolExecutionSeconds")),
        "modelCallCount": csv_value(metadata.get("modelCallCount")),
        "toolCallCount": csv_value(metadata.get("toolCallCount")),
        "durationMetricsExcluded": csv_value(
            metadata.get("durationMetricsExcluded")
        ),
        "durationMetricsExclusionReason": csv_value(
            metadata.get("durationMetricsExclusionReason")
        ),
        "batchAverageSecondsPerModelRequest": number(
            batch_seconds_per_request,
            6,
        ),
        "estimatedProcessingSeconds": number(estimated, 6),
        **token_counts,
        "batchDirectory": csv_value(metadata.get("batchDirectory")),
        "outputDirectory": csv_value(metadata.get("outputDirectory")),
    }
