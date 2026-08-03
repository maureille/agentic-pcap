"""Discovery and normalization of benchmark run artifacts."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import config
from .formatting import portable_relative_path, read_json
from .tokens import iter_export_parts


def run_id_value(metadata: dict[str, Any]) -> int | None:
    value = metadata.get("runId")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        value = value.removeprefix("run")
        if value.isdigit():
            return int(value)
    return None


def run_id_from_dir(path: Path) -> int | None:
    match = re.fullmatch(r"run(\d+)", path.name)
    return int(match.group(1)) if match else None


def model_output_parts(model_output_dir: str) -> tuple[str, str]:
    if "--" in model_output_dir:
        provider, slug = model_output_dir.split("--", 1)
        return provider, slug
    return "", model_output_dir


def final_answer_from_export(export: dict[str, Any]) -> str:
    final_answer = ""
    for message in export.get("messages", []):
        if not isinstance(message, dict):
            continue
        if (message.get("info") or {}).get("role") != "assistant":
            continue
        for part in message.get("parts", []):
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text")
                if isinstance(text, str) and text.strip():
                    final_answer = text.strip()
    return final_answer


def final_answer_for_run(run_dir: Path, export: dict[str, Any]) -> str:
    answer_path = run_dir / "final_answer.txt"
    if answer_path.exists():
        answer = answer_path.read_text(encoding="utf-8", errors="replace").strip()
        if answer:
            return answer
    return final_answer_from_export(export)


def score_answer(final_answer: str, expected_answer: str) -> tuple[str, str]:
    if not final_answer:
        return "NO CONCLUSION", "NO CONCLUSION"
    if final_answer == expected_answer:
        return "SUCCESS", "CONCLUDED"
    if final_answer == "No attack detected":
        return "NOT DETECTED", "CONCLUDED"
    if final_answer.startswith("Attack ") and final_answer.endswith(" detected"):
        return "WRONG", "CONCLUDED"
    return "NO CONCLUSION", "NO CONCLUSION"


def infer_opencode_variant(batch_name: str, export: dict[str, Any]) -> str:
    model = (export.get("info") or {}).get("model")
    if isinstance(model, dict):
        variant = str(model.get("variant") or "").strip()
        if variant and variant != "default":
            return variant
    base = batch_name.removesuffix("-batch-1")
    for suffix in ["-thinking-xhigh", "-thinking-high", "-thinking-max"]:
        if base.endswith(suffix):
            return suffix.rsplit("-", 1)[-1]
    return "none" if batch_name.startswith("minimax-m3") else ""


def infer_opencode_thinking(
    provider: str,
    batch_name: str,
    reasoning_mode: str,
) -> str:
    if provider == "vllm":
        return "False"
    if reasoning_mode == "thinking" and "-thinking" in batch_name:
        return "True"
    return "False"


def artifact_run_directories(run_root: Path) -> list[Path]:
    run_dirs: list[Path] = []
    for export_path in run_root.rglob("session_export.json"):
        if any(
            part.endswith("_SUMMARIES") or part == "_summaries"
            for part in export_path.parts
        ):
            continue
        run_dir = export_path.parent
        if not re.fullmatch(r"run\d+", run_dir.name):
            continue
        if len(run_dir.parents) < 4:
            continue
        if not run_dir.parents[1].name.startswith("P"):
            continue
        run_dirs.append(run_dir)
    return sorted(run_dirs)


def artifact_task_record(
    run_dir: Path,
    run_root: Path,
) -> dict[str, Any] | None:
    reasoning_mode = run_dir.parent.name
    prompt_variant = run_dir.parents[1].name
    batch_dir = run_dir.parents[2]
    model_dir = run_dir.parents[3]
    if not prompt_variant.startswith("P"):
        return None
    model_output_dir = model_dir.name
    batch_name = batch_dir.name
    run_id = run_id_from_dir(run_dir)
    if run_id is None:
        return None
    export_path = run_dir / "session_export.json"
    export = read_json(export_path)
    if not export:
        return None
    info = export.get("info") if isinstance(export.get("info"), dict) else {}
    model_info = info.get("model") if isinstance(info.get("model"), dict) else {}
    provider_from_dir, slug_from_dir = model_output_parts(model_output_dir)
    provider = str(model_info.get("providerID") or provider_from_dir)
    model = str(model_info.get("id") or model_info.get("modelID") or slug_from_dir)
    provider, model, model_ref = config.canonical_model_identity(provider, model)
    final_answer = final_answer_for_run(run_dir, export)
    expected_answer = config.EXPECTED_ANSWERS.get(run_id, "")
    score_status, conclusion_status = score_answer(final_answer, expected_answer)
    parts = iter_export_parts(export)
    return {
        "providerId": provider,
        "modelId": model,
        "modelRef": model_ref,
        "modelOutputDirectory": model_output_dir,
        "batchTimestamp": "NA",
        "batchName": batch_name,
        "batchDirectory": portable_relative_path(batch_dir, run_root),
        "promptVariant": prompt_variant,
        "reasoningMode": reasoning_mode,
        "runId": run_id,
        "expectedAttack": config.EXPECTED_ATTACKS.get(run_id, ""),
        "finalAnswer": final_answer,
        "scoreStatus": score_status,
        "conclusionStatus": conclusion_status,
        "opencodeVariant": infer_opencode_variant(batch_name, export),
        "opencodeThinking": infer_opencode_thinking(
            provider,
            batch_name,
            reasoning_mode,
        ),
        "modelCallCount": sum(
            1 for part in parts if part.get("type") == "step-finish"
        ),
        "toolCallCount": sum(1 for part in parts if part.get("type") == "tool"),
        "durationSeconds": "NA",
        "workspaceLockWaitSeconds": "NA",
        "workspacePreparationSeconds": "NA",
        "openCodeSessionSeconds": "NA",
        "postprocessingSeconds": "NA",
        "modelStepSeconds": "NA",
        "toolExecutionSeconds": "NA",
        # Internal base for resolving portable artifact paths.
        "_artifactRoot": run_root,
        "canonicalExportPath": portable_relative_path(export_path, run_root),
        "outputDirectory": portable_relative_path(run_dir, run_root),
    }


def artifact_batch_record(
    batch_dir: Path,
    tasks: list[dict[str, Any]],
) -> dict[str, Any]:
    first = tasks[0] if tasks else {}
    run_ids = sorted(
        {int(task["runId"]) for task in tasks if task.get("runId") is not None}
    )
    return {
        "providerId": first.get("providerId", ""),
        "modelId": first.get("modelId", ""),
        "modelRef": first.get("modelRef", ""),
        "modelOutputDirectory": first.get("modelOutputDirectory", ""),
        "batchTimestamp": "NA",
        "batchName": batch_dir.name,
        "batchDirectory": str(first.get("batchDirectory") or batch_dir.name),
        "runIds": run_ids,
        "promptVariants": sorted(
            {
                str(task.get("promptVariant"))
                for task in tasks
                if task.get("promptVariant")
            }
        ),
        "reasoningModes": sorted(
            {
                str(task.get("reasoningMode"))
                for task in tasks
                if task.get("reasoningMode")
            }
        ),
        "opencodeVariant": first.get("opencodeVariant", ""),
        "opencodeThinking": first.get("opencodeThinking", ""),
        "taskCount": len(tasks),
        "completedInvestigationCount": len(tasks),
        "concludedInvestigationCount": sum(
            1 for task in tasks if task.get("conclusionStatus") == "CONCLUDED"
        ),
        "totalModelCallCount": sum(
            int(task.get("modelCallCount") or 0) for task in tasks
        ),
        "totalToolCallCount": sum(
            int(task.get("toolCallCount") or 0) for task in tasks
        ),
        "batchDurationSeconds": "NA",
        "averageSecondsPerModelRequest": "NA",
        "estimatedSecondsPerInvestigation": "NA",
    }
