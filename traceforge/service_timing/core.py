from __future__ import annotations

from collections import defaultdict
from typing import Any

from ..service_map import normalize_span


def summarize_services(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Summarize span count and elapsed time by normalized service name."""
    totals: dict[str, tuple[int, int]] = defaultdict(lambda: (0, 0))
    for raw_span in spans:
        span = normalize_span(raw_span)
        count, total_duration = totals[span["service"]]
        totals[span["service"]] = (
            count + 1,
            total_duration + span["end_time_unix_nano"] - span["start_time_unix_nano"],
        )

    summaries = [
        {
            "service": service,
            "calls": count,
            "total_duration_ns": total_duration,
            "average_duration_ns": total_duration / count,
        }
        for service, (count, total_duration) in totals.items()
    ]
    return sorted(summaries, key=lambda item: (-item["total_duration_ns"], item["service"]))
