"""Read-only catalog of the bundled generated incident workspaces."""
from __future__ import annotations

import json

from .paths import INCIDENTS_ROOT


def list_incidents():
    records = []
    for manifest in sorted(INCIDENTS_ROOT.glob("*/case.json")):
        value = json.loads(manifest.read_text(encoding="utf-8"))
        records.append({key: value[key] for key in ("id", "title", "language", "category", "expected", "safety")})
    return records
