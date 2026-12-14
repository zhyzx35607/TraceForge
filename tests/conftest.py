import os
import shutil
import sys
from pathlib import Path

import pytest


def _replay_shell() -> str:
    if sys.platform != "win32":
        return shutil.which("bash") or "bash"

    install_roots = [
        Path(os.environ[name])
        for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
        if os.environ.get(name)
    ]
    candidates = [
        root / relative_path
        for root in install_roots
        for relative_path in (
            "Git/bin/bash.exe",
            "Git/usr/bin/bash.exe",
            "Programs/Git/bin/bash.exe",
        )
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    raise FileNotFoundError("Git Bash is required to execute the generated curl replay on Windows")


@pytest.fixture
def replay_shell() -> str:
    return _replay_shell()
