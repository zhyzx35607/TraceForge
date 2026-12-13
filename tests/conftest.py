import os
from pathlib import Path

import pytest


@pytest.fixture
def bash_executable() -> str:
    """Use Git Bash on Windows rather than the System32 WSL launcher."""
    if os.name != "nt":
        return "bash"

    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        if not os.environ.get(key):
            continue
        candidate = Path(os.environ[key]) / "Git" / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    pytest.fail("Git Bash was not found in the standard Windows installation directories")
