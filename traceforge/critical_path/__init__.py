"""Bounded, deterministic causal critical-path analysis for JSON spans."""
from .core import Span, TraceInputError, analyze, build_graph, parse_trace, report

__all__ = ["Span", "TraceInputError", "analyze", "build_graph", "parse_trace", "report"]
