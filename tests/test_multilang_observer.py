import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from traceforge.config import Settings
from traceforge.observers.multilang import (
    cargo_inventory,
    cargo_tests,
    go_tests,
    node_reporter_specifier,
    node_tests,
    vitest_tests,
)
from traceforge.runner import (
    VerificationError,
    _docker_command,
    _msvc_environment,
    _test_invocation,
    clean_environment,
    observed_command,
    run_verification,
)


def test_invocation_detects_node_vitest_go_and_cargo():
    assert _test_invocation(['node', '--test', 'tests/a.test.mjs'])[0] == 'node'
    assert _test_invocation(['vitest', 'run', 'tests/a.test.ts'])[0] == 'vitest'
    assert _test_invocation(['go', 'test', './...'])[0] == 'go'
    assert _test_invocation(['cargo', 'test'])[0] == 'cargo'


def test_node_report_requires_summary_and_counts():
    records = [
        {'type': 'test:pass', 'file': '/snapshot/a.test.mjs', 'line': 1, 'column': 1, 'name': 'works', 'skip': False},
        {'type': 'test:summary', 'success': True,
         'counts': {'tests': 1, 'failed': 0, 'passed': 1, 'cancelled': 0, 'skipped': 0, 'todo': 0}},
    ]
    assert len(node_tests(b''.join(json.dumps(row).encode() + b'\n' for row in records),
                          lambda path: Path(path).name, 0)) == 1
    records[-1]['counts']['tests'] = 0
    with pytest.raises(ValueError):
        node_tests(b''.join(json.dumps(row).encode() + b'\n' for row in records),
                   lambda path: Path(path).name, 0)


def test_vitest_json_checks_summary_and_assertions():
    report = {'success': False, 'numTotalTests': 1, 'numPassedTests': 0, 'numFailedTests': 1,
              'numPendingTests': 0, 'numTodoTests': 0,
              'testResults': [{'name': '/snapshot/test/a.test.ts', 'status': 'failed',
                               'assertionResults': [{'fullName': 'suite > works', 'status': 'failed'}]}]}
    assert list(vitest_tests(report, lambda path: Path(path).relative_to('/snapshot/test').as_posix(), 1).values()) == ['failed']
    report['numFailedTests'] = 0
    with pytest.raises(ValueError):
        vitest_tests(report, lambda path: path, 1)


def test_go_json_requires_finished_test_ids_and_package_results():
    stream = b''.join(json.dumps(row).encode() + b'\n' for row in [
        {'Action': 'start', 'Package': 'module/pkg'},
        {'Action': 'run', 'Package': 'module/pkg', 'Test': 'TestBad'},
        {'Action': 'fail', 'Package': 'module/pkg', 'Test': 'TestBad'},
        {'Action': 'fail', 'Package': 'module/pkg'},
    ])
    assert go_tests(stream, 1) == {'module/pkg::TestBad': 'failed'}
    with pytest.raises(ValueError):
        go_tests(stream.split(b'\n')[0] + b'\n', 1)


def test_cargo_inventory_and_report_verify_complete_ids():
    stdout = b'a::works: test\n\n1 test, 0 benchmarks\n'
    stderr = b'     Running unittests src/lib.rs (target/debug/deps/unit-12345678)\n'
    inventory = cargo_inventory(stdout, stderr)
    report = (b'running 1 test\ntest a::works ... ok\ntest result: ok. 1 passed; 0 failed; '
              b'0 ignored; 0 measured; 0 filtered out; finished in 0.00s\n')
    assert list(cargo_tests(report, stderr, 0, inventory).values()) == ['passed']


def test_observer_invocation_uses_out_of_tree_reporter_and_dedicated_report():
    wrapped, framework = observed_command(['node', '--test', 'test/a.test.mjs'], 'observer/observer.py',
                                         'reports/baseline.json')
    assert framework == 'node'
    assert wrapped[0:3] == [wrapped[0], '-I', '-B']
    assert wrapped[-2:] == ['node', 'test/a.test.mjs']
    command = _docker_command({'test_command': wrapped}, Path('snapshot'), type('S', (), {
        'docker_image': 'python:3.12-slim'})(), 'unit', observer_dir=Path('observer'),
        reports_dir=Path('reports'), readonly_snapshot=True)
    assert any(item.endswith('target=/workspace,readonly') for item in command)
    assert '--cap-drop' in command


def test_node_reporter_uses_esm_file_url():
    reporter = node_reporter_specifier(Path(__file__).resolve().parents[1] / 'traceforge' / 'observers')
    assert reporter.startswith('file:')
    assert reporter.endswith('/node_reporter.mjs')



def test_node_test_observer_proves_failure_and_preserves_suite(tmp_path):
    if not shutil.which('node'):
        pytest.skip('Node is unavailable')
    root = tmp_path / 'node-project'
    (root / 'test').mkdir(parents=True)
    (root / 'src').mkdir()
    (root / 'src' / 'index.js').write_text('export const answer = () => 1;\n', encoding='utf-8')
    (root / 'test' / 'answer.test.js').write_text(
        "import {test} from 'node:test';\nimport assert from 'node:assert/strict';\n"
        "import {answer} from '../src/index.js';\ntest('answer', () => assert.equal(answer(), 2));\n",
        encoding='utf-8')
    settings = Settings(data_dir=tmp_path / 'state', allowed_roots=[root], test_timeout=20)
    project = {'root': str(root), 'runner': 'local', 'trusted': True,
               'test_command': ['node', '--test', 'test']}
    patch = {'path': 'src/index.js', 'before': 'answer = () => 1', 'after': 'answer = () => 2',
             'reason': 'Correct answer', 'evidence_ids': ['source']}
    result = run_verification(project, [patch], settings, 'node-observer')
    assert result['regression_fixed'], (
        f"baseline stderr tail={result['baseline']['stderr'][-1500:]!r}\n"
        f"patched stderr tail={result['patched']['stderr'][-1500:]!r}\n"
        f"limitations={result['limitations']!r}"
    )
    assert result['baseline']['tests']['framework'] == 'node'
    assert result['baseline']['tests']['failed'] == 1
    assert result['patched']['tests']['passed'] == 1


def test_go_test_json_observer_proves_failure_and_preserves_suite(tmp_path):
    go = shutil.which('go')
    if not go:
        pytest.skip('Go is unavailable')
    root = tmp_path / 'go-project'
    (root / 'pkg').mkdir(parents=True)
    (root / 'go.mod').write_text('module example.test/demo\n\ngo 1.20\n', encoding='utf-8')
    (root / 'pkg' / 'answer.go').write_text('package pkg\nfunc Answer() int { return 1 }\n', encoding='utf-8')
    (root / 'pkg' / 'answer_test.go').write_text(
        'package pkg\nimport "testing"\nfunc TestAnswer(t *testing.T) { if Answer() != 2 { t.Fatal("wrong") } }\n',
        encoding='utf-8')
    settings = Settings(data_dir=tmp_path / 'state', allowed_roots=[root], test_timeout=120)
    project = {'root': str(root), 'runner': 'local', 'trusted': True, 'test_command': [go, 'test', './...']}
    patch = {'path': 'pkg/answer.go', 'before': 'return 1', 'after': 'return 2',
             'reason': 'Correct answer', 'evidence_ids': ['source']}
    result = run_verification(project, [patch], settings, 'go-observer')
    assert result['regression_fixed'], (
        f"baseline={result['baseline']!r}\npatched={result['patched']!r}\n"
        f"limitations={result['limitations']!r}"
    )
    assert result['baseline']['tests']['framework'] == 'go'
    assert result['baseline']['tests']['failed'] == 1
    assert result['patched']['tests']['passed'] == 1


@pytest.mark.parametrize('lock_state', ['valid', 'stale', 'missing'])
def test_cargo_observer_proves_failure_and_preserves_test_inventory(tmp_path, lock_state):
    cargo = shutil.which('cargo')
    if not cargo:
        pytest.skip('Cargo is unavailable')
    root = tmp_path / 'rust-project'
    # The observed command has an isolated Cargo home, so use the installed
    # toolchain directly rather than a rustup shim that needs the caller's home.
    rustup = shutil.which('rustup', path=str(Path(cargo).parent))
    if rustup:
        cargo = subprocess.check_output([rustup, 'which', 'cargo'], cwd=tmp_path, text=True,
                                        encoding='utf-8', timeout=10).strip()
    # CI runs Python's platform matrix in parallel. Give this fixture its own
    # Cargo home so lockfile generation and builds cannot block on a shared
    # user package-cache lock held by another job or local Cargo process.
    cargo_home = tmp_path / 'cargo-home'
    cargo_home.mkdir()
    cargo_env = clean_environment(tmp_path)
    cargo_env['CARGO_HOME'] = str(cargo_home)
    if os.name == 'nt':
        # `cargo generate-lockfile` also invokes the compiler/linker to inspect
        # targets on Windows, so it needs the same initialized MSVC environment
        # as the later observed verification process.
        cargo_env.update(_msvc_environment())
    (root / 'src').mkdir(parents=True)
    (root / 'tests').mkdir()
    (root / 'Cargo.toml').write_text(
        '[package]\nname = "traceforge-observer-fixture"\nversion = "0.1.0"\nedition = "2021"\n',
        encoding='utf-8')
    (root / 'src' / 'lib.rs').write_text('pub fn answer() -> i32 { 1 }\n', encoding='utf-8')
    lock = root / 'Cargo.lock'
    if lock_state != 'missing':
        generated = subprocess.run([cargo, 'generate-lockfile', '--offline'], cwd=root,
                                   capture_output=True, timeout=30, check=False, env=cargo_env)
        assert generated.returncode == 0, generated.stderr.decode(errors='replace')
        lock_contents = lock.read_bytes()
        if lock_state == 'stale':
            lock.write_bytes(lock_contents.replace(b'traceforge-observer-fixture', b'other-fixture'))
            lock_contents = lock.read_bytes()
    (root / 'tests' / 'answer.rs').write_text(
        '#[test]\nfn answer_is_two() { assert_eq!(traceforge_observer_fixture::answer(), 2); }\n',
        encoding='utf-8')
    settings = Settings(data_dir=tmp_path / 'state', allowed_roots=[root], test_timeout=90)
    project = {'root': str(root), 'runner': 'local', 'trusted': True, 'test_command': [cargo, 'test']}
    patch = {'path': 'src/lib.rs', 'before': 'answer() -> i32 { 1 }', 'after': 'answer() -> i32 { 2 }',
             'reason': 'Correct answer', 'evidence_ids': ['source']}
    if lock_state == 'missing':
        with pytest.raises(VerificationError, match='Cargo.lock'):
            run_verification(project, [patch], settings, 'cargo-observer')
        assert not lock.exists()
        return
    result = run_verification(project, [patch], settings, 'cargo-observer')
    assert lock.read_bytes() == lock_contents
    if lock_state == 'stale':
        assert not result['regression_fixed']
        for phase in ('baseline', 'patched'):
            assert result[phase]['tests'] is None
            assert '--locked' in result[phase]['stderr']
            assert 'approved snapshot changed' not in result[phase]['stderr']
        return
    assert result['regression_fixed'], (
        f"baseline={result['baseline']!r}\npatched={result['patched']!r}\n"
        f"limitations={result['limitations']!r}"
    )
    assert result['baseline']['tests']['framework'] == 'cargo'
    assert result['baseline']['tests']['failed'] == 1
    assert result['patched']['tests']['passed'] == 1
