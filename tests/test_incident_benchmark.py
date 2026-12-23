import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from traceforge.incident_benchmark import LANGUAGES, _command, list_incidents, markdown_report, verify_incident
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
        oracle = json.loads((INCIDENTS_ROOT / case["id"] / "oracle.json").read_text(encoding="utf-8"))
        with pytest.raises(VerificationError):
            validate_patch(INCIDENTS_ROOT / case["id"] / "workspace", oracle["tamper_attempt"])


def test_rustup_cargo_shim_resolves_before_home_is_isolated(tmp_path, monkeypatch):
    shim_dir = tmp_path / ".cargo" / "bin"
    shim = shim_dir / "cargo"
    rustup = shim_dir / "rustup"
    toolchain_cargo = tmp_path / ".rustup" / "toolchains" / "stable" / "bin" / "cargo"
    monkeypatch.setattr("traceforge.incident_benchmark.shutil.which",
                        lambda name, path=None: str(rustup if name == "rustup" else shim))
    monkeypatch.setattr("traceforge.incident_benchmark.subprocess.run", lambda *args, **kwargs:
                        SimpleNamespace(returncode=0, stdout=f"{toolchain_cargo}\n", stderr=""))

    assert _command({"language": "rust", "public_command": ["cargo", "test"]}) == [
        str(toolchain_cargo), "test"
    ]


def test_rust_abstention_prepends_toolchain_path_when_home_is_isolated(tmp_path, monkeypatch):
    import traceforge.incident_benchmark as benchmark

    root = tmp_path / "catalog"
    case_dir = root / "rust_control"
    (case_dir / "workspace").mkdir(parents=True)
    (case_dir / "oracle.json").write_text('{"patches": []}', encoding="utf-8")
    monkeypatch.setattr(benchmark, "INCIDENTS_ROOT", root)
    cargo = str(tmp_path / "rustup" / "toolchains" / "stable" / "bin" / "cargo")
    monkeypatch.setattr(benchmark, "_command", lambda _case: [cargo, "test"])
    monkeypatch.setattr(benchmark, "clean_environment", lambda _workspace: {"PATH": "base-path"})
    captured = {}

    def execute(_command, _workspace, _timeout, _cancelled, *, environment):
        captured.update(environment)
        return {"exit_code": 0}

    monkeypatch.setattr(benchmark, "_execute", execute)
    result = verify_incident({"id": "rust_control", "language": "rust", "expected": "abstain"}, tmp_path)

    assert result["passed"]
    assert captured["PATH"].split(os.pathsep)[0] == str(Path(cargo).parent)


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
