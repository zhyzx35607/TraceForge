import json
import os
import subprocess
import sys
from pathlib import Path


def _run_cli(tmp_path, args):
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root)}
    return subprocess.run([sys.executable, "-m", "traceforge", "join", *args], cwd=root, env=env,
                          capture_output=True, text=True, encoding="utf-8", check=False)


def test_join_cli_is_deterministic_and_reports_bad_and_unmatched_records(tmp_path):
    first = tmp_path / "first.jsonl"
    second = tmp_path / "second.jsonl"
    first.write_text('{"trace":" A ","span":1}\nBAD\n{"trace":"orphan","span":2}\n', encoding="utf-8")
    second.write_text('{"trace":"a","span":3}\n', encoding="utf-8")
    args = ["--input", f"left={first}", "--input", f"right={second}", "--key", "trace"]

    one = _run_cli(tmp_path, args)
    two = _run_cli(tmp_path, args)
    assert one.returncode == two.returncode == 0
    assert one.stdout.encode() == two.stdout.encode()
    records = [json.loads(line) for line in one.stdout.splitlines()]
    assert next(record for record in records if record["type"] == "joined")["quality"]["status"] == "matched"
    assert any(record["type"] == "unmatched" for record in records)
    assert any(record.get("code") == "malformed_jsonl" for record in records)


def test_join_cli_enforces_record_and_buffer_limits(tmp_path):
    first = tmp_path / "first.jsonl"
    second = tmp_path / "second.jsonl"
    first.write_text('{"trace":"one"}\n{"trace":"two"}\n', encoding="utf-8")
    second.write_text('{"trace":"one"}\n', encoding="utf-8")
    base = ["--input", f"left={first}", "--input", f"right={second}", "--key", "trace"]

    record_limited = _run_cli(tmp_path, [*base, "--max-records", "2"])
    assert record_limited.returncode == 2
    assert '"code":"join_failed"' in record_limited.stderr

    buffer_limited = _run_cli(tmp_path, [*base, "--max-buffered", "1"])
    assert buffer_limited.returncode == 2
    assert "buffer limit exceeded" in buffer_limited.stderr
