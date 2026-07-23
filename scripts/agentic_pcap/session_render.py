"""Render retained session exports."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from .opencode import events_to_session_export, split_thinking_blocks


def fenced(text: str, language: str = "") -> str:
    fence = "```"
    while fence in text:
        fence += "`"
    return (
        f"{fence}{language}\n{text}{'' if text.endswith(chr(10)) else chr(10)}{fence}"
    )


def part_text(part: dict[str, Any]) -> str | None:
    text = part.get("text")
    return text if isinstance(text, str) else None


def tool_state(part: dict[str, Any]) -> dict[str, Any]:
    state = part.get("state")
    return state if isinstance(state, dict) else {}


def export_to_markdown(export_json: str, final_answer: str | None) -> str:
    data = json.loads(export_json)
    info = data.get("info", {})
    lines = [
        "# OpenCode Session Export",
        "",
        "## Session",
        "",
        f"- Session ID: `{info.get('id', 'unknown')}`",
        f"- Title: `{info.get('title', 'unknown')}`",
        f"- Directory: `{info.get('directory', 'unknown')}`",
        f"- OpenCode version: `{info.get('version', 'unknown')}`",
    ]
    if final_answer:
        lines.extend(["", f"- Final answer: `{final_answer}`"])

    for index, message in enumerate(data.get("messages", []), start=1):
        msg_info = message.get("info", {})
        role = msg_info.get("role", "unknown")
        heading = f"## Message {index}: {role}"
        model_id = msg_info.get("modelID")
        provider_id = msg_info.get("providerID")
        if provider_id or model_id:
            heading += f" ({provider_id or 'unknown'}/{model_id or 'unknown'})"
        lines.extend(["", heading, ""])

        for part in message.get("parts", []):
            part_type = part.get("type", "unknown")
            if part_type == "text":
                text = part_text(part)
                if text:
                    for block_type, block_text in split_thinking_blocks(text):
                        heading = (
                            "### Thinking" if block_type == "thinking" else "### Text"
                        )
                        lines.extend([heading, "", block_text.strip(), ""])
            elif part_type == "reasoning":
                text = part_text(part)
                if text:
                    lines.extend(["### Reasoning", "", text.strip(), ""])
            elif part_type == "tool":
                state = tool_state(part)
                input_data = (
                    state.get("input") if isinstance(state.get("input"), dict) else {}
                )
                metadata = (
                    state.get("metadata")
                    if isinstance(state.get("metadata"), dict)
                    else {}
                )
                command = input_data.get("command")
                description = input_data.get("description") or metadata.get(
                    "description"
                )
                status = state.get("status")
                exit_code = metadata.get("exit")
                output = state.get("output")
                if not isinstance(output, str):
                    output = metadata.get("output")
                lines.extend(["### Tool Call", ""])
                lines.append(f"- Tool: `{part.get('tool', 'unknown')}`")
                if description:
                    lines.append(f"- Description: {description}")
                if status:
                    lines.append(f"- Status: `{status}`")
                if exit_code is not None:
                    lines.append(f"- Exit code: `{exit_code}`")
                if command:
                    lines.extend(["", "Command:", "", fenced(command, "bash"), ""])
                if isinstance(output, str):
                    lines.extend(["Output:", "", fenced(output), ""])
            elif part_type in {"step-start", "step-finish"}:
                continue
            else:
                lines.extend(["### Part", "", fenced(json.dumps(part, indent=2)), ""])

    return "\n".join(lines).rstrip() + "\n"


def render_session_exports(
    *,
    export_json: str | None,
    events: list[dict[str, Any]],
    output_dir: Path,
    final_answer: str | None,
    title: str,
    directory: str,
    prompt_text: str | None,
    provider_id: str | None,
    model_id: str | None,
) -> tuple[Path | None, Path | None, str | None]:
    markdown_path = output_dir / "session_export.md"
    html_path = output_dir / "session_export.html"
    error_path = output_dir / "session_export_render.error.log"
    session_json = export_json
    partial_export_json = export_json
    render_source = "session_export.json"

    if session_json is not None:
        try:
            json.loads(session_json)
        except json.JSONDecodeError:
            session_json = None

    if session_json is None:
        session_id = None
        for event in events:
            value = event.get("sessionID")
            if isinstance(value, str):
                session_id = value
                break
        session_json = events_to_session_export(
            events,
            session_id=session_id,
            title=title,
            directory=directory,
            prompt_text=prompt_text,
            provider_id=provider_id,
            model_id=model_id,
            partial_export_json=partial_export_json,
        )
        render_source = "opencode.stdout.jsonl"

    try:
        markdown = export_to_markdown(session_json, final_answer)
        html_doc = export_to_html(session_json, final_answer)
    except (json.JSONDecodeError, TypeError, ValueError) as error:
        error_path.write_text(str(error) + "\n", encoding="utf-8")
        return None, None, None

    markdown_path.write_text(markdown, encoding="utf-8")
    html_path.write_text(html_doc, encoding="utf-8")
    if error_path.exists():
        error_path.unlink()
    return markdown_path, html_path, render_source


def html_block(text: str, class_name: str = "") -> str:
    class_attr = f' class="{class_name}"' if class_name else ""
    return f"<pre{class_attr}><code>{html.escape(text)}</code></pre>"


def export_to_html(export_json: str, final_answer: str | None) -> str:
    data = json.loads(export_json)
    info = data.get("info", {})
    title = str(info.get("title") or "OpenCode Session Export")
    session_id = str(info.get("id") or "unknown")
    directory = str(info.get("directory") or "unknown")
    version = str(info.get("version") or "unknown")
    messages: list[str] = []

    for index, message in enumerate(data.get("messages", []), start=1):
        msg_info = message.get("info", {})
        role = str(msg_info.get("role") or "unknown")
        provider_id = msg_info.get("providerID")
        model_id = msg_info.get("modelID")
        model_label = ""
        if provider_id or model_id:
            model_label = f"{provider_id or 'unknown'}/{model_id or 'unknown'}"

        parts: list[str] = []
        for part in message.get("parts", []):
            part_type = part.get("type", "unknown")
            if part_type == "text":
                text = part_text(part)
                if text:
                    for block_type, block_text in split_thinking_blocks(text):
                        if block_type == "thinking":
                            parts.append(
                                '<details class="part reasoning thinking-block" open>'
                                "<summary>Thinking</summary>"
                                f"{html_block(block_text.strip())}"
                                "</details>"
                            )
                        else:
                            parts.append(
                                '<section class="part text-part">'
                                '<div class="part-label">Text</div>'
                                f"{html_block(block_text.strip())}"
                                "</section>"
                            )
            elif part_type == "reasoning":
                text = part_text(part)
                if text:
                    parts.append(
                        '<details class="part reasoning" open>'
                        "<summary>Reasoning</summary>"
                        f"{html_block(text.strip())}"
                        "</details>"
                    )
            elif part_type == "tool":
                state = tool_state(part)
                input_data = (
                    state.get("input") if isinstance(state.get("input"), dict) else {}
                )
                metadata = (
                    state.get("metadata")
                    if isinstance(state.get("metadata"), dict)
                    else {}
                )
                command = input_data.get("command")
                description = input_data.get("description") or metadata.get(
                    "description"
                )
                status = state.get("status")
                exit_code = metadata.get("exit")
                output = state.get("output")
                if not isinstance(output, str):
                    output = metadata.get("output")

                tool_bits = [
                    '<section class="part tool-call">',
                    '<div class="tool-header">',
                    f'<span class="tool-name">{html.escape(str(part.get("tool", "unknown")))}</span>',
                ]
                if status:
                    tool_bits.append(
                        f'<span class="pill">{html.escape(str(status))}</span>'
                    )
                if exit_code is not None:
                    tool_bits.append(
                        f'<span class="pill">exit {html.escape(str(exit_code))}</span>'
                    )
                tool_bits.append("</div>")
                if description:
                    tool_bits.append(
                        f'<p class="description">{html.escape(str(description))}</p>'
                    )
                if command:
                    tool_bits.append('<div class="code-title">Command</div>')
                    tool_bits.append(html_block(str(command), "command"))
                if isinstance(output, str):
                    tool_bits.append('<div class="code-title">Output</div>')
                    tool_bits.append(html_block(output, "output"))
                tool_bits.append("</section>")
                parts.append("".join(tool_bits))
            elif part_type in {"step-start", "step-finish"}:
                continue
            else:
                parts.append(
                    '<section class="part raw-part">'
                    '<div class="part-label">Raw Part</div>'
                    f"{html_block(json.dumps(part, indent=2))}"
                    "</section>"
                )

        role_class = "user" if role == "user" else "assistant"
        subtitle = (
            f'<span class="model">{html.escape(model_label)}</span>'
            if model_label
            else ""
        )
        messages.append(
            f'<article class="message {role_class}">'
            '<div class="avatar">' + html.escape(role[:1].upper()) + "</div>"
            '<div class="bubble">'
            '<header class="message-header">'
            f'<span class="role">{html.escape(role)}</span>'
            f'<span class="message-index">#{index}</span>'
            f"{subtitle}"
            "</header>"
            f"{''.join(parts)}"
            "</div>"
            "</article>"
        )

    final_badge = ""
    if final_answer:
        final_badge = f'<div class="final-answer">{html.escape(final_answer)}</div>'

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <style>
    :root {{
      color-scheme: dark;
      --bg: #0c1117;
      --panel: #151b23;
      --panel-soft: #111820;
      --ink: #e6edf3;
      --muted: #8b949e;
      --line: #303946;
      --accent: #58a6ff;
      --tool: #101820;
      --code-bg: #05080d;
      --code-ink: #dbe7f3;
      --ok: #56d48f;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }}
    .app {{
      min-height: 100vh;
      display: grid;
      grid-template-columns: 280px minmax(0, 1fr);
    }}
    .sidebar {{
      border-right: 1px solid var(--line);
      background: #0f151d;
      padding: 20px;
      position: sticky;
      top: 0;
      height: 100vh;
      overflow: auto;
    }}
    .brand {{
      font-size: 18px;
      font-weight: 700;
      margin-bottom: 20px;
    }}
    .meta-list {{
      display: grid;
      gap: 14px;
    }}
    .meta-item span {{
      display: block;
      color: var(--muted);
      font-size: 12px;
      margin-bottom: 4px;
    }}
    .meta-item code {{
      overflow-wrap: anywhere;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px;
    }}
    .final-answer {{
      margin-top: 20px;
      padding: 10px 12px;
      border-radius: 8px;
      background: #10281d;
      color: var(--ok);
      font-weight: 700;
    }}
    .main {{
      min-width: 0;
      padding: 28px;
    }}
    .conversation {{
      max-width: 1100px;
      margin: 0 auto;
      display: grid;
      gap: 18px;
    }}
    .message {{
      display: grid;
      grid-template-columns: 36px minmax(0, 1fr);
      gap: 12px;
      align-items: start;
    }}
    .avatar {{
      width: 36px;
      height: 36px;
      border-radius: 8px;
      display: grid;
      place-items: center;
      color: #fff;
      background: var(--accent);
      font-weight: 700;
    }}
    .message.user .avatar {{ background: #5b6573; }}
    .bubble {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 14px;
      min-width: 0;
      box-shadow: 0 1px 2px rgba(0, 0, 0, 0.24);
    }}
    .message-header {{
      display: flex;
      gap: 10px;
      align-items: baseline;
      margin-bottom: 12px;
      color: var(--muted);
      font-size: 12px;
    }}
    .role {{
      color: var(--ink);
      font-weight: 700;
      text-transform: capitalize;
    }}
    .model {{ overflow-wrap: anywhere; }}
    .part + .part {{ margin-top: 14px; }}
    .part-label,
    .code-title {{
      color: var(--muted);
      font-size: 12px;
      font-weight: 700;
      margin-bottom: 6px;
      text-transform: uppercase;
    }}
    details.reasoning {{
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--panel-soft);
      padding: 10px;
    }}
    details.thinking-block {{
      border-color: rgba(125, 211, 252, 0.45);
      background: #0f1d29;
    }}
    details.reasoning summary {{
      cursor: pointer;
      color: var(--accent);
      font-weight: 700;
      margin-bottom: 8px;
    }}
    .tool-call {{
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--tool);
      padding: 12px;
    }}
    .tool-header {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
      margin-bottom: 8px;
    }}
    .tool-name {{
      font-weight: 700;
      color: var(--accent);
    }}
    .pill {{
      border: 1px solid var(--line);
      background: var(--panel);
      border-radius: 999px;
      padding: 2px 8px;
      color: var(--muted);
      font-size: 12px;
    }}
    .description {{
      margin: 0 0 10px;
      color: var(--muted);
    }}
    pre {{
      margin: 0;
      padding: 12px;
      border-radius: 8px;
      overflow: auto;
      white-space: pre-wrap;
      word-break: break-word;
      background: var(--code-bg);
      color: var(--code-ink);
      font: 12px/1.45 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }}
    pre.command {{
      background: #0d2033;
    }}
    pre.output {{
      max-height: 520px;
    }}
    @media (max-width: 860px) {{
      .app {{
        display: block;
      }}
      .sidebar {{
        position: static;
        height: auto;
      }}
      .main {{
        padding: 16px;
      }}
    }}
  </style>
</head>
<body>
  <div class="app">
    <aside class="sidebar">
      <div class="brand">OpenCode Session</div>
      <div class="meta-list">
        <div class="meta-item"><span>Session</span><code>{html.escape(session_id)}</code></div>
        <div class="meta-item"><span>Title</span><code>{html.escape(title)}</code></div>
        <div class="meta-item"><span>Directory</span><code>{html.escape(directory)}</code></div>
        <div class="meta-item"><span>Version</span><code>{html.escape(version)}</code></div>
      </div>
      {final_badge}
    </aside>
    <main class="main">
      <section class="conversation">
        {"".join(messages)}
      </section>
    </main>
  </div>
</body>
</html>
"""
