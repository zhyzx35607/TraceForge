"""Bounded OTLP JSON trace ingestion and canonical span normalization."""

from .core import IngestLimits, IngestResult, ingest, read_otlp_json

__all__ = ["IngestLimits", "IngestResult", "ingest", "read_otlp_json"]
