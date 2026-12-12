import os
import shutil
import sys
from pathlib import Path

import pytest


@pytest.fixture
def git_bash():
    if sys.platform != "win32":
        bash = shutil.which("bash")
        if bash:
            return bash
        pytest.fail("bash is required to execute the generated curl command")

    candidates = []
    git = shutil.which("git")
    if git:
        candidates.extend(parent / "bin" / "bash.exe" for parent in Path(git).parents if parent.name.lower() == "git")
    candidates.extend(
        Path(program_files) / "Git" / "bin" / "bash.exe"
        for program_files in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"))
        if program_files
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    pytest.fail("Git Bash is required to execute the generated curl command on Windows")
