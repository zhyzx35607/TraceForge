import shutil
import sys
from pathlib import Path

import pytest


@pytest.fixture
def bash_executable():
    if sys.platform == "win32":
        git_executable = shutil.which("git")
        assert git_executable, "验证生成的 POSIX curl 回放命令需要安装 Git for Windows"
        git_directory = Path(git_executable).resolve().parent
        for git_root in (git_directory.parent, git_directory.parent.parent):
            executable = git_root / "bin" / "bash.exe"
            if executable.is_file():
                return str(executable)
        pytest.fail("找不到 Git Bash，请确认已完整安装 Git for Windows")

    executable = shutil.which("bash")
    assert executable, "验证生成的 POSIX curl 回放命令需要安装 Bash"
    return executable
