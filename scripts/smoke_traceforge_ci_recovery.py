"""Smoke-test the installed TraceForge command in an isolated temporary prefix.

The fixture and the command are both local. This check does not contact a model
provider and should be treated as an offline replay of the profile operation.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from urllib import error as urllib_error
from urllib import request as urllib_request
from pathlib import Path
from typing import Sequence


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "traces" / "agent-workflow.json"
OTLP_FIXTURE = ROOT / "examples" / "traces" / "investigation-sample.json"
OTLP_TRACE_ID = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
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
        raise RuntimeError(f"command timed out after {timeout:g}s: {command[0]}") from exc
    if result.returncode:
        detail = _sanitized(result.stderr or result.stdout).strip()
        raise RuntimeError(f"{command[0]} exited {result.returncode}: {detail[-1200:]}")
    return result


def _installed_paths(prefix: Path) -> tuple[Path, Path, Path]:
    packages = sorted(prefix.rglob("traceforge/__init__.py"))
    launchers = sorted(
        path
        for path in prefix.rglob("*")
        if path.is_file() and path.name.casefold() in {"traceforge", "traceforge.exe", "traceforge-script.py"}
    )
    python_paths = (
        prefix / "Scripts" / "python.exe",
        prefix / "Scripts" / "python",
        prefix / "bin" / "python.exe",
        prefix / "bin" / "python",
    )
    if not packages or not launchers:
        raise RuntimeError("pip install did not produce the package or console entry point")
    python = next((path for path in python_paths if path.is_file()), None)
    if python is None:
        raise RuntimeError("temporary virtual environment has no Python executable")
    package = packages[0].parent.parent
    # Windows creates traceforge.exe and traceforge-script.py together. Prefer
    # the executable there, while still supporting POSIX's executable script.
    launcher = min(launchers, key=lambda path: (path.suffix.casefold() != ".exe", str(path)))
    return package, launcher, python


def _launcher_command(launcher: Path, python: Path, *arguments: str) -> list[str]:
    if launcher.suffix.casefold() == ".exe":
        return [str(launcher), *arguments]
    # Running the generated script with the installed interpreter avoids its
    # shebang selecting the host interpreter and keeps the check isolated.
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
            "TRACEFORGE_DATA_DIR": str(temp_root / "traceforge-data"),
            "TRACEFORGE_DEMO_ONLY": "1",
        }
    )
    return environment


def _fixture(temp_root: Path) -> Path:
    if not FIXTURE.is_file():
        raise RuntimeError(f"trace fixture is missing: {FIXTURE}")
    try:
        document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"could not read trace fixture: {_sanitized(exc)}") from exc
    events = document.get("traceEvents") if isinstance(document, dict) else None
    if not isinstance(events, list) or not events or not isinstance(events[0], dict):
        raise RuntimeError("trace fixture has no traceEvents list")
    arguments = events[0].setdefault("args", {})
    if not isinstance(arguments, dict):
        raise RuntimeError("first trace event has invalid args")
    arguments.update({"api_key": API_KEY, "password": PASSWORD})
    path = temp_root / "trace-with-fixture-credentials.json"
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return path


def _otlp_fixture(temp_root: Path) -> Path:
    """Copy the OTLP fixture and add values that must be redacted on import."""
    if not OTLP_FIXTURE.is_file():
        raise RuntimeError(f"OTLP trace fixture is missing: {OTLP_FIXTURE}")
    try:
        document = json.loads(OTLP_FIXTURE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"could not read OTLP trace fixture: {_sanitized(exc)}") from exc
    try:
        span = document["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
        attributes = span["attributes"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("OTLP trace fixture has no first span attributes") from exc
    if not isinstance(attributes, list):
        raise RuntimeError("OTLP trace fixture has invalid first span attributes")
    attributes.extend(
        [
            {"key": "http.request.method", "value": {"stringValue": "POST"}},
            {
                "key": "http.request.url",
                "value": {"stringValue": "https://checkout.example.test/checkout"},
            },
            {
                "key": "http.request.header.authorization",
                "value": {"stringValue": f"Bearer {API_KEY}"},
            },
            {
                "key": "http.request.header.content-type",
                "value": {"stringValue": "application/json"},
            },
            {
                "key": "http.request.body",
                "value": {"stringValue": json.dumps({"password": PASSWORD}, separators=(",", ":"))},
            },
        ]
    )
    path = temp_root / "otlp-trace-with-fixture-credentials.json"
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return path


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
    timeout: float,
) -> tuple[int, object]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib_request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib_request.urlopen(request, timeout=timeout) as response:
            status = int(response.status)
            raw = response.read()
    except urllib_error.HTTPError as exc:
        detail = _sanitized(exc.read().decode("utf-8", "replace")).strip()
        raise RuntimeError(f"{method} {url} returned HTTP {exc.code}: {detail[-1000:]}") from exc
    except (urllib_error.URLError, OSError, TimeoutError) as exc:
        raise RuntimeError(f"{method} {url} failed: {_sanitized(exc)}") from exc
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"{method} {url} returned invalid JSON") from exc
    return status, parsed


def _server_diagnostic(log_path: Path) -> str:
    try:
        detail = log_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError as exc:
        detail = str(exc)
    return _sanitized(detail[-2000:])


def _wait_for_health(server: subprocess.Popen[bytes], url: str, log_path: Path, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    last_error = "no response"
    while True:
        return_code = server.poll()
        if return_code is not None:
            detail = _server_diagnostic(log_path)
            raise RuntimeError(f"serve exited {return_code} before health check: {detail}")
        try:
            status, payload = _http_json(url, timeout=min(2.0, max(0.1, timeout)))
            if status == 200 and isinstance(payload, dict) and payload.get("status") == "ok":
                return payload
            last_error = f"unexpected health response {status}: {_sanitized(payload)}"
        except RuntimeError as exc:
            last_error = _sanitized(exc)
        if time.monotonic() >= deadline:
            detail = _server_diagnostic(log_path)
            raise RuntimeError(f"serve health check timed out: {last_error}; {detail}")
        time.sleep(min(0.1, max(0.01, deadline - time.monotonic())))


def _stop_server(server: subprocess.Popen[bytes], timeout: float) -> None:
    if server.poll() is not None:
        return
    server.terminate()
    try:
        server.wait(timeout=max(1.0, min(timeout, 10.0)))
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait(timeout=max(1.0, min(timeout, 10.0)))


def _check(timeout: float) -> None:
    with tempfile.TemporaryDirectory(prefix="traceforge-ci-recovery-") as temporary:
        temp_root = Path(temporary)
        cwd = temp_root / "empty-cwd"
        cwd.mkdir()
        prefix = temp_root / "venv"
        environment = _environment(temp_root, temp_root)
        _run(
            [sys.executable, "-m", "venv", "--system-site-packages", "--without-pip", str(prefix)],
            cwd=cwd,
            env=environment,
            timeout=timeout,
        )
        _run(
            [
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
        try:
            profile = json.loads(profile_result.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"installed profile did not return JSON: {_sanitized(profile_result.stdout[-500:])}") from exc
        if not isinstance(profile, dict):
            raise RuntimeError("installed profile returned a non-object JSON value")
        for key, expected in PROFILE_EXPECTED.items():
            if profile.get(key) != expected:
                raise RuntimeError(f"profile {key} was {_sanitized(profile.get(key))}, expected {_sanitized(expected)}")

        print(
            "[smoke] installed profile: "
            + json.dumps({key: profile[key] for key in PROFILE_EXPECTED}, ensure_ascii=False)
        )

        otlp_fixture = _otlp_fixture(temp_root)
        payload = json.loads(otlp_fixture.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise RuntimeError("OTLP fixture is not a JSON object")
        port = _free_port()
        base_url = f"http://127.0.0.1:{port}"
        log_path = temp_root / "serve.log"
        log = log_path.open("wb")
        server: subprocess.Popen[bytes] | None = None
        try:
            server = subprocess.Popen(
                _launcher_command(launcher, python, "serve", "--host", "127.0.0.1", "--port", str(port)),
                cwd=cwd,
                env=environment,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            health = _wait_for_health(server, f"{base_url}/api/health", log_path, timeout)
            print("[smoke] installed serve health: " + json.dumps({"status": health.get("status")}, ensure_ascii=False))

            import_status, imported = _http_json(
                f"{base_url}/api/traces/import",
                method="POST",
                payload=payload,
                timeout=timeout,
            )
            if import_status != 201 or not isinstance(imported, dict):
                raise RuntimeError(f"trace import returned unexpected response {import_status}")
            accepted = imported.get("accepted")
            if not isinstance(accepted, int) or accepted <= 0:
                raise RuntimeError(f"trace import accepted count was {_sanitized(accepted)}")
            print(
                "[smoke] installed HTTP import: "
                + json.dumps(
                    {key: imported.get(key) for key in ("accepted", "rejected", "import_id")},
                    ensure_ascii=False,
                )
            )

            trace_status, trace = _http_json(
                f"{base_url}/api/traces/{OTLP_TRACE_ID}",
                timeout=timeout,
            )
            if trace_status != 200 or not isinstance(trace, dict) or not isinstance(trace.get("spans"), list):
                raise RuntimeError(f"trace details returned unexpected response {trace_status}")
            trace_text = json.dumps(trace, ensure_ascii=False)
            if API_KEY in trace_text or PASSWORD in trace_text:
                raise RuntimeError("HTTP trace details exposed fixture credentials")
            if "${API_TOKEN}" not in trace_text or "${PASSWORD}" not in trace_text:
                raise RuntimeError("HTTP trace details did not include expected redaction placeholders")
            print("[smoke] installed HTTP trace redaction: fixture credentials removed with ${API_TOKEN}/${PASSWORD}")
        finally:
            if server is not None:
                _stop_server(server, timeout)
            log.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test installed TraceForge profile, serve, and HTTP trace import")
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
