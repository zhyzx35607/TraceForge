import shutil
import sys
from pathlib import Path

import pytest


@pytest.fixture
def bash_executable():
    if sys.platform == "win32":
        git = shutil.which("git")
        if not git:
            pytest.fail("Git for Windows is required to verify generated Bash replay commands")
        for directory in Path(git).resolve().parents:
            bash = directory / "bin" / "bash.exe"
            if bash.is_file():
                return str(bash)
        pytest.fail("Git for Windows Bash is required to verify generated replay commands")

    bash = shutil.which("bash")
    if not bash:
        pytest.fail("Bash is required to verify generated replay commands")
    return bash
