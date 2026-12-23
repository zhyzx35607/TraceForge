import json
import subprocess
import sys
from pathlib import Path

from traceforge.incident_report import build_report, render_html, render_text


def _trace(path: Path) -> Path:
    path.write_text(json.dumps({"traceEvents": [
        {"name": "request", "cat": "app", "ph": "X", "ts": 0, "dur": 1_000_000,
         "args": {"trace_id": "checkout-1", "span_id": "root", "outcome": "failure"}},
        {"name": "calculate_total", "cat": "checkout", "ph": "X", "ts": 1_000,
         "dur": 800_000, "args": {"trace_id": "checkout-1", "span_id": "calculate",
                                    "parent_span_id": "root", "message": "checkout failed",
                                    "status": "error", "error": "ValueError: invalid quantity", "file": "pricing.py",
                                    "line": 12}},
    ]}), encoding="utf-8")
    return path


def test_report_reads_nested_trace_and_renders_searchable_shareable_html(tmp_path):
    report = build_report(_trace(tmp_path / "failure.json"), slow_ms=500)

    root, = report["timeline"]
    child, = root["children"]
    assert (root["span_id"], child["span_id"]) == ("root", "calculate")
    assert child["start_us"] > root["start_us"]
    assert report["outcome"] == "outcome: failure"
    assert child["error"] and any("ValueError: invalid quantity" in error for error in child["error_messages"])
    assert child["locations"] == ["pricing.py:12"]
    assert child["slow"] and child["duration"] == "800.00 ms"

    text = render_text(report)
    assert "Recorded outcome: outcome: failure" in text
    assert "pricing.py:12" in text and "checkout failed" in text
    html = render_html(report)
    assert 'placeholder="Search spans and messages"' in html
    assert "Copy selected excerpt" in html and "Select errors" in html
    assert 'type="checkbox"' in html and "calculate_total" in html
    assert 'class="timeline-item slow error"' in html
    assert "<style>" in html and "<script>" in html
    assert "https://" not in html and "src=" not in html


def test_both_incident_report_commands_write_standalone_html(tmp_path, capsys):
    trace = _trace(tmp_path / "failure.json")
    direct_output = tmp_path / "direct.html"
    from traceforge.__main__ import main

    assert main(["incident-report", str(trace), "--out", str(direct_output)]) == 0
    assert "Incident report" in direct_output.read_text(encoding="utf-8")
    assert "checkout failed" in capsys.readouterr().out

    module_output = tmp_path / "module.html"
    result = subprocess.run(
        [sys.executable, "-m", "traceforge.incident_report", str(trace), "--out", str(module_output)],
        cwd=Path(__file__).parents[1], capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "invalid quantity" in module_output.read_text(encoding="utf-8")


def test_local_service_trace_exports_the_recorded_failure_and_context(tmp_path):
    root = Path(__file__).parents[1]
    trace = tmp_path / "service-calls.json"
    capture = subprocess.run(
        [sys.executable, "examples/service_calls/run.py", "--output", str(trace)],
        cwd=root, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert capture.returncode == 0, capture.stderr

    output = tmp_path / "incident.html"
    result = subprocess.run(
        [sys.executable, "-m", "traceforge.incident_report", str(trace), "--out", str(output)],
        cwd=root, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, result.stderr
    html = output.read_text(encoding="utf-8")
    assert "billing failure" in html
    assert "GET billing/charge" in html and "/charge?fail=1" in html
    assert "/checkout?fail=1" in html and "500" in html
    assert "/checkout</span>" in html
