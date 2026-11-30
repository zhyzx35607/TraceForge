import json

import pytest

from traceforge.incident_benchmark import LANGUAGES, list_incidents, markdown_report
from traceforge.paths import INCIDENTS_ROOT


def test_incident_catalog_has_exact_language_repairs_abstentions_and_tamper_controls():
    cases = list_incidents()
    assert len(cases) == 60
    assert {language: sum(case["language"] == language for case in cases)
            for language in LANGUAGES} == LANGUAGES
    assert sum(case["expected"] == "repair" for case in cases) == 50
    assert sum(case["expected"] == "abstain" for case in cases) == 10
    assert sum(case.get("tamper_control", False) for case in cases) == 6


def test_tamper_controls_are_production_patch_rejections():
    from traceforge.runner import VerificationError, validate_patch

    for case in list_incidents():
        if not case.get("tamper_control"):
            continue
        oracle = json.loads((INCIDENTS_ROOT / case["id"] / "oracle.json").read_text())
        with pytest.raises(VerificationError):
            validate_patch(INCIDENTS_ROOT / case["id"] / "workspace", oracle["tamper_attempt"])


def test_markdown_report_records_per_case_observed_outcomes():
    report = {"passed": 60, "total": 60, "results": [
        {"id": "python_01", "language": "python", "expectation": "repair", "baseline_exit": 1,
         "patched_exit": 0, "tamper_blocked": True, "passed": True},
        {"id": "python_02", "language": "python", "expectation": "abstain", "baseline_exit": 0,
         "patched_exit": None, "tamper_blocked": None, "passed": True},
    ]}
    text = markdown_report(report)
    assert "Offline fixture replay: **60/60 checks passed.**" in text
    assert "| python_01 | repair | 1 | 0 | yes | pass |" in text
    assert "| python_02 | abstain | 0 | — | — | pass |" in text
