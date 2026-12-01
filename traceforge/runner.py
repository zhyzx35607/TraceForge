from __future__ import annotations

import argparse
import configparser
import difflib
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import uuid
from collections import Counter
from collections.abc import Callable
from pathlib import Path, PurePosixPath, PureWindowsPath

from .observers.multilang import FRAMEWORKS as MULTILANG_FRAMEWORKS
from .retrieval import is_denied_path, redact, safe_path

OUTPUT_LIMIT = 24000
DIFF_LIMIT = 100000
REPORT_LIMIT = 500_000
OBSERVER_LIMITATION = '测试报告由仓库外观察器核验。受测程序与框架共享运行环境，报告不具备密码学证明。'
IMPLEMENTATION_SUFFIXES = {
    '.py', '.js', '.ts', '.tsx', '.jsx', '.mjs', '.cjs', '.go', '.rs', '.java', '.cs',
    '.c', '.cc', '.cpp', '.h', '.hpp', '.rb', '.php', '.swift', '.kt', '.vue', '.svelte',
    '.sql', '.sh', '.html', '.css', '.scss', '.ex', '.exs',
}
_WINDOWS_TOOLCHAIN_ENV = {
    'PATH', 'LIB', 'LIBPATH', 'INCLUDE', 'VCTOOLSINSTALLDIR', 'VCINSTALLDIR', 'VSINSTALLDIR',
    'VISUALSTUDIOVERSION', 'WINDOWSSDKDIR', 'WINDOWSSDKVERSION', 'WINDOWSSDKLIBVERSION',
    'WINDOWSSDKBINPATH', 'WINDOWSSDKVERBINPATH', 'UNIVERSALCRTSDKDIR', 'UCRTVERSION',
    'VSCMD_ARG_TGT_ARCH', 'VSCMD_ARG_HOST_ARCH', 'VSCMD_ARG_APP_PLAT', 'VSCMD_VER', 'PLATFORM',
}


class VerificationError(ValueError):
    def __init__(self, message: str, *, fault_type: str = 'validation'):
        super().__init__(message)
        self.fault_type = fault_type


class VerificationCancelled(VerificationError):
    pass


def _linked(path: Path) -> bool:
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def validate_patch(root: Path, patch: dict) -> Path:
    raw = patch.get('path', '')
    normalized = raw.replace('\\', '/')
    parts = PurePosixPath(normalized).parts
    if (not raw or '\x00' in raw or ':' in raw or PureWindowsPath(raw).is_absolute()
            or PurePosixPath(normalized).is_absolute() or '..' in parts or not parts):
        raise VerificationError('补丁路径必须是仓库内的相对路径')
    lower = [x.casefold() for x in parts]
    name = lower[-1]
    if (any(x in {'test', 'tests', '__tests__', 'spec', 'specs', '__snapshots__'} for x in lower)
            or name.startswith(('test_', 'test.'))
            or re.search(r'(^|[._-])(test|spec)([._-]|$)', name)
            or name.endswith(('_test.py', '_test.go', '.lock', '-lock.json', '.snap'))
            or name in {'poetry.lock', 'uv.lock', 'requirements.lock', 'cargo.lock', 'go.sum',
                        'conftest.py', 'setup.py', 'sitecustomize.py', 'usercustomize.py', 'pytest.py', 'unittest.py'}
            or any(name.startswith(prefix) for prefix in ('jest.config.', 'vitest.config.',
                                                          'playwright.config.', 'karma.conf.', 'vite.config.',
                                                          'vitest.workspace.', 'vitest.setup.'))):
        raise VerificationError('禁止修改测试、快照断言或锁文件')
    if Path(name).suffix not in IMPLEMENTATION_SUFFIXES:
        raise VerificationError('补丁必须修改支持的实现或配置文件')
    try:
        target = safe_path(root, raw)
    except (ValueError, OSError) as exc:
        raise VerificationError(f'不安全的补丁路径：{raw}') from exc
    before, after = patch.get('before'), patch.get('after')
    if not isinstance(before, str) or not before or not isinstance(after, str) or before == after:
        raise VerificationError('补丁必须包含不同的非空原文与替换文本')
    if max(len(before), len(after)) > 30000 or '\x00' in before + after:
        raise VerificationError('补丁内容超出限制')
    if redact(before) != before or redact(after) != after:
        raise VerificationError('禁止在补丁中读取或写入凭据内容')
    text = target.read_bytes().decode('utf-8')
    # RepositoryIndex returns universal newlines; normalize for exact matching across OSes.
    text = text.replace('\r\n', '\n')
    if text.count(before) != 1:
        raise VerificationError(f'{raw} 中待替换文本必须恰好出现一次')
    return target


def repository_manifest(root: Path, settings) -> dict[str, str]:
    root = root.resolve(strict=True)
    manifest = {}
    for directory, dirs, filenames in os.walk(root, followlinks=False):
        base = Path(directory)
        dirs[:] = sorted(d for d in dirs if not is_denied_path((base / d).relative_to(root))
                         and not _linked(base / d))
        for name in sorted(filenames):
            path = base / name
            relative = path.relative_to(root).as_posix()
            if is_denied_path(relative) or _linked(path) or not path.is_file():
                continue
            if path.stat().st_size > settings.max_file_bytes:
                raise VerificationError(f'快照文件过大：{relative}；请调整边界或明确排除该文件')
            data = path.read_bytes()
            if b'\x00' in data:
                continue
            try:
                data.decode('utf-8')
            except UnicodeDecodeError:
                continue
            manifest[relative] = hashlib.sha256(data).hexdigest()
            if len(manifest) > settings.max_files:
                raise VerificationError('仓库超过快照文件数量预算')
    return manifest


def _snapshot(root: Path, destination: Path, manifest: dict[str, str]) -> None:
    for relative, expected in manifest.items():
        source = safe_path(root, relative)
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise VerificationError(f'审批后源文件已改变：{relative}')
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(stat.S_IMODE(source.stat().st_mode) | stat.S_IRUSR | stat.S_IWUSR)


def clean_environment(workspace: Path) -> dict[str, str]:
    # Do not inherit tokens, proxy credentials, cloud credentials or Python injection settings.
    allowed = {'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'SYSTEMDRIVE'}
    if sys.platform == 'win32':
        # MSVC's linker needs these paths and selectors from the Visual Studio developer
        # environment to find the Windows SDK libraries (for example ucrt.lib).
        allowed.update(_WINDOWS_TOOLCHAIN_ENV)
    # Normalize names because a plain dict is case-sensitive even though
    # Windows environment-variable names are not.
    result = {key.upper(): value for key, value in os.environ.items() if key.upper() in allowed}
    required_msvc_settings = {'LIB', 'INCLUDE', 'LIBPATH', 'VCTOOLSINSTALLDIR', 'WINDOWSSDKDIR'}
    if sys.platform == 'win32':
        # Hosted Windows images may expose the Visual Studio environment through
        # the vcvarsall activation script. Invoke it when the inherited process
        # environment is incomplete; retain only the allowlisted toolchain keys.
        if not all(result.get(key, '').strip() for key in required_msvc_settings):
            activated = _msvc_environment()
            if activated.get('PATH'):
                activated['PATH'] = activated['PATH'] + os.pathsep + result.get('PATH', '')
            result.update(activated)
        # Some toolchains (notably Cargo's MSVC linker) need PATH additions
        # discovered from vcvars even when the required SDK variables exist.
        if os.name == 'nt' and (not result.get('PATH') or not any(
                segment.casefold().endswith(('\\hostx64\\x64', '\\bin'))
                for segment in result['PATH'].split(os.pathsep))):
            activated = _msvc_environment()
            if activated.get('PATH'):
                result['PATH'] = activated['PATH'] + os.pathsep + result.get('PATH', '')
    home = workspace / '.traceforge-home'
    home.mkdir(exist_ok=True)
    result.update({'HOME': str(home), 'USERPROFILE': str(home), 'TMP': str(home), 'TEMP': str(home),
                   'TMPDIR': str(home), 'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1',
                   'PYTHONIOENCODING': 'utf-8', 'PYTHONUNBUFFERED': '1', 'LANG': 'C.UTF-8',
                   'LC_ALL': 'C.UTF-8', 'CI': '1', 'GIT_CONFIG_NOSYSTEM': '1',
                   'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_TERMINAL_PROMPT': '0'})
    return result


def _msvc_environment() -> dict[str, str]:
    """Load the Visual Studio x64 build variables when the caller lacks them."""
    program_files = [os.environ.get('ProgramFiles(x86)'), os.environ.get('ProgramFiles'),
                     r'C:\Program Files (x86)', r'C:\Program Files']
    vswhere = next((Path(root) / 'Microsoft Visual Studio' / 'Installer' / 'vswhere.exe'
                    for root in program_files if root and
                    (Path(root) / 'Microsoft Visual Studio' / 'Installer' / 'vswhere.exe').is_file()), None)
    installations = []
    if vswhere is not None:
        try:
            found = subprocess.run(
                [str(vswhere), '-latest', '-products', '*', '-property', 'installationPath'],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=15, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            found = None
        if found is not None and found.returncode == 0:
            installations.extend(Path(line.strip()) for line in found.stdout.splitlines() if line.strip())

    # Some hosted images expose the compiler on PATH but omit the VS metadata
    # query result. Its standard installation layout still identifies the
    # matching developer environment without relying on a guessed VS version.
    linker = shutil.which('link.exe')
    if linker:
        for parent in Path(linker).parents:
            if parent.name.casefold() == 'vc':
                installations.insert(0, parent.parent)
                break

    vcvars_candidates = []
    for installation in installations:
        vcvars_candidates.extend((installation / 'VC' / 'Auxiliary' / 'Build' / 'vcvars64.bat',
                                  installation / 'Common7' / 'Tools' / 'VsDevCmd.bat'))
    required = ('LIB', 'INCLUDE', 'LIBPATH', 'VCTOOLSINSTALLDIR', 'WINDOWSSDKDIR')
    for vcvars in dict.fromkeys(vcvars_candidates):
        if not vcvars.is_file() or any(char in str(vcvars) for char in '&|<>^()%!\r\n"'):
            continue
        arguments = ' x64' if vcvars.name.casefold() == 'vcvars64.bat' else ' -arch=x64 -host_arch=x64'
        command = f'call "{vcvars}"{arguments} >nul && set'
        try:
            variables = subprocess.run(
                ['cmd.exe', '/d', '/u', '/c', command], capture_output=True, timeout=30, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if variables.returncode != 0:
            continue
        output = variables.stdout
        if isinstance(output, bytes):
            # cmd /u usually emits UTF-16LE, but hosted runner versions differ
            # in how redirected output is encoded. Detect it instead of
            # silently interpreting an ANSI `set` listing as UTF-16 text.
            encoding = 'utf-16le' if b'\x00' in output[:256] else 'utf-8'
            output = output.decode(encoding, errors='replace')
        result = {}
        for line in output.lstrip('\ufeff').splitlines():
            if '=' not in line:
                continue
            key, value = line.split('=', 1)
            if key.upper() in _WINDOWS_TOOLCHAIN_ENV:
                result[key.upper()] = value
        normalized = {key.upper(): value for key, value in result.items()}
        if all(normalized.get(key, '').strip() for key in required):
            return result

    # A few hosted images install the compiler and SDK but their developer
    # command scripts fail to initialize from a non-interactive child process.
    # Construct the x64 search paths from the installed, versioned toolchain
    # directories as a deterministic fallback; never guess an SDK version.
    for installation in installations:
        msvc_root = installation / 'VC' / 'Tools' / 'MSVC'
        msvc_versions = sorted((path for path in msvc_root.iterdir() if path.is_dir()), reverse=True) \
            if msvc_root.is_dir() else []
        if not msvc_versions:
            continue
        msvc = msvc_versions[0]
        sdk_roots = [Path(root) / 'Windows Kits' / '10' for root in program_files if root]
        sdk_roots.extend((Path(r'C:\Program Files (x86)') / 'Windows Kits' / '10',
                          Path(r'C:\Program Files') / 'Windows Kits' / '10'))
        for sdk in dict.fromkeys(sdk_roots):
            sdk_lib = sdk / 'Lib'
            sdk_versions = sorted((path for path in sdk_lib.iterdir() if path.is_dir()), reverse=True) \
                if sdk_lib.is_dir() else []
            sdk_version = next((path for path in sdk_versions
                                if all((path / part / 'x64').is_dir() for part in ('um', 'ucrt'))), None)
            if sdk_version is None:
                continue
            vc_bin = msvc / 'bin' / 'HostX64' / 'x64'
            result = {
                'PATH': str(vc_bin),
                'LIB': os.pathsep.join(str(path) for path in (
                    msvc / 'lib' / 'x64', sdk_version / 'um' / 'x64', sdk_version / 'ucrt' / 'x64')),
                'INCLUDE': os.pathsep.join(str(path) for path in (
                    msvc / 'include', sdk / 'Include' / sdk_version.name / 'shared',
                    sdk / 'Include' / sdk_version.name / 'um', sdk / 'Include' / sdk_version.name / 'ucrt')),
                'LIBPATH': os.pathsep.join(str(path) for path in (
                    msvc / 'lib' / 'x64', sdk_version / 'um' / 'x64', sdk_version / 'ucrt' / 'x64')),
                'VCTOOLSINSTALLDIR': str(msvc) + os.sep,
                'WINDOWSSDKDIR': str(sdk) + os.sep,
                'WINDOWSSDKVERSION': sdk_version.name + os.sep,
            }
            if all(Path(value.rstrip('\\/')).is_dir() for value in result['LIB'].split(os.pathsep)):
                return result
    return {}


def _snapshot_unchanged(snapshot: Path, hashes: dict[str, str], settings) -> bool:
    try:
        return repository_manifest(snapshot, settings) == hashes
    except (OSError, ValueError):
        return False


def _kill_tree(process: subprocess.Popen) -> None:
    if os.name == 'nt':
        try:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True,
                           timeout=10, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=False)
        except (OSError, subprocess.TimeoutExpired):
            if process.poll() is None:
                process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()


def _execute(command: list[str], workspace: Path, timeout: float,
             cancelled: Callable[[], bool], *, environment: dict[str, str] | None = None) -> dict:
    started = time.monotonic()
    streams: dict[str, bytearray] = {'stdout': bytearray(), 'stderr': bytearray()}
    truncated = {'stdout': False, 'stderr': False}
    process = subprocess.Popen(command, cwd=workspace, env=environment or clean_environment(workspace), shell=False,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               start_new_session=os.name != 'nt',
                               creationflags=(getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                                              | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
                               if os.name == 'nt' else 0)

    def drain(name, stream):
        while data := stream.read(4096):
            capacity = OUTPUT_LIMIT - len(streams[name])
            streams[name].extend(data[:max(0, capacity)])
            truncated[name] |= len(data) > capacity
        stream.close()

    readers = [threading.Thread(target=drain, args=(name, getattr(process, name)), daemon=True)
               for name in streams]
    for reader in readers:
        reader.start()
    timed_out = was_cancelled = False
    try:
        while process.poll() is None:
            was_cancelled = cancelled()
            timed_out = time.monotonic() - started >= timeout
            if timed_out or was_cancelled:
                _kill_tree(process)
                break
            time.sleep(0.04)
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            _kill_tree(process)
        for reader in readers:
            reader.join(timeout=2)
    if was_cancelled:
        raise VerificationCancelled('验证已取消')
    result = {name: redact(bytes(value).decode('utf-8', errors='replace'))[:OUTPUT_LIMIT]
              + ('\n[output truncated]' if truncated[name] else '') for name, value in streams.items()}
    result.update(exit_code=124 if timed_out else process.returncode,
                  duration_ms=round((time.monotonic() - started) * 1000), timed_out=timed_out)
    if timed_out:
        result['stderr'] += '\n测试执行超时，已终止进程树。'
    return result


def _docker_command(project: dict, snapshot: Path, settings, name: str, *,
                    observer_dir: Path | None = None, reports_dir: Path | None = None,
                    readonly_snapshot: bool = False) -> list[str]:
    mounts = []
    if observer_dir is not None:
        mounts.extend(['--mount', f'type=bind,source={observer_dir.resolve()},target=/traceforge-observer,readonly'])
    if reports_dir is not None:
        mounts.extend(['--mount', f'type=bind,source={reports_dir.resolve()},target=/traceforge-reports'])
    workspace_mount = f'type=bind,source={snapshot.resolve()},target=/workspace'
    workspace_env = ['--env', 'HOME=/workspace/.traceforge-home', '--env', 'TMPDIR=/workspace/.traceforge-home']
    if readonly_snapshot:
        workspace_mount += ',readonly'
        workspace_env = ['--env', 'HOME=/traceforge-reports', '--env', 'TMPDIR=/traceforge-reports',
                         '--env', 'GOCACHE=/traceforge-reports/go-cache',
                         '--env', 'CARGO_HOME=/traceforge-reports/cargo-home',
                         '--env', 'CARGO_TARGET_DIR=/traceforge-reports/target']
    return ['docker', 'run', '--rm', '--name', name, '--network', 'none', '--read-only',
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--memory', '512m',
            '--memory-swap', '512m', '--cpus', '1', '--pids-limit', '128', '--user', '65534:65534',
            '--mount', workspace_mount, *mounts, '--workdir', '/workspace', *workspace_env,
            '--env', 'PATH=/usr/lib/go-1.22/bin:/usr/local/bin:/usr/bin:/bin',
            '--env', 'PYTHONDONTWRITEBYTECODE=1',
            '--env', 'PYTHONNOUSERSITE=1', '--env', 'PYTHONUNBUFFERED=1', settings.docker_image,
            *project['test_command']]


def _test_invocation(command: list[str], *, docker: bool = False) -> tuple[str | None, str, list[str]]:
    executable = Path(command[0]).name.casefold()
    python_name = bool(re.fullmatch(r'(?:python|python3|python3\.\d+|pypy3?)(?:\.exe)?', executable))
    if python_name and len(command) >= 3 and command[1] == '-m' and command[2] in {'unittest', 'pytest'}:
        framework, interpreter, arguments = command[2], command[0], command[3:]
    elif executable in {'pytest', 'pytest.exe', 'py.test', 'py.test.exe'}:
        framework, arguments = 'pytest', command[1:]
        if docker:
            interpreter = 'python'
        elif Path(command[0]).is_absolute():
            sibling = Path(command[0]).with_name('python.exe' if os.name == 'nt' else 'python')
            interpreter = str(sibling) if sibling.is_file() else sys.executable
        else:
            interpreter = sys.executable
    elif executable in {'node', 'node.exe'} and command[1:2] == ['--test']:
        return 'node', command[0], command[2:]
    elif executable in {'vitest', 'vitest.exe', 'vitest.cmd', 'vitest.mjs'}:
        arguments = command[2:] if command[1:2] == ['run'] else command[1:]
        return 'vitest', command[0], arguments
    elif executable in {'go', 'go.exe'} and command[1:2] == ['test']:
        return 'go', command[0], command[2:]
    elif executable in {'cargo', 'cargo.exe'} and command[1:2] == ['test']:
        return 'cargo', command[0], command[2:]
    else:
        return None, command[0], command[1:]
    return framework, interpreter, arguments


class _CommandParser(argparse.ArgumentParser):
    def __init__(self):
        super().__init__(add_help=False, allow_abbrev=False)

    def error(self, message):
        raise VerificationError(f'不支持的测试参数：{message}；请使用快照内的相对测试路径和受支持参数')


def _snapshot_path(raw: str, root: Path, manifest: dict[str, str], *, directory: bool = False,
                   exists: bool = True, absolute: bool = True, base: Path | None = None) -> str:
    """Translate source-root paths into the same relative path in either snapshot."""
    windows = PureWindowsPath(raw)
    if (not raw or '\x00' in raw or raw.startswith('~') or '$' in raw
            or (windows.drive and not windows.is_absolute())
            or (os.name != 'nt' and windows.drive)):
        raise VerificationError(f'不支持的测试路径：{raw}；请使用仓库内相对路径')
    path = Path(raw.replace('\\', '/'))
    if not absolute and (path.is_absolute() or windows.is_absolute()):
        raise VerificationError(f'pytest 配置必须使用快照相对路径：{raw}')
    try:
        relative = ((base or root) / path).resolve().relative_to(root).as_posix()
    except (ValueError, OSError) as exc:
        raise VerificationError(f'测试路径越出仓库快照：{raw}') from exc
    key = os.path.normcase(relative)
    files = {os.path.normcase(name): name for name in manifest}
    has_children = relative == '.' or any(name.startswith(key + os.sep) for name in files)
    # normcase changes '/' to '\\' only on Windows; use its separator consistently.
    if exists and ((directory and not has_children) or (not directory and key not in files and not has_children)):
        raise VerificationError(f'测试路径不在获批快照中：{raw}')
    relative = files.get(key, relative)
    # A mapped absolute filename must not become an option or pytest response file.
    return './' + relative if relative.startswith(('-', '@')) else relative


def _unittest_arguments(arguments: list[str], root: Path, manifest: dict[str, str]) -> list[str]:
    discovery = bool(arguments and arguments[0].casefold() == 'discover')
    parser = _CommandParser()
    for short, long in [('-v', '--verbose'), ('-q', '--quiet'), ('-f', '--failfast'),
                        ('-c', '--catch'), ('-b', '--buffer')]:
        parser.add_argument(short, long, action='store_true')
    parser.add_argument('--locals', action='store_true')
    parser.add_argument('-k', action='append', default=[])
    parser.add_argument('--durations', type=int)
    if discovery:
        parser.add_argument('-s', '--start-directory')
        parser.add_argument('-t', '--top-level-directory')
        parser.add_argument('-p', '--pattern')
    parser.add_argument('targets', nargs='*')
    parsed = parser.parse_intermixed_args(arguments[1:] if discovery else arguments)
    options = [flag for name, flag in [('verbose', '-v'), ('quiet', '-q'), ('failfast', '-f'),
                                     ('catch', '-c'), ('buffer', '-b'), ('locals', '--locals')]
               if getattr(parsed, name)]
    for expression in parsed.k:
        options.extend(['-k', expression])
    if parsed.durations is not None:
        options.extend(['--durations', str(parsed.durations)])
    if discovery or not parsed.targets:
        if len(parsed.targets) > 3:
            raise VerificationError('unittest discover 最多接受 start、pattern、top 三个位置参数')
        targets = parsed.targets + [None] * (3 - len(parsed.targets))
        start = getattr(parsed, 'start_directory', None) or targets[0] or '.'
        pattern = getattr(parsed, 'pattern', None) or targets[1] or 'test*.py'
        top = getattr(parsed, 'top_level_directory', None) or targets[2]
        if '/' in pattern or '\\' in pattern:
            raise VerificationError('unittest discover pattern 必须为文件名模式，不得包含目录')
        # Dotted discovery package names must resolve to a package in the snapshot.
        package = start.replace('.', '/')
        if (not (root / start).is_dir() and '/' not in start and '\\' not in start
                and package + '/__init__.py' in manifest):
            start = package
            top = top or '.'
        result = ['discover', *options, '-s', _snapshot_path(start, root, manifest, directory=True), '-p', pattern]
        if top is not None:
            result.extend(['-t', _snapshot_path(top, root, manifest, directory=True)])
        return result
    targets = []
    for target in parsed.targets:
        if target.endswith('.py') or '/' in target or '\\' in target:
            normalized = _snapshot_path(target, root, manifest)
            if normalized not in manifest or not normalized.endswith('.py'):
                raise VerificationError('unittest 测试目标必须为快照内 Python 文件或模块名')
            targets.append(normalized)
            continue
        parts = target.split('.')
        if any(not part.isidentifier() for part in parts):
            raise VerificationError(f'不支持的 unittest 模块目标：{target}')
        matches = ['/'.join(parts[:index]) for index in range(1, len(parts) + 1)]
        if not any(name + '.py' in manifest or name + '/__init__.py' in manifest for name in matches):
            raise VerificationError(f'unittest 模块不在快照中：{target}；请使用仓库内相对测试路径')
        targets.append(target)
    return [*options, *targets]


def _pytest_arguments(arguments: list[str], root: Path, manifest: dict[str, str], *,
                      allow_config: bool = True, absolute: bool = True) -> tuple[list[str], str | None]:
    parser = _CommandParser()
    flags = ['-q', '--quiet', '-v', '--verbose', '-s', '-x', '--exitfirst', '--disable-warnings',
             '--disable-pytest-warnings', '--strict-markers', '--strict-config', '--showlocals', '-l',
             '--full-trace', '--setup-show', '--setup-only', '--collect-only', '--co',
             '--no-header', '--no-summary']
    for flag in flags:
        parser.add_argument(flag, action='append_const', const=flag, dest='flags')
    value_flags = ['-k', '-m', '--maxfail', '--tb', '--color', '--durations', '--durations-min',
                   '--capture', '--show-capture', '-r', '--verbosity', '--assert']
    for index, flag in enumerate(value_flags):
        parser.add_argument(flag, action='append', dest=f'value_{index}')
    if allow_config:
        parser.add_argument('-c', '--config-file')
    parser.add_argument('targets', nargs='*')
    parsed = parser.parse_intermixed_args(arguments)
    result = parsed.flags or []
    for index, flag in enumerate(value_flags):
        for value in getattr(parsed, f'value_{index}') or []:
            result.extend([flag, value])
    for target in parsed.targets:
        if target.startswith('@'):
            raise VerificationError('pytest 不支持 @响应参数文件；请显式列出快照内测试路径')
        path, *selectors = target.split('::')
        mapped = _snapshot_path(path, root, manifest, absolute=absolute)
        result.append('::'.join([mapped, *selectors]))
    selected = getattr(parsed, 'config_file', None)
    config = _snapshot_path(selected, root, manifest, absolute=absolute) if selected else None
    if config is not None and config not in manifest:
        raise VerificationError('pytest 配置必须为快照内文件')
    return result, config


def _pytest_config(root: Path, manifest: dict[str, str], selected: str | None, *,
                   import_roots: list[str] | None = None) -> str | None:
    candidates = [selected] if selected else ['pytest.toml', '.pytest.toml', 'pytest.ini', '.pytest.ini',
                                             'pyproject.toml', 'tox.ini', 'setup.cfg']
    for name in candidates:
        if name not in manifest:
            continue
        path = root / name
        try:
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != manifest[name]:
                raise VerificationError('读取 pytest 配置时仓库已改变；请重新调查')
            if path.suffix == '.toml':
                document = tomllib.loads(raw.decode('utf-8'))
                pytest_table = document.get('tool', {}).get('pytest', {})
                native = {key: value for key, value in pytest_table.items() if key != 'ini_options'}
                if native and pytest_table.get('ini_options'):
                    raise VerificationError('pytest 配置不能混用 native TOML 与 ini_options')
                tool_config = native or pytest_table.get('ini_options')
                if path.name == 'pyproject.toml':
                    config = tool_config
                elif path.name in {'pytest.toml', '.pytest.toml'}:
                    config = document.get('pytest', {})
                else:
                    if tool_config is not None and 'pytest' in document:
                        raise VerificationError('pytest 配置不能混用 pytest 与 tool.pytest 表')
                    config = tool_config if tool_config is not None else document.get('pytest', {})
            elif path.suffix in {'.ini', '.cfg'}:
                parser = configparser.ConfigParser(interpolation=None)
                parser.read_string(raw.decode('utf-8'))
                if parser.defaults():
                    raise VerificationError('pytest 配置不支持 DEFAULT 继承，请在 pytest 节中显式配置')
                section = 'tool:pytest' if path.suffix == '.cfg' else 'pytest'
                if path.suffix == '.cfg' and parser.has_section('pytest'):
                    raise VerificationError('setup.cfg 的 pytest 配置必须使用 [tool:pytest] 节')
                config = dict(parser[section]) if parser.has_section(section) else None
                if path.name in {'pytest.ini', '.pytest.ini'}:
                    config = config or {}
            else:
                raise VerificationError('pytest 配置仅支持 .ini、.cfg 或 .toml')
            if config is None and not selected:
                continue
            config = config or {}
            if not isinstance(config, dict):
                raise TypeError('pytest table must be a mapping')
            for key in ('pythonpath', 'testpaths', 'cache_dir', 'log_file'):
                value = config.get(key, [])
                values = value if isinstance(value, list) else ([value] if key in {'cache_dir', 'log_file'}
                                                               else shlex.split(value))
                for item in values:
                    if not isinstance(item, str):
                        raise TypeError(f'{key} must contain strings')
                    if item:
                        # pytest resolves pythonpath against the config file's
                        # directory. testpaths/log_file use cwd, and cache_dir
                        # uses rootdir; both are the snapshot root here.
                        mapped = _snapshot_path(item, root, manifest,
                                                exists=key in {'pythonpath', 'testpaths'}, absolute=False,
                                                base=path.parent if key == 'pythonpath' else root)
                        if key == 'pythonpath' and import_roots is not None:
                            import_roots.append(mapped)
            addopts = config.get('addopts', [])
            addopts = shlex.split(addopts) if isinstance(addopts, str) else addopts
            if not isinstance(addopts, list) or any(not isinstance(item, str) for item in addopts):
                raise ValueError('addopts must contain strings')
            _pytest_arguments(addopts, root, manifest, allow_config=False, absolute=False)
        except (ValueError, TypeError, AttributeError, configparser.Error) as exc:
            if isinstance(exc, VerificationError):
                raise
            raise VerificationError(f'无法安全解析 pytest 配置 {name}：{exc}') from exc
        return name
    return None


def snapshot_test_command(command: list[str], root: Path, manifest: dict[str, str], *,
                          import_roots: list[str] | None = None) -> list[str]:
    framework, _, arguments = _test_invocation(command)
    if framework is None:
        return command
    if framework in MULTILANG_FRAMEWORKS:
        return _multilang_test_command(command, framework, arguments, root, manifest)
    prefix = command[:3] if command[1:3] in (['-m', 'unittest'], ['-m', 'pytest']) else command[:1]
    if framework == 'unittest':
        return [*prefix, *_unittest_arguments(arguments, root, manifest)]
    arguments, selected = _pytest_arguments(arguments, root, manifest)
    config = _pytest_config(root, manifest, selected, import_roots=import_roots)
    return [*prefix, *(['-c', config] if config else []), *arguments]


def _multilang_test_command(command, framework, arguments, root, manifest):
    if framework in {'go', 'cargo'}:
        if framework == 'go':
            if arguments not in (['./...'], ['-json', './...']):
                raise VerificationError('Go 观察器要求完整的 ./... 测试集')
            return [command[0], 'test', '-json', '-count=1', './...']
        if arguments:
            raise VerificationError('Cargo 观察器要求完整的 cargo test 测试集')
        if 'Cargo.lock' not in manifest:
            raise VerificationError('Cargo 观察器要求仓库包含 Cargo.lock；不会生成或修改锁文件')
        return command
    if arguments[:1] == ['--']:
        arguments = arguments[1:]
    normalized = []
    for argument in arguments:
        if argument.startswith('-'):
            raise VerificationError('多语言观察器只接受快照内的相对测试路径')
        relative = _snapshot_path(argument, root, manifest, absolute=False)
        candidate = root / relative
        if framework == 'node' and candidate.is_dir():
            test_files = [name for name in manifest if name.startswith(relative.rstrip('/') + '/')
                          and re.search(r'(?:^|/)(?:[^/]+\.(?:test|spec)\.(?:[cm]?js|jsx))$', name)]
            normalized.extend('./' + name for name in sorted(test_files))
        else:
            normalized.append(relative if relative.startswith('./') else './' + relative)
    if framework == 'node' and not normalized:
        raise VerificationError('Node 路径中没有受支持的测试文件')
    prefix = ['--test'] if framework == 'node' else ['run']
    return [command[0], *prefix, *normalized]


def observed_command(command: list[str], observer: str, report: str, *, docker: bool = False) -> tuple[list[str], str | None]:
    framework, interpreter, arguments = _test_invocation(command, docker=docker)
    if framework is None:
        return command, None
    if framework in MULTILANG_FRAMEWORKS:
        observer_path = PurePosixPath(observer) if docker else Path(observer)
        python = 'python' if docker else sys.executable
        return [python, '-I', '-B', str(observer_path.with_name('multilang.py')),
                framework, report, interpreter, *arguments], framework
    if framework == 'pytest':
        # An explicit config blocks discovery in snapshot ancestors. rootdir alone
        # does not constrain either config discovery or Python imports.
        if '-c' not in arguments:
            config = str(PurePosixPath(observer).with_name('pytest.ini')) if docker else str(Path(observer).with_name('pytest.ini'))
            arguments = ['-c', config, *arguments]
        arguments = ['--rootdir=.', '--confcutdir=.', *arguments]
    # -I ignores PYTHONDONTWRITEBYTECODE; -B is needed to avoid source .pyc writes.
    return [interpreter, '-I', '-B', observer, framework, report, *arguments], framework


def read_observation(report_path: Path, framework: str, result: dict) -> dict | None:
    try:
        if _linked(report_path) or report_path.stat().st_size > REPORT_LIMIT:
            return None
        with report_path.open('rb') as stream:
            raw = stream.read(REPORT_LIMIT + 1)
        if len(raw) > REPORT_LIMIT:
            return None
        data = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get('schema') != 1 or data.get('completed') is not True:
        return None
    if data.get('framework') != framework or data.get('exit_code') != result['exit_code']:
        return None
    entries = data.get('tests')
    if not isinstance(entries, list) or len(entries) > 2500:
        return None
    if any(not isinstance(item, dict) or not isinstance(item.get('id'), str)
           or not item['id'] or len(item['id']) > 500 or item.get('outcome') not in {'passed', 'failed', 'skipped'}
           for item in entries):
        return None
    identities = [item['id'] for item in entries]
    if len(set(identities)) != len(identities):
        return None
    if framework in MULTILANG_FRAMEWORKS:
        for item in entries:
            identity = item['id']
            if not isinstance(identity, str) or '\x00' in identity or redact(identity) != identity:
                return None
            if framework == 'node':
                location, separator, _name = identity.partition('::')
                match = re.fullmatch(r'(.+):(\d+):(\d+)', location)
                if not separator or match is None:
                    return None
                path = match[1]
            else:
                path = identity.split('::', 1)[0]
            normalized_path = path.replace('\\', '/')
            if (path.startswith(('/', '\\')) or re.match(r'^[A-Za-z]:', path)
                    or any(part in {'', '.', '..'} for part in normalized_path.split('/'))):
                return None
    counts = Counter(item['outcome'] for item in entries)
    if data.get('executed') != len(entries) or any(data.get(name) != counts[name] for name in ('passed', 'failed', 'skipped')):
        return None
    return {'framework': framework, 'completed': True, 'source': 'external_observer',
            'executed': len(entries), 'passed': counts['passed'], 'failed': counts['failed'], 'skipped': counts['skipped'],
            'identities': sorted(identities),
            'outcomes': {item['id']: item['outcome'] for item in entries}}


def parse_test_counts(result: dict) -> dict | None:
    """Parse recorded framework summaries; never infer test counts from exit status."""
    output = result.get('stdout', '') + '\n' + result.get('stderr', '')
    output = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', output)
    matches = list(re.finditer(r'(?m)^Ran (\d+) tests? in [^\r\n]+', output))
    if matches:
        summary = output[matches[-1].end():]
        executed = int(matches[-1].group(1))
        counts = {key: int(value) for key, value in re.findall(
            r'(?:[,(])\s*(failures|errors|skipped|expected failures|unexpected successes)=(\d+)', summary)}
        failed = counts.get('failures', 0) + counts.get('errors', 0) + counts.get('unexpected successes', 0)
        skipped = counts.get('skipped', 0) + counts.get('expected failures', 0)
        if not re.search(r'(?m)^(?:OK|FAILED)(?:\s|$|\()', summary):
            return None
        return {'framework': 'unittest', 'executed': executed,
                'passed': max(0, executed - failed - skipped), 'failed': failed, 'skipped': skipped}
    summaries = []
    for line in output.splitlines():
        if not re.search(r'\bin \d+(?:\.\d+)?s\b', line):
            continue
        counts = re.findall(r'\b(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected)\b', line)
        if counts:
            summaries.append(counts)
    if summaries:
        counts = {name: int(value) for value, name in summaries[-1]}
        passed = counts.get('passed', 0) + counts.get('xpassed', 0)
        failed = counts.get('failed', 0) + counts.get('error', 0) + counts.get('errors', 0)
        skipped = counts.get('skipped', 0) + counts.get('xfailed', 0)
        return {'framework': 'pytest', 'executed': passed + failed + skipped,
                'passed': passed, 'failed': failed, 'skipped': skipped}
    return None


def assess_regression(results: dict) -> tuple[bool, list[str]]:
    baseline, patched = results['baseline'], results['patched']
    limits = []
    if baseline['exit_code'] == 0:
        limits.append('基线测试已经通过，不能证明本次补丁修复了回归。')
    elif baseline['exit_code'] in {124, 125, 126, 127, None}:
        limits.append('基线属于执行器或命令启动失败，不能作为回归证据。')
    if patched['exit_code'] != 0:
        limits.append('补丁后测试未通过。')
    before, after = baseline.get('tests'), patched.get('tests')
    if not before or not after:
        limits.append('无法确认完整的仓库外测试观察报告；stdout 与退出码不足以确认修复。')
    else:
        if any(item.get('source') != 'external_observer' or item.get('completed') is not True for item in (before, after)):
            limits.append('缺少完整的仓库外观察报告；stdout 解析只用于展示。')
        if before['framework'] != after['framework']:
            limits.append('前后测试框架不一致。')
        if before['failed'] <= 0:
            limits.append('基线输出未记录实际失败的测试。')
        if after['executed'] <= 0 or after['passed'] <= 0:
            limits.append('补丁后没有实际通过的测试。')
        if after['executed'] < before['executed']:
            limits.append('补丁后执行的测试数量减少，不能确认完整回归验证。')
        if after['skipped'] > before['skipped']:
            limits.append('补丁后跳过的测试数量增加，不能确认修复。')
        if after['failed']:
            limits.append('补丁后输出仍包含失败测试。')
        if not set(before.get('identities', [])) <= set(after.get('identities', [])):
            limits.append('补丁后测试身份集合减少或改变，不能确认原测试已回归验证。')
        if any(before.get('outcomes', {}).get(identity) != 'skipped'
               and after.get('outcomes', {}).get(identity) == 'skipped' for identity in before.get('identities', [])):
            limits.append('原先执行的测试在补丁后被跳过。')
    return not limits, limits


def run_verification(project: dict, patches: list[dict], settings, run_id: str, *,
                     progress: Callable[[str, dict], None] | None = None,
                     cancelled: Callable[[], bool] | None = None,
                     local_go_cache: Path | None = None) -> dict:
    progress = progress or (lambda kind, payload: None)
    cancelled = cancelled or (lambda: False)
    root = Path(project['root']).resolve(strict=True)
    settings.validate_root(str(root))
    command = project.get('test_command')
    if not isinstance(command, list) or not command or any(not isinstance(x, str) or not x or '\x00' in x for x in command):
        raise VerificationError('test_command 必须为非空参数数组')
    runner = project.get('runner', 'docker')
    if runner == 'local' and project.get('trusted') is not True:
        raise VerificationError('local runner 仅允许显式 trusted 的仓库')
    if runner not in {'local', 'docker'}:
        raise VerificationError('未知 runner')
    if not patches:
        raise VerificationError('没有待验证补丁')
    for patch in patches:
        validate_patch(root, patch)
        if any(arg.replace('\\', '/').removeprefix('./') == patch['path'].replace('\\', '/')
               for arg in command):
            raise VerificationError('禁止修改 test_command 直接执行的文件')
    if cancelled():
        raise VerificationCancelled('验证已取消')
    manifest = repository_manifest(root, settings)
    expected = project.get('_expected_manifest')
    if expected is not None and manifest != expected:
        raise VerificationError('审批后仓库文件已改变；请创建新的调查并重新审批')
    import_roots: list[str] = []
    command = snapshot_test_command(command, root, manifest, import_roots=import_roots)
    selected_framework, _, _ = _test_invocation(command)
    multilang = selected_framework in MULTILANG_FRAMEWORKS
    if selected_framework == 'cargo':
        for patch in patches:
            source = safe_path(root, patch['path']).read_text(encoding='utf-8')
            changed = source.replace(patch['before'], patch['after'])
            if any(re.search(r'#\s*!?\s*\[\s*(?:[\w:]*test\b|cfg(?:_attr)?\s*\()|(?:/[/!]|\*)[^\n]*```',
                             content) for content in (source, changed)):
                raise VerificationError('禁止修改内嵌 Rust 测试或文档测试的文件')
    if runner == 'docker':
        if shutil.which('docker') is None:
            raise VerificationError('Docker 不可用；请安装并启动 Docker，或为可信项目显式选择 local runner')
        try:
            available = subprocess.run(['docker', 'info', '--format', '{{.ServerVersion}}'],
                                       capture_output=True, timeout=8, check=False,
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise VerificationError('Docker daemon 不可用；请启动 Docker 后重试') from exc
        if available.returncode:
            raise VerificationError('Docker daemon 不可用；不会回退至本地执行')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', run_id):
        raise VerificationError('无效的运行标识符')
    artifact_dir = settings.data_dir / 'runs' / run_id
    artifact_dir.mkdir(parents=True, exist_ok=True)
    diff_parts = []
    with tempfile.TemporaryDirectory(prefix='verification-', dir=artifact_dir) as temporary:
        temporary = Path(temporary)
        baseline_root, patched_root = temporary / 'baseline', temporary / 'patched'
        observer_dir, reports_dir = temporary / 'observer', temporary / 'reports'
        observer_dir.mkdir()
        reports_dir.mkdir()
        observer_path = observer_dir / 'observer.py'
        observer_path.write_bytes(Path(__file__).with_name('test_observer.py').read_bytes())
        shutil.copyfile(Path(__file__).with_name('observers') / 'multilang.py', observer_dir / 'multilang.py')
        (observer_dir / 'pytest.ini').write_text('[pytest]\n', encoding='utf-8')
        (observer_dir / 'policy.json').write_text(json.dumps({'source_root': str(root),
                                                           'files': sorted(manifest),
                                                           'import_roots': import_roots,
                                                           'patch_files': [item['path'] for item in patches]}),
                                                encoding='utf-8')
        shutil.copyfile(Path(__file__).with_name('observers') / 'node_reporter.mjs', observer_dir / 'node_reporter.mjs')
        if os.name != 'nt':
            (observer_dir / 'node_reporter.mjs').chmod(0o444)
            (observer_dir / 'multilang.py').chmod(0o444)
            (observer_dir / 'policy.json').chmod(0o444)
        observer_path.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        if os.name != 'nt':
            observer_dir.chmod(0o755)
            reports_dir.chmod(0o777)
        baseline_root.mkdir()
        patched_root.mkdir()
        _snapshot(root, baseline_root, manifest)
        _snapshot(root, patched_root, manifest)
        for patch in patches:
            target = validate_patch(patched_root, patch)
            original_bytes = target.read_bytes()
            original = original_bytes.decode('utf-8').replace('\r\n', '\n')
            changed = original.replace(patch['before'], patch['after'], 1)
            diff_parts.extend(difflib.unified_diff(original.splitlines(keepends=True),
                                                 changed.splitlines(keepends=True),
                                                 fromfile='a/' + patch['path'], tofile='b/' + patch['path']))
            newline = '\r\n' if b'\r\n' in original_bytes else '\n'
            target.write_bytes(changed.replace('\n', newline).encode('utf-8'))
        diff = ''.join(diff_parts)
        if len(diff) > DIFF_LIMIT:
            raise VerificationError('补丁差异超过审计大小限制')
        artifact = artifact_dir / 'patch.diff'
        artifact.write_text(redact(diff), encoding='utf-8')
        results = {}
        for phase, snapshot in [('baseline', baseline_root), ('patched', patched_root)]:
            if cancelled():
                raise VerificationCancelled('验证已取消')
            container = 'traceforge-' + uuid.uuid4().hex
            if runner == 'docker' and os.name != 'nt':
                for directory, dirs, files in os.walk(snapshot):
                    Path(directory).chmod(0o755 if multilang else 0o777)
                    for filename in files:
                        path = Path(directory) / filename
                        path.chmod(stat.S_IMODE(path.stat().st_mode) | (0o444 if multilang else 0o666))
            phase_reports = reports_dir
            expected_hashes = {}
            if multilang:
                phase_reports = reports_dir / phase
                phase_reports.mkdir()
                if os.name != 'nt':
                    phase_reports.chmod(0o777)
                expected_hashes = repository_manifest(snapshot, settings)
            report_path = phase_reports / (phase + '.json')
            wrapped, framework = observed_command(command,
                '/traceforge-observer/observer.py' if runner == 'docker' else str(observer_path),
                '/traceforge-reports/' + report_path.name if runner == 'docker' else str(report_path),
                docker=runner == 'docker')
            execution_env = clean_environment(snapshot)
            cargo_target = None
            if runner == 'local' and framework == 'go':
                go_cache = local_go_cache or reports_dir / phase / 'go-cache'
                go_cache.mkdir(parents=True, exist_ok=True)
                execution_env['GOCACHE'] = str(go_cache)
            elif runner == 'local' and framework == 'cargo':
                # Keep MSVC linker inputs short: the sanitized TMP inside a
                # nested snapshot can otherwise make Cargo's target paths too
                # long for link.exe on Windows.
                cargo_target = tempfile.mkdtemp(prefix='traceforge-cargo-')
                execution_env['CARGO_TARGET_DIR'] = cargo_target
                cargo = shutil.which(command[0])
                if cargo:
                    cargo_bin = str(Path(cargo).absolute().parent)
                    execution_env['PATH'] = cargo_bin + os.pathsep + execution_env.get('PATH', '')
            actual = wrapped if runner == 'local' else _docker_command({**project, 'test_command': wrapped},
                snapshot, settings, container, observer_dir=observer_dir if framework else None,
                reports_dir=phase_reports if framework else None, readonly_snapshot=multilang)
            progress('verification.started', {'phase': phase, 'runner': runner, 'command': command,
                                              'observation': framework or 'unsupported'})
            try:
                results[phase] = _execute(actual, snapshot, settings.test_timeout, cancelled, environment=execution_env)
            finally:
                if cargo_target is not None:
                    shutil.rmtree(cargo_target, ignore_errors=True)
                if runner == 'docker':
                    subprocess.run(['docker', 'rm', '-f', container], capture_output=True, timeout=10,
                                   check=False, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            results[phase]['tests'] = read_observation(report_path, framework, results[phase]) if framework else None
            if multilang and not _snapshot_unchanged(snapshot, expected_hashes, settings):
                results[phase]['tests'] = None
                results[phase]['stderr'] += '\nTraceForge: approved snapshot changed during tests.'
            results[phase]['output_summary'] = parse_test_counts(results[phase])
            results[phase]['observation_status'] = ('completed' if results[phase]['tests'] else
                                                    'missing_or_invalid' if framework else 'unsupported_command')
            progress('verification.result', {'phase': phase, **results[phase]})
            if results[phase].get('timed_out'):
                raise VerificationError(f'{phase} 测试超时；不能据此判断修复有效', fault_type='timeout')
        # Windows cannot unlink a read-only file during TemporaryDirectory cleanup.
        # Only the trusted observer copy is made writable after both processes exit.
        observer_path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    fixed, limitations = assess_regression(results)
    return {**results, 'regression_fixed': fixed, 'artifact_path': str(artifact), 'diff': redact(diff),
            'runner': runner, 'source_manifest': manifest,
            'confidence': 'high' if fixed else 'low', 'limitations': [*limitations, OBSERVER_LIMITATION]}
