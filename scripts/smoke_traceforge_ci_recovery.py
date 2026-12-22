"""Smoke-test the installed TraceForge command in an isolated temporary prefix.

The fixture and the command are both local.  This check does not contact a model
provider and should be treated as an offline replay of the profile operation.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Sequence


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "traces" / "agent-workflow.json"
PROFILE_EXPECTED = {
    "span_count": 4,
    "critical_path_duration_us": 220,
    "critical_path": ["root", "plan", "model"],
}
API_KEY = "traceforge-ci-api-key"
PASSWORD = "traceforge-ci-password"


def _sanitized(value: object) -> str:
    text = str(value)
    for secret in (API_KEY, PASSWORD):
        text = text.replace(secret, "[REDACTED]")
    return text


def _child_environment(temp_root: Path, site_packages: Path) -> dict[str, str]:
    """Return an environment with user and repository settings removed."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in {"PYTHONHOME", "PYTHONPATH"}
        and not key.upper().startswith("TRACEFORGE_")
    }
    environment.update(
        {
            "PYTHONNOUSERSITE": "1",
            "PYTHONPATH": str(site_packages),
            "TMPDIR": str(temp_root),
            "TEMP": str(temp_root),
            "TMP": str(temp_root),
            "HOME": str(temp_root),
            "USERPROFILE": str(temp_root),
        }
    )
    return environment


def _run(command: list[str], *, cwd: Path, env: dict[str, str], timeout: float) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"command timed out after {timeout:g}s: {command[0]}") from exc


def _installed_package(prefix: Path) -> Path:
    matches = sorted(prefix.rglob("traceforge/__init__.py"))
    if not matches:
        raise RuntimeError("pip install did not produce an installed traceforge package")
    return matches[0].parent.parent


def _installed_launcher(prefix: Path) -> Path:
    names = {"traceforge", "traceforge.exe", "traceforge-script.py"}
    matches = [
        path
        for path in prefix.rglob("*")
        if path.is_file() and path.name.casefold() in names
    ]
    if not matches:
        raise RuntimeError("pip install did not produce the traceforge console entry point")

    def rank(path: Path) -> tuple[int, int, str]:
        parts = {part.casefold() for part in path.parts}
        preferred = 0 if {"bin", "scripts"} & parts else 1
        extension = 0 if path.name.casefold() == "traceforge.exe" else 1
        return preferred, extension, str(path)

    return sorted(matches, key=rank)[0]


def _venv_python(venv: Path) -> Path:
    candidates = (
        venv / "Scripts" / "python.exe",
        venv / "Scripts" / "python",
        venv / "bin" / "python.exe",
        venv / "bin" / "python",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise RuntimeError("temporary virtual environment has no Python executable")


def _launcher_command(launcher: Path, python: Path, *arguments: str) -> list[str]:
    suffix = launcher.suffix.casefold()
    if suffix == ".exe":
        return [str(launcher), *arguments]
    if suffix == ".py" or not os.access(launcher, os.X_OK):
        return [str(python), str(launcher), *arguments]
    return [str(launcher), *arguments]


def _write_fixture(temp_root: Path) -> Path:
    if not FIXTURE.is_file():
        raise RuntimeError(f"trace fixture is missing: {FIXTURE}")
    try:
        document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"could not read trace fixture: {exc}") from exc
    events = document.get("traceEvents") if isinstance(document, dict) else None
    if not isinstance(events, list) or not events or not isinstance(events[0], dict):
        raise RuntimeError("trace fixture has no traceEvents list")
    arguments = events[0].setdefault("args", {})
    if not isinstance(arguments, dict):
        raise RuntimeError("first trace event has invalid args")
    arguments.update({"api_key": API_KEY, "password": PASSWORD})
    output = temp_root / "agent-workflow-with-secrets.json"
    output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output


def _install(prefix: Path, *, cwd: Path, timeout: float) -> None:
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in {"PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE"}
        and not key.upper().startswith("TRACEFORGE_")
    }
    command = [
        sys.executable,
        "-m",
        "venv",
        "--without-pip",
        str(prefix),
    ]
    result = _run(command, cwd=cwd, env=environment, timeout=timeout)
    if result.returncode != 0:
        detail = _sanitized(result.stderr or result.stdout).strip()
        raise RuntimeError(f"could not create temporary virtual environment ({result.returncode}): {detail}")

    install = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-deps",
        "--no-build-isolation",
        "--disable-pip-version-check",
        "--no-input",
        "--ignore-installed",
        "--prefix",
        str(prefix),
        str(ROOT),
    ]
    result = _run(install, cwd=cwd, env=environment, timeout=timeout)
    if result.returncode != 0:
        detail = _sanitized(result.stderr or result.stdout).strip()
        raise RuntimeError(f"pip install failed ({result.returncode}): {detail}")


def _profile(launcher: Path, python: Path, fixture: Path, *, cwd: Path, env: dict[str, str], timeout: float) -> dict:
    command = _launcher_command(launcher, python, "profile", str(fixture), "--format", "json")
    result = _run(command, cwd=cwd, env=env, timeout=timeout)
    if result.returncode != 0:
        detail = _sanitized(result.stderr or result.stdout).strip()
        raise RuntimeError(f"installed traceforge profile failed ({result.returncode}): {detail}")
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"installed profile did not return JSON: {_sanitized(result.stdout[-500:])}") from exc
    if not isinstance(value, dict):
        raise RuntimeError("installed profile returned a non-object JSON value")
    for key, expected in PROFILE_EXPECTED.items():
        if value.get(key) != expected:
            raise RuntimeError(f"profile {key} was {value.get(key)!r}, expected {expected!r}")
    return value


def _redacted_fixture(python: Path, site_packages: Path, fixture: Path, *, cwd: Path, env: dict[str, str], timeout: float) -> str:
    code = (
        "from pathlib import Path; import sys; "
        "sys.path.insert(0, sys.argv[1]); "
        "from traceforge.retrieval import redact; "
        "print(redact(Path(sys.argv[2]).read_text(encoding='utf-8')))"
    )
    command = [str(python), "-I", "-c", code, str(site_packages), str(fixture)]
    result = _run(command, cwd=cwd, env=env, timeout=timeout)
    if result.returncode != 0:
        detail = _sanitized(result.stderr or result.stdout).strip()
        raise RuntimeError(f"installed redaction check failed ({result.returncode}): {detail}")
    redacted = result.stdout
    if API_KEY in redacted or PASSWORD in redacted:
        raise RuntimeError("redaction output still contains a fixture credential")
    if "[REDACTED]" not in redacted:
        raise RuntimeError("redaction output has no [REDACTED] marker")
    try:
        parsed = json.loads(redacted)
    except json.JSONDecodeError as exc:
        raise RuntimeError("redaction changed the trace into invalid JSON") from exc
    if not isinstance(parsed, dict) or not isinstance(parsed.get("traceEvents"), list):
        raise RuntimeError("redaction output is not a trace document")
    return redacted


def _check(timeout: float) -> None:
    with tempfile.TemporaryDirectory(prefix="traceforge-ci-recovery-") as temporary:
        temp_root = Path(temporary)
        empty_cwd = temp_root / "empty-cwd"
        empty_cwd.mkdir()
        prefix = temp_root / "venv"
        _install(prefix, cwd=empty_cwd, timeout=timeout)
        python = _venv_python(prefix)
        package = _installed_package(prefix)
        launcher = _installed_launcher(prefix)
        environment = _child_environment(temp_root, package)
        fixture = _write_fixture(temp_root)
        profile = _profile(launcher, python, fixture, cwd=empty_cwd, env=environment, timeout=timeout)
        redacted = _redacted_fixture(python, package, fixture, cwd=empty_cwd, env=environment, timeout=timeout)
        print(
            "[smoke] installed profile: "
            + json.dumps(
                {key: profile[key] for key in ("span_count", "critical_path_duration_us", "critical_path")},
                ensure_ascii=False,
            )
        )
        print("[smoke] redacted trace sample:")
        print(redacted[:1200] + ("\n..." if len(redacted) > 1200 else ""))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test the installed TraceForge profile command")
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="timeout in seconds for each isolated subprocess (default: 120)",
    )
    args = parser.parse_args(argv)
    try:
        if args.timeout <= 0:
            raise ValueError("--timeout must be greater than zero")
        _check(args.timeout)
    except Exception as exc:
        print(f"[smoke] failed: {_sanitized(exc)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
