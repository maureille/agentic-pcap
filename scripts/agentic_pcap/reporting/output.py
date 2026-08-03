"""CSV, HTML, and filesystem output operations."""

from __future__ import annotations

import csv
import shutil
from collections import defaultdict
from pathlib import Path

from ..paths import PROJECT_ROOT
from .formatting import (
    portable_relative_path,
    prompt_sort_key,
    run_sort_key,
)
from .schemas import PREFIX_COLUMNS, REASONING_MODE_ORDER
from .variant_report import render_html as render_variant_html


def write_csv(
    path: Path,
    fieldnames: list[str],
    rows: list[dict[str, str]],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fieldnames})


def default_output_dir(input_root: Path) -> Path:
    return input_root.parent / f"{input_root.name}_SUMMARIES"


def matrix_group_key(row: dict[str, str]) -> tuple[str, ...]:
    return tuple(row.get(column, "") for column in PREFIX_COLUMNS)


def matrix_group_sort_key(
    key: tuple[str, ...],
) -> tuple[str, str, str, int, str, str, str]:
    values = dict(zip(PREFIX_COLUMNS, key))
    return (
        values.get("provider", ""),
        values.get("model", ""),
        values.get("batchName", ""),
        REASONING_MODE_ORDER.get(values.get("reasoningMode", ""), 99),
        values.get("opencodeVariant", ""),
        values.get("opencodeThinking", ""),
        values.get("modelRef", ""),
    )


def build_matrix_rows(
    rows: list[dict[str, str]],
    value_field: str,
    run_columns: list[str],
) -> list[dict[str, str]]:
    grouped: dict[tuple[str, ...], dict[str, str]] = {}
    for row in sorted(
        rows,
        key=lambda item: (
            matrix_group_sort_key(matrix_group_key(item)),
            run_sort_key(item.get("runId", "")),
            item.get("outputDirectory", ""),
        ),
    ):
        run_id = row.get("runId", "")
        if run_id not in run_columns:
            continue
        key = matrix_group_key(row)
        matrix_row = grouped.setdefault(
            key,
            {
                column: key[index]
                for index, column in enumerate(PREFIX_COLUMNS)
            },
        )
        matrix_row[run_id] = row.get(value_field, "")

    return [
        {
            column: row.get(column, "")
            for column in [*PREFIX_COLUMNS, *run_columns]
        }
        for _, row in sorted(
            grouped.items(),
            key=lambda item: matrix_group_sort_key(item[0]),
        )
    ]


def write_prompt_variant_summaries(
    output_dir: Path,
    investigations: list[dict[str, str]],
) -> list[dict[str, object]]:
    by_prompt: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in investigations:
        if row.get("promptVariant") and row.get("runId"):
            by_prompt[row["promptVariant"]].append(row)

    outputs: list[dict[str, object]] = []
    for prompt_variant in sorted(by_prompt, key=prompt_sort_key):
        rows = by_prompt[prompt_variant]
        run_columns = sorted(
            {row["runId"] for row in rows},
            key=run_sort_key,
        )
        fieldnames = [*PREFIX_COLUMNS, *run_columns]
        status_rows = build_matrix_rows(rows, "scoreStatus", run_columns)
        call_rows = build_matrix_rows(rows, "modelCallCount", run_columns)
        summary_dir = output_dir / prompt_variant
        status_csv = summary_dir / "benchmark_status.csv"
        calls_csv = summary_dir / "benchmark_call_counts.csv"
        dashboard_html = summary_dir / "dashboard.html"
        write_csv(status_csv, fieldnames, status_rows)
        write_csv(calls_csv, fieldnames, call_rows)
        dashboard_html.write_text(
            render_variant_html(
                status_rows=status_rows,
                call_rows=call_rows,
                status_runs=run_columns,
                call_runs=run_columns,
            ),
            encoding="utf-8",
        )
        outputs.append(
            {
                "promptVariant": prompt_variant,
                "statusSummaryCsv": portable_relative_path(
                    status_csv,
                    output_dir,
                ),
                "callsSummaryCsv": portable_relative_path(
                    calls_csv,
                    output_dir,
                ),
                "dashboardHtml": portable_relative_path(
                    dashboard_html,
                    output_dir,
                ),
                "modelRows": len(status_rows),
                "runColumns": len(run_columns),
                "investigationRows": len(rows),
            }
        )
    return outputs


def clean_output_dir(output_dir: Path, input_root: Path) -> None:
    absolute = output_dir.expanduser().absolute()
    if absolute.is_symlink():
        raise ValueError(f"Refusing to remove symlinked path: {absolute}")

    resolved = absolute.resolve()
    resolved_input = input_root.resolve()
    default_summary = (resolved_input / "_summaries").resolve()
    resolved_project = PROJECT_ROOT.resolve()
    anchor = Path(resolved.anchor)
    protected = {
        resolved_project,
        resolved_input,
        Path.home().resolve(),
    }
    if resolved == anchor or any(
        resolved == path or resolved in path.parents for path in protected
    ):
        raise ValueError(f"Refusing to remove protected directory: {resolved}")
    if resolved != default_summary and (
        resolved.is_relative_to(resolved_input)
        or resolved.is_relative_to(resolved_project)
    ):
        raise ValueError(
            f"Refusing to remove a source or project directory: {resolved}"
        )
    if absolute.exists() and not absolute.is_dir():
        raise ValueError(f"Output path is not a directory: {absolute}")
    if absolute.exists():
        shutil.rmtree(absolute)
