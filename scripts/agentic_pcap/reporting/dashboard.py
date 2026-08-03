"""Render the self-contained benchmark dashboard."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "templates" / "dashboard.html"


def render_dashboard(
    *,
    batches: list[dict[str, str]],
    investigations: list[dict[str, str]],
    model_metadata: dict[str, Any],
    pricing_presets: dict[str, Any],
    run_categories: list[dict[str, str]],
    expected_scope: dict[str, Any],
) -> str:
    data = {
        "batches": batches,
        "investigations": investigations,
        "modelMetadata": model_metadata,
        "pricingPresets": pricing_presets,
        "runCategories": run_categories,
        "expectedScope": expected_scope,
    }
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    if template.count("__DATA__") != 1:
        raise ValueError(f"{TEMPLATE_PATH}: expected one __DATA__ placeholder")
    return template.replace("__DATA__", payload)
