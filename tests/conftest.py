import os
import shutil
from pathlib import Path

import pytest


@pytest.fixture
def bash_executable():
    if os.name != "nt":
        executable = shutil.which("bash")
    else:
        candidates = []
        git_executable = shutil.which("git")
        if git_executable:
            git_path = Path(git_executable)
            git_root = git_path.parent.parent if git_path.parent.name.casefold() in {"cmd", "bin"} else git_path.parent
            candidates.extend((git_root / "bin" / "bash.exe", git_root / "usr" / "bin" / "bash.exe"))
        for variable in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            program_files = os.environ.get(variable)
            if program_files:
                git_root = Path(program_files) / "Git"
                candidates.extend((git_root / "bin" / "bash.exe", git_root / "usr" / "bin" / "bash.exe"))
        executable = next((str(candidate) for candidate in candidates if candidate.is_file()), None)

    if not executable:
        pytest.fail("Git Bash is required to replay generated cURL commands on Windows")
    return executable
