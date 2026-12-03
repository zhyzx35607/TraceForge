"""Compare two JSONL traces and render a self-contained latency report."""

from .core import TraceCompareError, compare_traces
from .html import render_html

__all__ = ["TraceCompareError", "compare_traces", "render_html"]
