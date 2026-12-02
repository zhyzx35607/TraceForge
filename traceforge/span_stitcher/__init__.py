"""Incremental, bounded reconstruction of distributed traces from JSONL spans."""

from .core import SpanIndex, StitchLimits, ingest_jsonl, stitch

__all__ = ["SpanIndex", "StitchLimits", "ingest_jsonl", "stitch"]
