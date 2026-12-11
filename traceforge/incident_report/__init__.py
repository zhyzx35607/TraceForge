"""Shareable incident reports for Chrome Trace Event recordings."""

from .core import build_report, build_report_from_spans, render_html, render_markdown, render_text

__all__ = ["build_report", "build_report_from_spans", "render_html", "render_markdown", "render_text"]
