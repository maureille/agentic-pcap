"""OpenCode process and session handling."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .workspace import slugify_model_id

OPENCODE_PATH_PREFIX = Path(
    os.environ.get("OPENCODE_PATH_PREFIX", str(Path.home() / "bin"))
)
FINAL_ANSWER_TEXT = r"(Attack (?:[1-9]|10|11) detected|No attack detected)"
FINAL_ANSWER_RE = re.compile(FINAL_ANSWER_TEXT)
THINK_BLOCK_RE = re.compile(
    r"<think(?:ing)?>(.*?)</think(?:ing)?>", re.IGNORECASE | re.DOTALL
)
TRUNCATED_EXPORT_BYTE_COUNT = 65536


@dataclass(frozen=True)
class DefaultModel:
    provider_id: str | None
    model_id: str
    model_slug: str


@dataclass(frozen=True)
class ExportResolution:
    json_text: str | None
    source: str | None
    completeness_status: str
    opencode_export_json_valid: bool | None
    opencode_export_byte_count: int | None
    opencode_export_truncated_suspected: bool
    canonical_export_json_valid: bool
    error: str | None = None
    sqlite_json_text: str | None = None
    sqlite_export_json_valid: bool | None = None
    sqlite_export_byte_count: int | None = None
    canonical_message_count: int | None = None
    canonical_part_count: int | None = None
    canonical_text_part_count: int | None = None
    canonical_reasoning_part_count: int | None = None
    canonical_tool_part_count: int | None = None


@dataclass(frozen=True)
class OpencodeExportResult:
    returncode: int
    stdout_bytes: bytes
    stderr_bytes: bytes
    stdout_text: str
    stderr_text: str


def strip_thinking_blocks(text: str) -> str:
    return THINK_BLOCK_RE.sub("", text)


def split_thinking_blocks(text: str) -> list[tuple[str, str]]:
    parts: list[tuple[str, str]] = []
    cursor = 0
    for match in THINK_BLOCK_RE.finditer(text):
        if match.start() > cursor:
            parts.append(("text", text[cursor : match.start()]))
        parts.append(("thinking", match.group(1)))
        cursor = match.end()
    if cursor < len(text):
        parts.append(("text", text[cursor:]))
    return [(part_type, value) for part_type, value in parts if value.strip()]


def opencode_subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    current_path = env.get("PATH")
    prefix = str(OPENCODE_PATH_PREFIX)
    env["PATH"] = prefix if not current_path else f"{prefix}{os.pathsep}{current_path}"
    return env


def decode_opencode_output(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def run_opencode_export(
    opencode_binary: str,
    session_id: str,
    cwd: Path | str,
) -> OpencodeExportResult:
    result = subprocess.run(
        [opencode_binary, "export", session_id],
        cwd=cwd,
        env=opencode_subprocess_env(),
        capture_output=True,
        check=False,
    )
    return OpencodeExportResult(
        returncode=result.returncode,
        stdout_bytes=result.stdout,
        stderr_bytes=result.stderr,
        stdout_text=decode_opencode_output(result.stdout),
        stderr_text=decode_opencode_output(result.stderr),
    )


def extract_json_events(stdout_path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in stdout_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def session_id_from_events(events: list[dict[str, Any]]) -> str | None:
    for event in events:
        for key in ("sessionID", "sessionId", "session_id"):
            value = event.get(key)
            if isinstance(value, str) and value.startswith("ses_"):
                return value
        properties = event.get("properties")
        if isinstance(properties, dict):
            for key in ("sessionID", "sessionId", "session_id"):
                value = properties.get(key)
                if isinstance(value, str) and value.startswith("ses_"):
                    return value
    return None


def find_session_id(
    events: list[dict[str, Any]], run_dir: Path, opencode_binary: str
) -> str | None:
    session_id = session_id_from_events(events)
    if session_id:
        return session_id

    result = subprocess.run(
        [opencode_binary, "session", "list", "--format", "json", "-n", "25"],
        cwd=run_dir,
        env=opencode_subprocess_env(),
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    try:
        sessions = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    for session in sessions:
        if Path(session.get("directory", "")) == run_dir:
            session_id = session.get("id")
            if isinstance(session_id, str):
                return session_id
    return None


def extract_final_answer(text: str) -> str | None:
    """Return a final answer only from the last visible assistant line.

    Any surrounding text or formatting is allowed on that final line. Earlier
    lines are ignored, so intermediate mentions remain unscored unless the
    model leaves them as the last visible line.
    """
    visible_lines = [
        line.strip()
        for line in strip_thinking_blocks(text).strip().splitlines()
        if line.strip()
    ]
    if not visible_lines:
        return None
    final_line = visible_lines[-1].strip()
    matches = list(FINAL_ANSWER_RE.finditer(final_line))
    return matches[-1].group(1) if matches else None


def assistant_texts_from_events(events: list[dict[str, Any]]) -> list[str]:
    texts: list[str] = []
    for event in events:
        part = event.get("part")
        if not isinstance(part, dict) or part.get("type") != "text":
            continue
        text = part.get("text")
        if isinstance(text, str) and strip_thinking_blocks(text).strip():
            texts.append(text)
    return texts


def extract_final_answer_from_events(events: list[dict[str, Any]]) -> str | None:
    texts = assistant_texts_from_events(events)
    return extract_final_answer(texts[-1]) if texts else None


def assistant_texts_from_session_export(export_json: str) -> list[str]:
    data = json.loads(export_json)
    texts: list[str] = []
    messages = data.get("messages")
    if not isinstance(messages, list):
        return texts
    for message in messages:
        if not isinstance(message, dict):
            continue
        info = message.get("info")
        if not isinstance(info, dict) or info.get("role") != "assistant":
            continue
        parts = message.get("parts")
        if not isinstance(parts, list):
            continue
        for part in parts:
            if not isinstance(part, dict) or part.get("type") != "text":
                continue
            text = part.get("text")
            if isinstance(text, str) and strip_thinking_blocks(text).strip():
                texts.append(text)
    return texts


def extract_final_answer_from_session_export(export_json: str) -> str | None:
    texts = assistant_texts_from_session_export(export_json)
    return extract_final_answer(texts[-1]) if texts else None


def event_error_message(event: dict[str, Any]) -> str | None:
    if event.get("type") != "error":
        return None
    error = event.get("error")
    if not isinstance(error, dict):
        return json.dumps(event, sort_keys=True)
    data = error.get("data")
    if isinstance(data, dict) and isinstance(data.get("message"), str):
        return data["message"]
    if isinstance(error.get("message"), str):
        return error["message"]
    return json.dumps(error, sort_keys=True)


def event_errors(events: list[dict[str, Any]]) -> list[str]:
    return [message for event in events if (message := event_error_message(event))]


def extract_complete_json_object_at(text: str, start: int) -> dict[str, Any] | None:
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                try:
                    value = json.loads(text[start : index + 1])
                except json.JSONDecodeError:
                    return None
                return value if isinstance(value, dict) else None
    return None


def extract_reasoning_parts_from_partial_export(
    export_json: str | None,
) -> list[dict[str, Any]]:
    if not export_json:
        return []
    parts: list[dict[str, Any]] = []
    pattern = re.compile(r'"type"\s*:\s*"reasoning"')
    for match in pattern.finditer(export_json):
        start = export_json.rfind("{", 0, match.start())
        if start == -1:
            continue
        part = extract_complete_json_object_at(export_json, start)
        if not part or part.get("type") != "reasoning":
            continue
        if not isinstance(part.get("messageID"), str):
            continue
        if not isinstance(part.get("text"), str):
            continue
        parts.append(part)
    return parts


def events_to_session_export(
    events: list[dict[str, Any]],
    *,
    session_id: str | None,
    title: str,
    directory: str,
    prompt_text: str | None,
    provider_id: str | None,
    model_id: str | None,
    partial_export_json: str | None = None,
) -> str:
    messages: list[dict[str, Any]] = []
    grouped: dict[str, dict[str, Any]] = {}

    if prompt_text:
        messages.append(
            {
                "info": {
                    "role": "user",
                    "id": "fallback-user-message",
                    "sessionID": session_id,
                },
                "parts": [
                    {
                        "type": "text",
                        "text": prompt_text,
                        "id": "fallback-user-text",
                        "sessionID": session_id,
                        "messageID": "fallback-user-message",
                    }
                ],
            }
        )

    for event in events:
        part = event.get("part")
        if not isinstance(part, dict):
            continue
        message_id = part.get("messageID")
        if not isinstance(message_id, str):
            continue
        message = grouped.get(message_id)
        if message is None:
            message = {
                "info": {
                    "role": "assistant",
                    "id": message_id,
                    "sessionID": session_id or event.get("sessionID"),
                    "providerID": provider_id,
                    "modelID": model_id,
                },
                "parts": [],
            }
            grouped[message_id] = message
            messages.append(message)
        message["parts"].append(part)

    for part in extract_reasoning_parts_from_partial_export(partial_export_json):
        message_id = part["messageID"]
        message = grouped.get(message_id)
        if message is None:
            message = {
                "info": {
                    "role": "assistant",
                    "id": message_id,
                    "sessionID": session_id or part.get("sessionID"),
                    "providerID": provider_id,
                    "modelID": model_id,
                },
                "parts": [],
            }
            grouped[message_id] = message
            messages.append(message)
        if not any(
            existing.get("id") == part.get("id") for existing in message["parts"]
        ):
            message["parts"].insert(0, part)

    return json.dumps(
        {
            "info": {
                "id": session_id or "unknown",
                "title": title,
                "directory": directory,
                "version": "unknown",
            },
            "messages": messages,
        },
        indent=2,
    )


def json_is_valid_object(text: str | None) -> bool:
    if text is None:
        return False
    try:
        return isinstance(json.loads(text), dict)
    except json.JSONDecodeError:
        return False


def opencode_export_byte_count(export_json: str | None) -> int | None:
    if export_json is None:
        return None
    return len(export_json.encode("utf-8"))


def opencode_export_is_truncated_suspected(export_json: str | None) -> bool:
    if export_json is None:
        return False
    byte_count = opencode_export_byte_count(export_json)
    return byte_count == TRUNCATED_EXPORT_BYTE_COUNT or not json_is_valid_object(
        export_json
    )


def session_export_part_counts(export_json: str | None) -> dict[str, int | None]:
    counts = {
        "messageCount": None,
        "partCount": None,
        "textPartCount": None,
        "reasoningPartCount": None,
        "toolPartCount": None,
    }
    if not export_json:
        return counts
    try:
        data = json.loads(export_json)
    except json.JSONDecodeError:
        return counts
    messages = data.get("messages")
    if not isinstance(messages, list):
        return counts

    message_count = 0
    part_count = 0
    text_count = 0
    reasoning_count = 0
    tool_count = 0
    for message in messages:
        if not isinstance(message, dict):
            continue
        message_count += 1
        parts = message.get("parts")
        if not isinstance(parts, list):
            continue
        for part in parts:
            if not isinstance(part, dict):
                continue
            part_count += 1
            part_type = part.get("type")
            if part_type == "text":
                text_count += 1
            elif part_type == "reasoning":
                reasoning_count += 1
            elif part_type == "tool":
                tool_count += 1

    return {
        "messageCount": message_count,
        "partCount": part_count,
        "textPartCount": text_count,
        "reasoningPartCount": reasoning_count,
        "toolPartCount": tool_count,
    }


def export_resolution(
    *,
    json_text: str | None,
    source: str | None,
    completeness_status: str,
    opencode_export_json_valid: bool | None,
    opencode_export_byte_count: int | None,
    opencode_export_truncated_suspected: bool,
    sqlite_json_text: str | None = None,
    sqlite_export_json_valid: bool | None = None,
    sqlite_export_byte_count: int | None = None,
    error: str | None = None,
) -> ExportResolution:
    counts = session_export_part_counts(json_text)
    return ExportResolution(
        json_text=json_text,
        source=source,
        completeness_status=completeness_status,
        opencode_export_json_valid=opencode_export_json_valid,
        opencode_export_byte_count=opencode_export_byte_count,
        opencode_export_truncated_suspected=opencode_export_truncated_suspected,
        canonical_export_json_valid=json_is_valid_object(json_text),
        error=error,
        sqlite_json_text=sqlite_json_text,
        sqlite_export_json_valid=sqlite_export_json_valid,
        sqlite_export_byte_count=sqlite_export_byte_count,
        canonical_message_count=counts["messageCount"],
        canonical_part_count=counts["partCount"],
        canonical_text_part_count=counts["textPartCount"],
        canonical_reasoning_part_count=counts["reasoningPartCount"],
        canonical_tool_part_count=counts["toolPartCount"],
    )


def default_opencode_db_path() -> Path:
    configured = os.environ.get("OPENCODE_DB_PATH")
    if configured:
        return Path(configured).expanduser()
    data_home = os.environ.get("XDG_DATA_HOME")
    if data_home:
        return Path(data_home).expanduser() / "opencode" / "opencode.db"
    return Path.home() / ".local" / "share" / "opencode" / "opencode.db"


def parse_json_object(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def parse_json_value(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def session_export_from_opencode_db(
    session_id: str,
    *,
    db_path: Path | None = None,
) -> str | None:
    path = db_path or default_opencode_db_path()
    if not path.exists():
        return None

    try:
        connection = sqlite3.connect(path)
    except sqlite3.Error:
        return None
    connection.row_factory = sqlite3.Row
    try:
        session = connection.execute(
            """
            select id, slug, project_id, directory, path, title, version, agent,
                   model, cost, tokens_input, tokens_output, tokens_reasoning,
                   tokens_cache_read, tokens_cache_write, permission,
                   summary_additions, summary_deletions, summary_files,
                   time_created, time_updated
            from session
            where id = ?
            """,
            (session_id,),
        ).fetchone()
        if session is None:
            return None

        message_rows = connection.execute(
            """
            select id, session_id, time_created, time_updated, data
            from message
            where session_id = ?
            order by time_created, id
            """,
            (session_id,),
        ).fetchall()
        part_rows = connection.execute(
            """
            select id, message_id, session_id, time_created, time_updated, data
            from part
            where session_id = ?
            order by time_created, id
            """,
            (session_id,),
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        connection.close()

    messages: list[dict[str, Any]] = []
    by_message_id: dict[str, dict[str, Any]] = {}
    for row in message_rows:
        info = parse_json_object(row["data"])
        info.setdefault("id", row["id"])
        info.setdefault("sessionID", row["session_id"])
        info.setdefault("time", {})
        if isinstance(info["time"], dict):
            info["time"].setdefault("created", row["time_created"])
            info["time"].setdefault("updated", row["time_updated"])
        message = {"info": info, "parts": []}
        messages.append(message)
        by_message_id[row["id"]] = message

    for row in part_rows:
        part = parse_json_object(row["data"])
        if not part:
            continue
        part.setdefault("id", row["id"])
        part.setdefault("messageID", row["message_id"])
        part.setdefault("sessionID", row["session_id"])
        message = by_message_id.get(row["message_id"])
        if message is None:
            message = {
                "info": {
                    "role": "assistant",
                    "id": row["message_id"],
                    "sessionID": row["session_id"],
                },
                "parts": [],
            }
            by_message_id[row["message_id"]] = message
            messages.append(message)
        message["parts"].append(part)

    model = parse_json_value(session["model"], None)
    permission = parse_json_value(session["permission"], [])
    summary = {
        "additions": session["summary_additions"] or 0,
        "deletions": session["summary_deletions"] or 0,
        "files": session["summary_files"] or 0,
    }
    tokens = {
        "input": session["tokens_input"] or 0,
        "output": session["tokens_output"] or 0,
        "reasoning": session["tokens_reasoning"] or 0,
        "cache": {
            "read": session["tokens_cache_read"] or 0,
            "write": session["tokens_cache_write"] or 0,
        },
    }

    return json.dumps(
        {
            "info": {
                "id": session["id"],
                "slug": session["slug"],
                "projectID": session["project_id"],
                "directory": session["directory"],
                "path": session["path"],
                "title": session["title"],
                "agent": session["agent"],
                "model": model,
                "version": session["version"],
                "summary": summary,
                "cost": session["cost"] or 0,
                "tokens": tokens,
                "permission": permission,
                "time": {
                    "created": session["time_created"],
                    "updated": session["time_updated"],
                },
            },
            "messages": messages,
        },
        indent=2,
    )


def resolve_session_export(
    *,
    cli_export_json: str | None,
    events: list[dict[str, Any]],
    session_id: str | None,
    title: str,
    directory: str,
    prompt_text: str | None,
    provider_id: str | None,
    model_id: str | None,
    opencode_db_path: Path | None = None,
    saved_sqlite_export_json: str | None = None,
    saved_canonical_export_json: str | None = None,
    saved_canonical_complete: bool = False,
    cli_export_byte_count: int | None = None,
    cli_export_truncated_suspected: bool | None = None,
) -> ExportResolution:
    cli_valid = json_is_valid_object(cli_export_json)
    cli_byte_count = (
        cli_export_byte_count
        if cli_export_byte_count is not None
        else opencode_export_byte_count(cli_export_json)
    )
    cli_truncated_suspected = (
        cli_export_truncated_suspected
        if cli_export_truncated_suspected is not None
        else opencode_export_is_truncated_suspected(cli_export_json)
    )
    db_export = None
    db_valid = None
    db_byte_count = None

    # The SQLite session store is the most complete OpenCode source for local
    # runs: it includes structured reasoning parts that are often absent from
    # the streaming JSONL and may be missing or truncated in `opencode export`.
    if session_id:
        db_export = session_export_from_opencode_db(
            session_id, db_path=opencode_db_path
        )
        if db_export is not None:
            db_valid = json_is_valid_object(db_export)
            db_byte_count = opencode_export_byte_count(db_export)
        if db_valid:
            return export_resolution(
                json_text=db_export,
                source="opencode_sqlite",
                completeness_status="COMPLETE",
                opencode_export_json_valid=cli_valid
                if cli_export_json is not None
                else None,
                opencode_export_byte_count=cli_byte_count,
                opencode_export_truncated_suspected=cli_truncated_suspected,
                sqlite_json_text=db_export,
                sqlite_export_json_valid=True,
                sqlite_export_byte_count=db_byte_count,
            )

    saved_sqlite_valid = json_is_valid_object(saved_sqlite_export_json)
    if saved_sqlite_valid:
        saved_sqlite_byte_count = opencode_export_byte_count(saved_sqlite_export_json)
        return export_resolution(
            json_text=saved_sqlite_export_json,
            source="opencode_sqlite_saved",
            completeness_status="COMPLETE",
            opencode_export_json_valid=cli_valid
            if cli_export_json is not None
            else None,
            opencode_export_byte_count=cli_byte_count,
            opencode_export_truncated_suspected=cli_truncated_suspected,
            sqlite_json_text=saved_sqlite_export_json,
            sqlite_export_json_valid=True,
            sqlite_export_byte_count=saved_sqlite_byte_count,
        )

    saved_canonical_valid = json_is_valid_object(saved_canonical_export_json)
    if saved_canonical_valid and saved_canonical_complete:
        return export_resolution(
            json_text=saved_canonical_export_json,
            source="canonical_export_saved",
            completeness_status="COMPLETE",
            opencode_export_json_valid=cli_valid
            if cli_export_json is not None
            else None,
            opencode_export_byte_count=cli_byte_count,
            opencode_export_truncated_suspected=cli_truncated_suspected,
            sqlite_json_text=db_export,
            sqlite_export_json_valid=db_valid,
            sqlite_export_byte_count=db_byte_count,
        )

    if cli_export_json is not None and cli_valid and not cli_truncated_suspected:
        return export_resolution(
            json_text=cli_export_json,
            source="opencode_export",
            completeness_status="COMPLETE",
            opencode_export_json_valid=True,
            opencode_export_byte_count=cli_byte_count,
            opencode_export_truncated_suspected=False,
            sqlite_json_text=db_export,
            sqlite_export_json_valid=db_valid,
            sqlite_export_byte_count=db_byte_count,
        )

    if cli_export_json is not None and cli_valid:
        return export_resolution(
            json_text=cli_export_json,
            source="opencode_export_partial",
            completeness_status="PARTIAL",
            opencode_export_json_valid=True,
            opencode_export_byte_count=cli_byte_count,
            opencode_export_truncated_suspected=cli_truncated_suspected,
            sqlite_json_text=db_export,
            sqlite_export_json_valid=db_valid,
            sqlite_export_byte_count=db_byte_count,
            error="OpenCode export looked truncated and SQLite reconstruction was unavailable.",
        )

    fallback_json = events_to_session_export(
        events,
        session_id=session_id,
        title=title,
        directory=directory,
        prompt_text=prompt_text,
        provider_id=provider_id,
        model_id=model_id,
        partial_export_json=cli_export_json,
    )
    return export_resolution(
        json_text=fallback_json,
        source="opencode_stdout_jsonl",
        completeness_status="PARTIAL",
        opencode_export_json_valid=cli_valid if cli_export_json is not None else None,
        opencode_export_byte_count=cli_byte_count,
        opencode_export_truncated_suspected=cli_truncated_suspected,
        sqlite_json_text=db_export,
        sqlite_export_json_valid=db_valid,
        sqlite_export_byte_count=db_byte_count,
        error="Fell back to OpenCode JSONL events because no complete export was available.",
    )


def detect_default_model(opencode_binary: str, timeout_seconds: int) -> DefaultModel:
    with tempfile.TemporaryDirectory(prefix="opencode-model-check-") as tmp:
        tmp_dir = Path(tmp)
        stdout_path = tmp_dir / "stdout.jsonl"
        stderr_path = tmp_dir / "stderr.log"
        command = [
            opencode_binary,
            "run",
            "--dir",
            str(tmp_dir),
            "--format",
            "json",
            "--title",
            "opencode-default-model-check",
            "--dangerously-skip-permissions",
            "Reply with exactly: ok",
        ]
        with (
            stdout_path.open("w", encoding="utf-8") as stdout_file,
            stderr_path.open("w", encoding="utf-8") as stderr_file,
        ):
            process = subprocess.run(
                command,
                cwd=tmp_dir,
                env=opencode_subprocess_env(),
                text=True,
                stdout=stdout_file,
                stderr=stderr_file,
                timeout=timeout_seconds,
                check=False,
            )

        events = extract_json_events(stdout_path)
        errors = event_errors(events)
        if process.returncode != 0 or errors:
            stderr = stderr_path.read_text(encoding="utf-8", errors="replace").strip()
            detail = "; ".join(errors) or stderr or f"exit code {process.returncode}"
            raise RuntimeError(f"OpenCode default model check failed: {detail}")

        session_id = find_session_id(events, tmp_dir, opencode_binary)
        if not session_id:
            raise RuntimeError(
                "OpenCode default model check did not produce a session id"
            )

        export_result = run_opencode_export(opencode_binary, session_id, tmp_dir)
        if export_result.returncode != 0:
            detail = (
                export_result.stderr_text.strip()
                or f"exit code {export_result.returncode}"
            )
            raise RuntimeError(f"OpenCode default model export failed: {detail}")

        data = json.loads(export_result.stdout_text)
        for message in data.get("messages", []):
            info = message.get("info", {})
            if info.get("role") != "assistant":
                continue
            model_id = info.get("modelID")
            if isinstance(model_id, str) and model_id:
                provider_id = info.get("providerID")
                if not isinstance(provider_id, str):
                    provider_id = None
                return DefaultModel(
                    provider_id=provider_id,
                    model_id=model_id,
                    model_slug=slugify_model_id(model_id),
                )

    raise RuntimeError("OpenCode default model check did not expose a model id")


def redact_command(command: list[str]) -> list[str]:
    return [
        part if len(part) < 200 else part[:200] + "...<prompt truncated>"
        for part in command
    ]
