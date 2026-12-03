"""Observed service-call aggregation for imported OTLP spans."""

from .core import build_service_map, edge_trace_details, normalize_span

__all__ = ["build_service_map", "edge_trace_details", "normalize_span"]
