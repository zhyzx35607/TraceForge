"""Typed, deterministic joins for distributed span streams."""

from .core import JoinConfig, Span, ingest_jsonl, join_spans

__all__ = ["JoinConfig", "Span", "ingest_jsonl", "join_spans"]
