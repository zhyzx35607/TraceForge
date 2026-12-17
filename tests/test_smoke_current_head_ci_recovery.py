from contextlib import nullcontext
from subprocess import TimeoutExpired
from unittest.mock import Mock, call

import pytest

from scripts import smoke_current_head_ci_recovery as smoke
from scripts.smoke_current_head_ci_recovery import stop_process
from traceforge.request_replay import render_formats


def test_request_sends_unescaped_utf8_json(monkeypatch):
    response = Mock(status=201)
    response.read.return_value = b'{"accepted":1}'
    urlopen = Mock(return_value=nullcontext(response))
    monkeypatch.setattr(smoke, "urlopen", urlopen)

    result = smoke.request(
        "http://127.0.0.1:8710", "/api/example", method="PUT", body={"note": "检查数据库查询耗时"}
    )

    assert result == (201, b'{"accepted":1}')
    request = urlopen.call_args.args[0]
    assert request.data == '{"note": "检查数据库查询耗时"}'.encode()
    assert request.method == "PUT"
    assert request.get_header("Content-type") == "application/json"
    assert urlopen.call_args.kwargs == {"timeout": 5}


@pytest.mark.parametrize("executable", ["/usr/bin/curl", r"C:\Program Files\curl\bin\curl.exe"])
def test_curl_argv_preserves_generated_quoting_with_native_executable(monkeypatch, executable):
    which = Mock(return_value=executable)
    monkeypatch.setattr(smoke.shutil, "which", which)
    token = "fixture $ value ; & ' \" \\"
    command = render_formats({
        "method": "GET",
        "url": "http://127.0.0.1:8710/api/health",
        "query": [{"name": "search", "value": "订单 # 1"}],
        "headers": {"authorization": "Bearer ${API_TOKEN}", "x-note": "value's spaced # tag"},
        "expected_status": 200,
    })["curl"]

    arguments = smoke.curl_argv(command, {"API_TOKEN": token})

    which.assert_called_once_with("curl")
    assert arguments == [
        executable, "--request", "GET", "--url", "http://127.0.0.1:8710/api/health",
        "--url-query", "search=订单 # 1", "--header", f"authorization: Bearer {token}",
        "--header", "x-note: value's spaced # tag", "--write-out", r"\nHTTP %{http_code}\n",
    ]


def test_curl_argv_requires_an_installed_executable(monkeypatch):
    monkeypatch.setattr(smoke.shutil, "which", lambda _name: None)

    with pytest.raises(RuntimeError, match="curl is required"):
        smoke.curl_argv("curl --request GET", {})


def test_curl_argv_requires_a_generated_curl_command(monkeypatch):
    monkeypatch.setattr(smoke.shutil, "which", lambda _name: "/usr/bin/curl")

    with pytest.raises(RuntimeError, match="Generated replay is not a cURL command"):
        smoke.curl_argv("echo example", {})


def test_stop_process_terminates_and_waits_for_running_process():
    process = Mock()
    process.poll.return_value = None

    stop_process(process, timeout=2)

    process.terminate.assert_called_once_with()
    process.wait.assert_called_once_with(timeout=2)
    process.kill.assert_not_called()


def test_stop_process_waits_without_terminating_exited_process():
    process = Mock()
    process.poll.return_value = 0

    stop_process(process)

    process.terminate.assert_not_called()
    process.wait.assert_called_once_with(timeout=5)


def test_stop_process_kills_process_that_ignores_termination():
    process = Mock()
    process.poll.return_value = None
    process.wait.side_effect = [TimeoutExpired("traceforge", 3), 0]

    stop_process(process, timeout=3)

    process.terminate.assert_called_once_with()
    process.kill.assert_called_once_with()
    assert process.wait.call_args_list == [call(timeout=3), call(timeout=3)]
