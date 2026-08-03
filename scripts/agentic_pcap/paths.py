"""Stable repository paths shared across feature packages."""

from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
SCRIPTS_ROOT = PACKAGE_ROOT.parent
PROJECT_ROOT = SCRIPTS_ROOT.parent

