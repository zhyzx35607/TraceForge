import os
import shutil
from pathlib import Path


def bash_executable():
    if os.name != "nt":
        executable = shutil.which("bash")
        if executable:
            return executable
        raise FileNotFoundError("bash is required to execute the generated curl command")

    candidates = []
    git_executable = shutil.which("git")
    if git_executable:
        git_root = Path(git_executable).resolve().parent.parent
        candidates.extend((git_root / "bin" / "bash.exe", git_root / "usr" / "bin" / "bash.exe"))
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        install_root = os.environ.get(variable)
        if install_root:
            candidates.extend((
                Path(install_root) / "Git" / "bin" / "bash.exe",
                Path(install_root) / "Git" / "usr" / "bin" / "bash.exe",
            ))

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise FileNotFoundError("Git for Windows bash.exe is required to execute the generated curl command")
