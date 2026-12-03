"""Bounded deterministic span graph and latency attribution."""

from .core import Span, analyze, ingest_jsonl, report

__all__ = ["Span", "analyze", "ingest_jsonl", "report"]
