"""Read-only catalog of the bundled generated incident workspaces."""
from __future__ import annotations

from .incident_benchmark import list_incidents as load_catalog


def list_incidents() -> list[dict]:
    fields = ("id", "title", "language", "category", "expected", "safety")
    return [{**{key: case[key] for key in fields}, "tamper_control": case.get("tamper_control", False)}
            for case in load_catalog()]
