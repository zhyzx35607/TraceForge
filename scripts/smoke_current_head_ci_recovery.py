"""Verify the current checkout regression through the real snapshot runner."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = ROOT / "examples" / "checkout-service"
SOURCE_PATH = FIXTURE_ROOT / "pricing.py"


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--timeout",
        type=float,
        default=45.0,
        help="per-phase test timeout in seconds (default: 45)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit the passing summary as JSON",
    )
    arguments = parser.parse_args()
    if arguments.timeout <= 0:
        parser.error("--timeout must be greater than zero")
    return arguments


def _assert_test_report(report: dict, *, phase: str) -> None:
    assert report["framework"] == "unittest", phase
    assert report["source"] == "external_observer", phase
    assert report["completed"] is True, phase
    assert report["executed"] == 8, phase


def main() -> int:
    arguments = _arguments()
    if not FIXTURE_ROOT.is_dir() or not SOURCE_PATH.is_file():
        raise AssertionError(f"missing checkout fixture: {FIXTURE_ROOT}")

    # Import from this checkout even when the script is launched elsewhere.
    sys.path.insert(0, str(ROOT))
    from traceforge.config import Settings
    from traceforge.runner import run_verification

    original_source = SOURCE_PATH.read_bytes()
    original_hash = hashlib.sha256(original_source).hexdigest()
    patch = {
        "path": "pricing.py",
        "before": 'subtotal = sum(Decimal(str(item["price"])) for item in items)',
        "after": ('subtotal = sum((Decimal(str(item["price"])) * item["quantity"] '
                   'for item in items), Decimal("0"))'),
        "reason": "Accumulate each line's unit price multiplied by its quantity.",
        "evidence_ids": ["checkout-fixture-pricing"],
    }
    project = {
        "root": str(FIXTURE_ROOT),
        "runner": "local",
        "trusted": True,
        "test_command": [sys.executable, "-m", "unittest", "discover", "-v"],
    }

    with tempfile.TemporaryDirectory(prefix=".traceforge-ci-recovery-") as data_dir:
        settings = Settings(
            data_dir=Path(data_dir),
            allowed_roots=[FIXTURE_ROOT],
            test_timeout=arguments.timeout,
        )
        result = run_verification(project, [patch], settings, "current-head-ci-recovery")

        baseline = result["baseline"]
        patched = result["patched"]
        baseline_tests = baseline["tests"]
        patched_tests = patched["tests"]
        assert baseline["exit_code"] == 1
        assert patched["exit_code"] == 0
        assert result["regression_fixed"] is True
        assert baseline_tests is not None and patched_tests is not None
        _assert_test_report(baseline_tests, phase="baseline")
        _assert_test_report(patched_tests, phase="patched")
        assert baseline_tests["passed"] == 4
        assert baseline_tests["failed"] == 4
        assert baseline_tests["skipped"] == 0
        assert patched_tests["passed"] == 8
        assert patched_tests["failed"] == 0
        assert patched_tests["skipped"] == 0
        assert len(baseline_tests["identities"]) == 8
        assert baseline_tests["identities"] == patched_tests["identities"]
        assert Path(result["artifact_path"]).is_file()
        assert result["source_manifest"]["pricing.py"] == original_hash
        assert SOURCE_PATH.read_bytes() == original_source
        assert hashlib.sha256(SOURCE_PATH.read_bytes()).hexdigest() == original_hash

        summary = {
            "status": "passed",
            "fixture": str(FIXTURE_ROOT.relative_to(ROOT)),
            "baseline": {
                "executed": baseline_tests["executed"],
                "passed": baseline_tests["passed"],
                "failed": baseline_tests["failed"],
            },
            "patched": {
                "executed": patched_tests["executed"],
                "passed": patched_tests["passed"],
                "failed": patched_tests["failed"],
            },
            "test_identities": len(baseline_tests["identities"]),
            "observer": baseline_tests["source"],
            "artifact": Path(result["artifact_path"]).name,
        }

    if arguments.json:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    else:
        print(
            "current-head CI recovery smoke passed: "
            f"baseline {summary['baseline']['failed']} failed, "
            f"patched {summary['patched']['passed']} passed, "
            f"{summary['test_identities']} test identities preserved"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
