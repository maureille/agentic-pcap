"""Build benchmark CSV metrics and dashboards from run artifacts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from . import config
from .formatting import resolve_path
from .output import default_output_dir
from .pipeline import rebuild_outputs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "input_folder",
        nargs="?",
        default=str(config.RUN_ROOT),
        help="Dataset folder to scan. Defaults to the repository runs/ folder.",
    )
    parser.add_argument(
        "--output-dir",
        help="Output directory. Defaults to <input-folder>_SUMMARIES.",
    )
    parser.add_argument(
        "--config-dir",
        default=str(config.PROJECT_ROOT / "config"),
        help=(
            "Directory containing benchmark_runs.csv and dashboard config JSON "
            "files."
        ),
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Remove output directory first.",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()

    input_root = resolve_path(args.input_folder)
    default_output = (
        config.RUN_ROOT / "_summaries"
        if args.rebuild and input_root == config.RUN_ROOT.resolve()
        else default_output_dir(input_root)
    )
    output_dir = (
        Path(args.output_dir).expanduser()
        if args.output_dir
        else default_output
    )
    if not output_dir.is_absolute():
        output_dir = Path.cwd() / output_dir
    config_dir = resolve_path(args.config_dir)
    print(
        json.dumps(
            rebuild_outputs(
                input_root,
                output_dir,
                config_dir,
                clean=args.clean,
            ),
            indent=2,
        )
    )
    return 0
