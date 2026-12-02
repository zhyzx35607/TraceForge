"""Distributed trace span and causal-link integrity validation."""

from .core import IntegrityLimits, ingest_jsonl, validate

__all__ = ["IntegrityLimits", "ingest_jsonl", "validate"]
