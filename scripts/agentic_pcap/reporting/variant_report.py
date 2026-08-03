"""Render benchmark status and call-count summaries as HTML."""

from __future__ import annotations

import html
import json
from statistics import mean
from typing import Any

from ..runs import expected_attacks_by_run_label

STATUS_ORDER = ["SUCCESS", "WRONG", "NOT DETECTED", "NO CONCLUSION"]
STATUS_CLASS = {
    "SUCCESS": "success",
    "WRONG": "wrong",
    "NOT DETECTED": "not-detected",
    "NO CONCLUSION": "no-conclusion",
}
EXPECTED_ATTACKS = expected_attacks_by_run_label()


def normalize_status(value: str) -> str:
    value = value.strip().upper()
    if value == "FAIL":
        return "NOT DETECTED"
    if value in STATUS_ORDER:
        return value
    return value or ""


def model_label(row: dict[str, str]) -> str:
    model = row.get("model", "").strip()
    provider = row.get("provider", "").strip()
    reasoning_mode = row.get("reasoningMode", "").strip()
    opencode_variant = row.get("opencodeVariant", "").strip()
    opencode_thinking = row.get("opencodeThinking", "").strip().lower()
    label = f"{provider}/{model}" if provider else model
    details = []
    if opencode_variant:
        details.append(f"opencode {opencode_variant}")
    if reasoning_mode and reasoning_mode != opencode_variant:
        details.append(reasoning_mode)
    if not reasoning_mode and opencode_thinking == "true":
        details.append("thinking")
    if details:
        return f"{label} [{' · '.join(details)}]"
    return label


def status_counts(row: dict[str, str], runs: list[str]) -> dict[str, int]:
    counts = {status: 0 for status in STATUS_ORDER}
    for run in runs:
        status = normalize_status(row.get(run, ""))
        if status in counts:
            counts[status] += 1
    return counts


def pct(value: float) -> str:
    return f"{value:.1f}%"


def number(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def numeric_values(row: dict[str, str], runs: list[str]) -> list[float]:
    values: list[float] = []
    for run in runs:
        raw = row.get(run, "").strip()
        if not raw:
            continue
        try:
            values.append(float(raw))
        except ValueError:
            continue
    return values


def cell(text: Any, tag: str = "td") -> str:
    return f"<{tag}>{html.escape(str(text))}</{tag}>"


def status_badge(status: str) -> str:
    normalized = normalize_status(status)
    if not normalized:
        return ""
    class_name = STATUS_CLASS.get(normalized, "unknown")
    return f'<span class="badge {class_name}">{html.escape(normalized)}</span>'


def render_table(headers: list[str], rows: list[list[Any]]) -> str:
    head = "".join(cell(header, "th") for header in headers)
    body_rows = []
    for row in rows:
        body_rows.append("<tr>" + "".join(cell(value) for value in row) + "</tr>")
    return (
        '<div class="table-wrap"><table><thead><tr>'
        + head
        + "</tr></thead><tbody>"
        + "".join(body_rows)
        + "</tbody></table></div>"
    )


def render_status_matrix(rows: list[dict[str, str]], runs: list[str]) -> str:
    headers = ["Model"] + [
        f"{run} ({EXPECTED_ATTACKS.get(run, 'unknown')})" for run in runs
    ]
    body: list[str] = []
    for row in rows:
        cells = [cell(model_label(row), "th")]
        for run in runs:
            cells.append(f"<td>{status_badge(row.get(run, ''))}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    return (
        '<div class="table-wrap wide"><table><thead><tr>'
        + "".join(cell(header, "th") for header in headers)
        + "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table></div>"
    )


def render_call_matrix(rows: list[dict[str, str]], runs: list[str]) -> str:
    headers = ["Model"] + [
        f"{run} ({EXPECTED_ATTACKS.get(run, 'unknown')})" for run in runs
    ]
    body: list[str] = []
    for row in rows:
        cells = [cell(model_label(row), "th")]
        for run in runs:
            cells.append(cell(row.get(run, "")))
        body.append("<tr>" + "".join(cells) + "</tr>")
    return (
        '<div class="table-wrap wide"><table><thead><tr>'
        + "".join(cell(header, "th") for header in headers)
        + "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table></div>"
    )


def build_status_sections(rows: list[dict[str, str]], runs: list[str]) -> str:
    ranked = sorted(
        rows,
        key=lambda row: (
            -status_counts(row, runs)["SUCCESS"],
            status_counts(row, runs)["WRONG"],
            status_counts(row, runs)["NOT DETECTED"],
            status_counts(row, runs)["NO CONCLUSION"],
            model_label(row),
        ),
    )
    performance_rows = []
    for rank, row in enumerate(ranked, start=1):
        counts = status_counts(row, runs)
        total = sum(counts.values())
        success_rate = (counts["SUCCESS"] / total * 100) if total else 0.0
        performance_rows.append(
            [
                rank,
                model_label(row),
                counts["SUCCESS"],
                pct(success_rate),
                counts["WRONG"],
                counts["NOT DETECTED"],
                counts["NO CONCLUSION"],
            ]
        )

    conservative = sorted(
        rows,
        key=lambda row: (
            status_counts(row, runs)["WRONG"],
            status_counts(row, runs)["NOT DETECTED"],
            status_counts(row, runs)["NO CONCLUSION"],
            -status_counts(row, runs)["SUCCESS"],
            model_label(row),
        ),
    )
    conservative_rows = []
    for rank, row in enumerate(conservative, start=1):
        counts = status_counts(row, runs)
        conservative_rows.append(
            [
                rank,
                model_label(row),
                counts["WRONG"],
                counts["NOT DETECTED"],
                counts["NO CONCLUSION"],
                counts["SUCCESS"],
            ]
        )

    attack_rows = []
    for run in runs:
        counts = {status: 0 for status in STATUS_ORDER}
        total = 0
        for row in rows:
            status = normalize_status(row.get(run, ""))
            if not status:
                continue
            total += 1
            if status in counts:
                counts[status] += 1
        success_rate = (counts["SUCCESS"] / total * 100) if total else 0.0
        attack_rows.append(
            [
                run,
                EXPECTED_ATTACKS.get(run, "unknown"),
                f"{counts['SUCCESS']}/{total}",
                pct(success_rate),
                counts["WRONG"],
                counts["NOT DETECTED"],
                counts["NO CONCLUSION"],
            ]
        )

    return (
        '<section class="panel"><h2>Models Ranked By Successful Detections</h2>'
        + render_table(
            [
                "Rank",
                "Model",
                "SUCCESS",
                "Success rate",
                "WRONG",
                "NOT DETECTED",
                "NO CONCLUSION",
            ],
            performance_rows,
        )
        + '</section><section class="panel"><h2>Models Ranked By Lowest Error Counts</h2>'
        + render_table(
            ["Rank", "Model", "WRONG", "NOT DETECTED", "NO CONCLUSION", "SUCCESS"],
            conservative_rows,
        )
        + '</section><section class="panel"><h2>Detection Rate By Attack</h2>'
        + render_table(
            [
                "Run",
                "Expected",
                "SUCCESS",
                "Success rate",
                "WRONG",
                "NOT DETECTED",
                "NO CONCLUSION",
            ],
            attack_rows,
        )
        + '</section><section class="panel"><h2>Status Matrix</h2>'
        + render_status_matrix(rows, runs)
        + "</section>"
    )


def build_call_sections(rows: list[dict[str, str]], runs: list[str]) -> str:
    attack_rows = []
    for run in runs:
        values = []
        for row in rows:
            raw = row.get(run, "").strip()
            if not raw:
                continue
            try:
                values.append(float(raw))
            except ValueError:
                continue
        average = mean(values) if values else 0.0
        attack_rows.append(
            [run, EXPECTED_ATTACKS.get(run, "unknown"), number(average), len(values)]
        )
    attack_rows.sort(key=lambda row: float(row[2]) if row[2] else 0.0)

    model_rows = []
    for row in rows:
        values = numeric_values(row, runs)
        average = mean(values) if values else 0.0
        model_rows.append([model_label(row), number(average), len(values)])
    model_rows.sort(key=lambda row: float(row[1]) if row[1] else 0.0)

    return (
        '<section class="panel"><h2>Average Calls By Attack</h2>'
        + render_table(["Run", "Expected", "Average calls", "Model count"], attack_rows)
        + '</section><section class="panel"><h2>Average Calls By Model</h2>'
        + render_table(["Model", "Average calls", "Attack count"], model_rows)
        + '</section><section class="panel"><h2>Call Count Matrix</h2>'
        + render_call_matrix(rows, runs)
        + "</section>"
    )


def render_html(
    *,
    status_rows: list[dict[str, str]],
    call_rows: list[dict[str, str]],
    status_runs: list[str],
    call_runs: list[str],
) -> str:
    data_json = html.escape(
        json.dumps(
            {
                "statusRows": len(status_rows),
                "callRows": len(call_rows),
                "statusRuns": status_runs,
                "callRuns": call_runs,
            }
        )
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Benchmark Results</title>
  <style>
    :root {{
      color-scheme: dark;
      --bg: #0b0f14;
      --panel: #141a22;
      --panel-soft: #10161d;
      --ink: #e7edf4;
      --muted: #91a0ae;
      --line: #2b3542;
      --accent: #64b5ff;
      --success: #42d392;
      --wrong: #ff6b6b;
      --not-detected: #f0b75e;
      --no-conclusion: #8e98a8;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }}
    header {{
      border-bottom: 1px solid var(--line);
      background: #0f151c;
      padding: 22px 28px;
    }}
    h1, h2 {{
      margin: 0;
      letter-spacing: 0;
    }}
    h1 {{
      font-size: 22px;
    }}
    h2 {{
      font-size: 16px;
      margin-bottom: 14px;
    }}
    .meta {{
      color: var(--muted);
      margin-top: 6px;
      font-size: 13px;
    }}
    main {{
      padding: 22px 28px 36px;
      max-width: 1480px;
      margin: 0 auto;
    }}
    .tabs {{
      display: flex;
      gap: 8px;
      margin-bottom: 18px;
      border-bottom: 1px solid var(--line);
    }}
    .tabs button {{
      appearance: none;
      border: 1px solid var(--line);
      border-bottom: 0;
      background: var(--panel-soft);
      color: var(--muted);
      padding: 10px 14px;
      border-radius: 8px 8px 0 0;
      cursor: pointer;
      font-weight: 700;
    }}
    .tabs button.active {{
      background: var(--panel);
      color: var(--ink);
    }}
    .tab-panel {{
      display: none;
      gap: 18px;
    }}
    .tab-panel.active {{
      display: grid;
    }}
    .panel {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 16px;
      min-width: 0;
    }}
    .table-wrap {{
      overflow: auto;
      border: 1px solid var(--line);
      border-radius: 8px;
    }}
    .table-wrap.wide {{
      max-height: 620px;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      min-width: 720px;
    }}
    th, td {{
      padding: 9px 10px;
      border-bottom: 1px solid var(--line);
      text-align: left;
      vertical-align: top;
      white-space: nowrap;
    }}
    th {{
      color: var(--muted);
      background: #101720;
      position: sticky;
      top: 0;
      z-index: 1;
    }}
    tbody tr:hover td, tbody tr:hover th {{
      background: rgba(100, 181, 255, 0.06);
    }}
    .badge {{
      display: inline-block;
      border-radius: 999px;
      padding: 3px 8px;
      font-size: 12px;
      font-weight: 800;
      border: 1px solid currentColor;
    }}
    .badge.success {{ color: var(--success); background: rgba(66, 211, 146, 0.10); }}
    .badge.wrong {{ color: var(--wrong); background: rgba(255, 107, 107, 0.12); }}
    .badge.not-detected {{ color: var(--not-detected); background: rgba(240, 183, 94, 0.12); }}
    .badge.no-conclusion {{ color: var(--no-conclusion); background: rgba(142, 152, 168, 0.12); }}
    @media (max-width: 760px) {{
      header, main {{ padding-left: 16px; padding-right: 16px; }}
      table {{ min-width: 640px; }}
    }}
  </style>
</head>
<body>
  <header>
    <h1>Benchmark Results</h1>
    <div class="meta" data-summary="{data_json}">Status and call-count summaries generated from the global benchmark tables.</div>
    <div class="meta"><a href="../global/dashboard.html">Open general dashboard</a></div>
  </header>
  <main>
    <nav class="tabs" aria-label="Result views">
      <button class="active" type="button" data-tab="status">Status</button>
      <button type="button" data-tab="calls">Calls</button>
    </nav>
    <section id="status" class="tab-panel active">
      {build_status_sections(status_rows, status_runs)}
    </section>
    <section id="calls" class="tab-panel">
      {build_call_sections(call_rows, call_runs)}
    </section>
  </main>
  <script>
    const buttons = document.querySelectorAll('.tabs button');
    const panels = document.querySelectorAll('.tab-panel');
    for (const button of buttons) {{
      button.addEventListener('click', () => {{
        for (const item of buttons) item.classList.toggle('active', item === button);
        for (const panel of panels) panel.classList.toggle('active', panel.id === button.dataset.tab);
      }});
    }}
  </script>
</body>
</html>
"""
