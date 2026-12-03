"""Causality-aware reconstruction of measured trace critical paths."""

from .core import Span, TraceInputError, aggregate_reports, analyze, build_graph, parse_trace, report
from .graph import DependencyEdge, DependencyGraph, EventNode, build_dependency_graph
from .input import CausalLink, TraceSpan, adapt_repository_trace, parse_input

__all__ = [
    "CausalLink",
    "DependencyEdge",
    "DependencyGraph",
    "EventNode",
    "Span",
    "TraceInputError",
    "TraceSpan",
    "adapt_repository_trace",
    "aggregate_reports",
    "analyze",
    "build_dependency_graph",
    "build_graph",
    "parse_input",
    "parse_trace",
    "report",
]
