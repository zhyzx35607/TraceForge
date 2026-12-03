"""Bounded trace span validation, attribution, and critical-path analysis."""

from .core import AggregationLimits, Span, SpanAggregationEngine, TraceInputError, aggregate_spans

__all__ = ["AggregationLimits", "Span", "SpanAggregationEngine", "TraceInputError", "aggregate_spans"]
