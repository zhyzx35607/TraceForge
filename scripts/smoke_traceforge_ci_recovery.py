"""Verify a temporary install, its profile entry point, and trace redaction."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "traces" / "agent-workflow.json"
API_KEY = "traceforge-ci-api-key"
PASSWORD = "traceforge-ci-password"
EXPECTED_PROFILE = {
    "span_count": 4,
    "critical_path_duration_us": 220,
    "critical_path": ["root", "plan", "model"],
}


def _run(command: list[str], *, cwd: Path, env: dict[str, str], timeout: float) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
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
        raise RuntimeError(f"{command[0]} timed out after {timeout:g}s") from exc
    if result.returncode:
        detail = (result.stderr or result.stdout).replace(API_KEY, "[REDACTED]").replace(PASSWORD, "[REDACTED]")
        raise RuntimeError(f"{command[0]} exited {result.returncode}: {detail.strip()[-1200:]}")
    return result


def _installed_paths(prefix: Path) -> tuple[Path, Path, Path]:
    packages = list(prefix.rglob("traceforge/__init__.py"))
    launchers = [
        path
        for path in prefix.rglob("*")
        if path.is_file() and path.name.casefold() in {"traceforge", "traceforge.exe", "traceforge-script.py"}
    ]
    python_paths = [prefix / "Scripts" / "python.exe", prefix / "bin" / "python"]
    if not packages or not launchers:
        raise RuntimeError("temporary installation is missing the package or console entry point")
    python = next((path for path in python_paths if path.is_file()), None)
    if python is None:
        raise RuntimeError("temporary virtual environment has no Python executable")
    package = packages[0].parent.parent
    launcher = min(launchers, key=lambda path: (path.suffix.casefold() != ".exe", str(path)))
    return package, launcher, python


def _launcher_command(launcher: Path, python: Path, *arguments: str) -> list[str]:
    if launcher.suffix.casefold() == ".exe" or os.access(launcher, os.X_OK):
        return [str(launcher), *arguments]
    return [str(python), str(launcher), *arguments]


def _environment(temp_root: Path, package: Path) -> dict[str, str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in {"PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE"}
        and not key.upper().startswith("TRACEFORGE_")
    }
    environment.update(
        {
            "PYTHONNOUSERSITE": "1",
            "PYTHONPATH": str(package),
            "TMPDIR": str(temp_root),
            "TEMP": str(temp_root),
            "TMP": str(temp_root),
            "HOME": str(temp_root),
            "USERPROFILE": str(temp_root),
        }
    )
    return environment


def _fixture(temp_root: Path) -> Path:
    document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    arguments = document["traceEvents"][0].setdefault("args", {})
    arguments.update({"api_key": API_KEY, "password": PASSWORD})
    path = temp_root / "trace-with-fixture-credentials.json"
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return path


def _check(timeout: float) -> None:
    with tempfile.TemporaryDirectory(prefix="traceforge-ci-recovery-") as temporary:
        temp_root = Path(temporary)
        cwd = temp_root / "empty-cwd"
        cwd.mkdir()
        prefix = temp_root / "venv"
        environment = _environment(temp_root, temp_root)
        _run([sys.executable, "-m", "venv", "--without-pip", str(prefix)], cwd=cwd, env=environment, timeout=timeout)
        _run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--disable-pip-version-check",
                "--no-input",
                "--ignore-installed",
                "--prefix",
                str(prefix),
                str(ROOT),
            ],
            cwd=cwd,
            env=environment,
            timeout=timeout,
        )
        package, launcher, python = _installed_paths(prefix)
        environment = _environment(temp_root, package)
        fixture = _fixture(temp_root)

        profile_result = _run(
            _launcher_command(launcher, python, "profile", str(fixture), "--format", "json"),
            cwd=cwd,
            env=environment,
            timeout=timeout,
        )
        profile = json.loads(profile_result.stdout)
        if any(profile.get(key) != expected for key, expected in EXPECTED_PROFILE.items()):
            raise RuntimeError(f"installed profile returned unexpected results: {profile}")

        code = (
            "from pathlib import Path; import sys; sys.path.insert(0, sys.argv[1]); "
            "from traceforge.retrieval import redact; "
            "print(redact(Path(sys.argv[2]).read_text(encoding='utf-8')))"
        )
        result = _run(
            [str(python), "-I", "-c", code, str(package), str(fixture)],
            cwd=cwd,
            env=environment,
            timeout=timeout,
        )
        if API_KEY in result.stdout or PASSWORD in result.stdout or "[REDACTED]" not in result.stdout:
            raise RuntimeError("installed redactor did not remove the fixture credentials")
        redacted = json.loads(result.stdout)
        if not isinstance(redacted, dict) or not isinstance(redacted.get("traceEvents"), list):
            raise TypeError("installed redactor returned invalid trace JSON")
        print(f"[smoke] installed profile: {json.dumps(profile, ensure_ascii=False)}")
        print("[smoke] installed redactor removed fixture credentials from valid trace JSON")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test an isolated TraceForge installation")
    parser.add_argument("--timeout", type=float, default=120.0, help="timeout in seconds per subprocess")
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero")
    try:
        _check(args.timeout)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"[smoke] failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
