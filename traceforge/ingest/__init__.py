"""Bounded normalization of the OTLP JSON ``resourceSpans`` subset."""

from .otlp import IngestLimits, IngestResult, ingest_stream

__all__ = ["IngestLimits", "IngestResult", "ingest_stream"]
