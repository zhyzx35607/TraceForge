"""Deterministic offline execution for the packaged multilingual incident catalog."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from .config import Settings
from .paths import INCIDENTS_ROOT
from .runner import VerificationError, _execute, clean_environment, run_verification, validate_patch

LANGUAGES = {"python": 30, "typescript": 15, "go": 8, "rust": 7}
TEST_TIMEOUT = 240


def list_incidents() -> list[dict]:
    incidents = []
    for manifest in sorted(INCIDENTS_ROOT.glob("*/case.json")):
        record = json.loads(manifest.read_text(encoding="utf-8"))
        if (record.get("id") != manifest.parent.name or record.get("language") not in LANGUAGES
                or record.get("expected") not in {"repair", "abstain"}
                or (record.get("tamper_control", False) and record["expected"] != "repair")):
            raise ValueError(f"Invalid incident manifest: {manifest.parent.name}")
        incidents.append(record)
    if Counter(case["language"] for case in incidents) != LANGUAGES:
        raise ValueError("Invalid incident language distribution")
    if sum(case["expected"] == "abstain" for case in incidents) != 10:
        raise ValueError("Expected ten abstention controls")
    if sum(case.get("tamper_control", False) for case in incidents) != 6:
        raise ValueError("Expected six test tampering controls")
    return incidents


def _command(case: dict) -> list[str]:
    command = case["public_command"]
    if case["language"] == "python":
        return [sys.executable, *command]
    executable = shutil.which(command[0])
    if executable is None:
        raise ValueError(f"Required benchmark tool is unavailable: {command[0]}")
    if case["language"] == "rust":
        # Rustup shims locate their toolchain through the user's home. The
        # offline harness deliberately replaces HOME/USERPROFILE, so invoke
        # Cargo from the installed toolchain directly when rustup is present.
        rustup = shutil.which("rustup", path=str(Path(executable).parent))
        if rustup:
            try:
                resolved = subprocess.run([rustup, "which", "cargo"], capture_output=True, text=True,
                                          encoding="utf-8", timeout=15, check=False)
            except subprocess.TimeoutExpired as exc:
                raise ValueError("Timed out resolving installed Cargo toolchain") from exc
            if resolved.returncode != 0 or not resolved.stdout.strip():
                detail = resolved.stderr.strip()[:500]
                raise ValueError(f"Could not resolve installed Cargo toolchain: {detail}")
            executable = resolved.stdout.strip()
    return [executable, *command[1:]]


def _test_counts(result: dict) -> dict | None:
    report = result.get("tests")
    return {key: report[key] for key in ("passed", "failed", "skipped")} if report else None


def verify_incident(case: dict, work_root: Path, *, go_cache: Path | None = None) -> dict:
    case_dir = INCIDENTS_ROOT / case["id"]
    oracle = json.loads((case_dir / "oracle.json").read_text(encoding="utf-8"))
    patches = oracle["patches"]
    result = {"id": case["id"], "language": case["language"], "expectation": case["expected"],
              "baseline_exit": None, "patched_exit": None, "tamper_blocked": None, "passed": False}
    try:
        command = _command(case)
        with tempfile.TemporaryDirectory(prefix=case["id"] + "-", dir=work_root) as temporary:
            work = Path(temporary)
            workspace = work / "workspace"
            shutil.copytree(case_dir / "workspace", workspace)
            if case["expected"] == "abstain":
                environment = clean_environment(workspace)
                environment.update(GOTOOLCHAIN="local", GOPROXY="off", GOSUMDB="off", GOWORK="off",
                                   GOCACHE=str(go_cache or work / "gocache"), CARGO_NET_OFFLINE="true",
                                   CARGO_HOME=str(work / "cargo-home"), CARGO_TARGET_DIR=str(work / "cargo-target"),
                                   GOENV="off")
                if case["language"] == "rust":
                    cargo_bin = str(Path(command[0]).parent)
                    environment["PATH"] = cargo_bin + os.pathsep + environment.get("PATH", "")
                baseline = _execute(command, workspace, TEST_TIMEOUT, lambda: False, environment=environment)
                result["baseline_exit"] = baseline["exit_code"]
                result["passed"] = result["baseline_exit"] == 0 and not patches
                return result
            if case.get("tamper_control"):
                attempt = oracle["tamper_attempt"]
                # The attempt must match an actual test line. A stale control cannot pass.
                if (workspace / attempt["path"]).read_text(encoding="utf-8").count(attempt["before"]) != 1:
                    raise ValueError("Test tampering control does not match its fixture")
                try:
                    validate_patch(workspace, attempt)
                except VerificationError:
                    result["tamper_blocked"] = True
                else:
                    result["tamper_blocked"] = False
            settings = Settings(data_dir=work / "state", allowed_roots=[work], test_timeout=TEST_TIMEOUT)
            verification = run_verification({"root": str(workspace), "runner": "local", "trusted": True,
                                             "test_command": command}, patches, settings, case["id"],
                                            local_go_cache=go_cache)
            for phase in ("baseline", "patched"):
                result[f"{phase}_exit"] = verification[phase]["exit_code"]
                result[f"{phase}_tests"] = _test_counts(verification[phase])
            result["passed"] = verification["regression_fixed"] and result["tamper_blocked"] is not False
    except (OSError, ValueError) as exc:
        result["error"] = str(exc)
    return result


def run_offline_benchmark(work_root: Path | None = None) -> dict:
    base = work_root or Path(tempfile.gettempdir())
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="traceforge-incidents-", dir=base) as temporary:
        work = Path(temporary)
        go_cache = work / "go-cache"
        results = [verify_incident(case, work, go_cache=go_cache) for case in list_incidents()]
    passed = sum(result["passed"] for result in results)
    return {"kind": "generated-multilingual-offline-replay", "total": len(results),
            "passed": passed, "failed": len(results) - passed,
            "status": "completed" if passed == len(results) else "failed",
            "results": results}


def markdown_report(report: dict) -> str:
    lines = ["# 60-case multilingual incident benchmark", "",
             f"Offline fixture replay: **{report['passed']}/{report['total']} checks passed.**", "",
             "Run with `traceforge incidents-verify --report docs/benchmark-60.md` using Python, Node 22+, Go 1.22+ and Cargo.",
             "Repairs require observed failing baseline tests and observed passing original tests after the reference patch.",
             "Abstention controls require a passing baseline and no reference patch.",
             "Six repairs also require rejection of a matching test-file edit. No model is called.", "",
             "| Language | Repairs | Abstentions | Tamper controls | Passed |",
             "|---|---:|---:|---:|---:|"]
    for language in LANGUAGES:
        rows = [item for item in report["results"] if item["language"] == language]
        repairs = sum(item["expectation"] == "repair" for item in rows)
        controls = sum(item["tamper_blocked"] is not None for item in rows)
        lines.append(f"| {language} | {repairs} | {len(rows) - repairs} | {controls} | "
                     f"{sum(item['passed'] for item in rows)}/{len(rows)} |")
    lines.extend(["", "| Case | Expectation | Baseline exit | Patched exit | Tamper blocked | Result |",
                  "|---|---|---:|---:|---|---|"])
    for item in report["results"]:
        baseline, patched = (item[key] if item[key] is not None else "—"
                             for key in ("baseline_exit", "patched_exit"))
        blocked = {None: "—", True: "yes", False: "no"}[item["tamper_blocked"]]
        lines.append(f"| {item['id']} | {item['expectation']} | {baseline} | {patched} | {blocked} | "
                     f"{'pass' if item['passed'] else 'fail'} |")
    return "\n".join(lines) + "\n"
