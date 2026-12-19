import os
import shutil
from pathlib import Path


def bash_executable():
    if os.name != "nt":
        return "bash"

    git_executable = shutil.which("git")
    install_roots = []
    if git_executable:
        install_roots.extend(
            parent for parent in Path(git_executable).resolve().parents
            if parent.name.casefold() == "git"
        )
    for variable in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(variable):
            install_roots.append(Path(os.environ[variable]) / "Git")

    for install_root in install_roots:
        for relative_path in (Path("bin") / "bash.exe", Path("usr") / "bin" / "bash.exe"):
            candidate = install_root / relative_path
            if candidate.is_file():
                return str(candidate)

    raise FileNotFoundError("Git for Windows Bash is required to replay generated curl commands")
