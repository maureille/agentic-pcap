"""PCAP workspace and output paths."""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PCAP_ROOT = PROJECT_ROOT / "pcap-env"
PCAP_FILENAME_PLACEHOLDER = "{{PCAP_FILENAME}}"
PCAP_SUFFIXES = {".pcap", ".pcapng"}

RUN_OUTPUT_AUDIT_FILENAMES = (
    "opencode.stdout.jsonl",
    "opencode.stderr.log",
    "session_export.opencodectl.json",
    "session_export.stderr.log",
    "session_export.sqlite.json",
    "session_export.json",
    "session_export.md",
    "session_export.html",
    "session_export_render.error.log",
    "final_answer.txt",
    "metadata.json",
)


@dataclass(frozen=True)
class RunPaths:
    output_dir: Path

    @property
    def prompt(self) -> Path:
        return self.output_dir / "prompt.md"

    @property
    def stdout(self) -> Path:
        return self.output_dir / "opencode.stdout.jsonl"

    @property
    def stderr(self) -> Path:
        return self.output_dir / "opencode.stderr.log"

    @property
    def metadata(self) -> Path:
        return self.output_dir / "metadata.json"

    @property
    def final_answer(self) -> Path:
        return self.output_dir / "final_answer.txt"

    @property
    def export(self) -> Path:
        return self.output_dir / "session_export.json"

    @property
    def raw_export(self) -> Path:
        return self.output_dir / "session_export.opencodectl.json"

    @property
    def export_stderr(self) -> Path:
        return self.output_dir / "session_export.stderr.log"

    @property
    def sqlite_export(self) -> Path:
        return self.output_dir / "session_export.sqlite.json"

    @property
    def export_markdown(self) -> Path:
        return self.output_dir / "session_export.md"

    @property
    def export_html(self) -> Path:
        return self.output_dir / "session_export.html"

    @property
    def render_error(self) -> Path:
        return self.output_dir / "session_export_render.error.log"

    def validate(self, *, root: Path | None = None) -> None:
        if root is not None:
            _require_managed_directory(self.output_dir, root)
        elif self.output_dir.is_symlink():
            raise ValueError(
                f"Output directory must not be a symlink: {self.output_dir}"
            )

    def clean_audit_files(self, *, root: Path | None = None) -> None:
        self.validate(root=root)
        for filename in RUN_OUTPUT_AUDIT_FILENAMES:
            path = self.output_dir / filename
            if path.exists() or path.is_symlink():
                path.unlink()


def slugify_model_id(model_id: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", model_id).strip("-")
    slug = re.sub(r"(?<=[A-Za-z])-(?=\d)", "", slug)
    return slug or "unknown-model"


def capture_files_in(pcap_dir: Path) -> list[Path]:
    if not pcap_dir.is_dir():
        raise FileNotFoundError(f"Missing PCAP workspace directory: {pcap_dir}")
    return sorted(
        path
        for path in pcap_dir.iterdir()
        if path.is_file() and path.suffix.lower() in PCAP_SUFFIXES
    )


def capture_file_for(pcap_dir: Path) -> Path:
    capture_files = capture_files_in(pcap_dir)
    if len(capture_files) != 1:
        names = ", ".join(path.name for path in capture_files) or "none"
        raise FileNotFoundError(
            "Expected exactly one PCAP or PCAPNG file in "
            f"{pcap_dir}; found {len(capture_files)}: {names}"
        )
    return capture_files[0]


def capture_file_for_run(run_id: int, pcap_dir: Path) -> Path:
    capture_files = capture_files_in(pcap_dir)
    canonical_names = {f"run{run_id}{suffix}" for suffix in PCAP_SUFFIXES}
    canonical = [path for path in capture_files if path.name.lower() in canonical_names]
    if len(canonical) == 1:
        return canonical[0]
    return capture_file_for(pcap_dir)


def _require_managed_directory(path: Path, root: Path) -> None:
    if root.is_symlink():
        raise ValueError(f"Managed root must not be a symlink: {root}")
    if path.is_symlink():
        raise ValueError(f"Managed directory must not be a symlink: {path}")
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError as error:
        raise ValueError(f"Managed directory is outside {root}: {path}") from error


def clean_pcap_workspace(
    pcap_dir: Path,
    capture_file: Path,
    *,
    workspace_root: Path = PCAP_ROOT,
) -> list[str]:
    _require_managed_directory(pcap_dir, workspace_root)
    if capture_file.parent != pcap_dir or capture_file not in capture_files_in(
        pcap_dir
    ):
        raise ValueError(
            f"Capture does not belong to the PCAP workspace: {capture_file}"
        )

    removed_entries: list[str] = []
    for child in sorted(pcap_dir.iterdir(), key=lambda path: path.name):
        if child == capture_file:
            continue
        removed_entries.append(child.name)
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    return removed_entries


def markdown_inline_code(value: str) -> str:
    escaped = value.replace("`", "\\`")
    return f"`{escaped}`"


def prompt_capture_line(capture_file: Path) -> str:
    return (
        "The current directory contains exactly one PCAP file to inspect. "
        f"The packet capture file is: {markdown_inline_code(capture_file.name)}."
    )


def render_prompt_for_capture(prompt_template: str, capture_file: Path) -> str:
    if PCAP_FILENAME_PLACEHOLDER in prompt_template:
        return prompt_template.replace(
            PCAP_FILENAME_PLACEHOLDER,
            capture_file.name.replace("`", "\\`"),
        )
    return prompt_template.rstrip() + "\n\n" + prompt_capture_line(capture_file) + "\n"


def pcap_dir_for(run_id: int) -> Path:
    pcap_dir = PCAP_ROOT / f"pcap-env-{run_id}"
    capture_file_for_run(run_id, pcap_dir)
    return pcap_dir
