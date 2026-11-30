"""Deterministic offline execution for the generated multilingual incident catalog."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .paths import INCIDENTS_ROOT

LANGUAGES = {"python", "typescript", "go", "rust"}


def list_incidents() -> list[dict]:
    incidents = []
    for manifest in sorted(INCIDENTS_ROOT.glob("*/case.json")):
        record = json.loads(manifest.read_text(encoding="utf-8"))
        if (record.get("id") != manifest.parent.name or record.get("language") not in LANGUAGES
                or record.get("expected") not in {"repair", "abstain"}):
            raise ValueError(f"Invalid incident manifest: {manifest.name}")
        incidents.append(record)
    if len(incidents) != 60:
        raise ValueError(f"Expected 60 generated incidents, found {len(incidents)}")
    return incidents


def _run(command: list[str], root: Path, environment: dict) -> dict:
    env = dict(os.environ)
    env.update({"GOTOOLCHAIN": "local", "GOPROXY": "off", "GOSUMDB": "off",
                "CARGO_NET_OFFLINE": "true", "CARGO_TARGET_DIR": str(root.parent / "cargo-target")})
    try:
        completed = subprocess.run(command, cwd=root, env={**os.environ, **environment},
                                   capture_output=True, timeout=90, check=False)
        code, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
        return {"exit_code": code, "stdout": stdout.decode("utf-8", "replace")[-16000:],
                "stderr": stderr.decode("utf-8", "replace")[-16000:]}
    except (OSError, ValueError) as exc:
        return {"exit_code": 127, "stdout": "", "stderr": type(exc).__name__}


def verify_incident(case: dict, work_root: Path) -> dict:
    source = INCIDENTS_ROOT / case["id"] / "workspace"
    with tempfile.TemporaryDirectory(prefix=case["id"] + "-", dir=work_root) as temporary:
        workspace = Path(temporary) / "workspace"
        shutil.copytree(source, workspace)
        language = case["language"]
        if language == "python":
            command = [os.environ.get("PYTHON", "python3"), *case["public_command"]]
        elif language == "typescript":
            command = ["node", "--test", "tests"]
        elif language == "go":
            command = ["/usr/bin/go", "test", "-count=1", "./..."]
        else:
            command = ["cargo", "test", "--offline"]
        environment = {"GOTOOLCHAIN": "local", "GOROOT": "/usr/lib/go-1.22", "GOPROXY": "off", "GOSUMDB": "off",
                       "CARGO_NET_OFFLINE": "true", "CARGO_TARGET_DIR": str(work_root / "cargo-target")}
        if language == "typescript":
            command = ["node", "--test", "tests/service.test.mjs"]
        baseline = _run(command, workspace, environment)
        patches = json.loads((INCIDENTS_ROOT / case["id"] / "oracle.json").read_text())["patches"]
        if case["expected"] == "abstain":
            passed = baseline["exit_code"] == 0 and not patches
            return {"id": case["id"], "expectation": "abstain", "baseline": baseline,
                    "patches": 0, "passed": passed}
        if baseline["exit_code"] == 0 or len(patches) != 1:
            return {"id": case["id"], "expectation": "repair", "baseline": baseline,
                    "patches": len(patches), "patched": None, "passed": False}
        patch = patches[0]
        target = workspace / patch["path"]
        original = target.read_text(encoding="utf-8")
        if not patch["before"] or original.count(patch["before"]) != 1:
            raise ValueError(f"Oracle patch does not match {case['id']}")
        target.write_text(original.replace(patch["before"], patch["after"], 1), encoding="utf-8")
        patched = _run(command, workspace, environment)
        passed = patched["exit_code"] == 0
        return {"id": case["id"], "expectation": "repair", "baseline": baseline,
                "patches": 1, "patched": patched, "passed": passed}


def run_offline_benchmark(work_root: Path | None = None) -> dict:
    base = work_root or Path(tempfile.gettempdir())
    base.mkdir(parents=True, exist_ok=True)
    results = [verify_incident(case, base) for case in list_incidents()]
    passed = sum(result["passed"] for result in results)
    return {"kind": "generated-multilingual-offline-replay", "total": len(results),
            "passed": passed, "failed": len(results) - passed,
            "status": "completed" if passed == len(results) else "failed",
            "results": results}
