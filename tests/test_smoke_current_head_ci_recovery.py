from subprocess import TimeoutExpired
from unittest.mock import Mock, call

from scripts.smoke_current_head_ci_recovery import stop_process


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
