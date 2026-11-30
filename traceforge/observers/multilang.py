"""Trusted launcher and bounded suite-report parsers for non-Python tests."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from threading import Thread

FRAMEWORKS = {'node', 'vitest', 'go', 'cargo'}
REPORT_LIMIT = 500_000
STREAM_LIMIT = 8_000_000
OUTCOMES = {'passed', 'failed', 'skipped'}


def json_lines(stdout: bytes):
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f'Invalid structured event {line[:100]!r}') from exc
        if not isinstance(event, dict):
            raise TypeError('Unexpected event')
        yield event


def counter_is(counts, expected):
    return all(type(counts.get(key)) is int and counts[key] == number for key, number in expected.items())


def node_tests(stdout, test_file, code):
    entries = {}
    summary = None
    for event in json_lines(stdout):
        if summary is not None:
            raise ValueError('Unexpected event after summary')
        if event['type'] == 'test:summary':
            summary = event
            continue
        location = test_file(event['file'])
        line, column = event['line'], event['column']
        if type(line) is not int or type(column) is not int or min(line, column) < 1:
            raise ValueError('Invalid test location')
        kind = event['type']
        if (kind not in {'test:pass', 'test:fail'} or not isinstance(event['name'], str)
                or event['name'] == event['file'] or type(event['skip']) is not bool):
            raise ValueError('Unexpected test event')
        identity = f"{location}:{line}:{column}::{event['name']}"
        outcome = 'skipped' if event['skip'] else 'passed' if kind == 'test:pass' else 'failed'
        # Data-driven tests can share a call site and name.
        occurrence = 1
        base_identity = identity
        while identity in entries:
            occurrence += 1
            identity = f'{base_identity}#{occurrence}'
        entries[identity] = outcome
    counts = Counter(entries.values())
    if (summary is None or summary['success'] is not (code == 0)
            or not counter_is(summary['counts'], {'tests': len(entries), 'cancelled': 0,
                                                   'passed': counts['passed'], 'failed': counts['failed']})
            or summary['counts']['skipped'] + summary['counts']['todo'] != counts['skipped']):
        raise ValueError('Incomplete Node suite')
    return entries


def vitest_tests(report, test_file, code):
    entries = {}
    if report['success'] is not (code == 0):
        raise ValueError('Vitest report disagrees with process status')
    for suite in report['testResults']:
        location = test_file(suite['name'])
        assertions = suite['assertionResults']
        if suite['status'] == 'failed' and not any(test['status'] == 'failed' for test in assertions):
            raise ValueError('Vitest failed without a failed assertion')
        for test in assertions:
            identity = f"{location}::{test['fullName']}"
            outcome = 'skipped' if test['status'] in {'pending', 'todo', 'disabled', 'skipped'} else test['status']
            add_test(entries, identity, outcome)
    counts = Counter(entries.values())
    if (not counter_is(report, {'numTotalTests': len(entries), 'numPassedTests': counts['passed'],
                                'numFailedTests': counts['failed']})
            or report.get('numPendingTests', 0) + report.get('numTodoTests', 0) != counts['skipped']):
        raise ValueError('Inconsistent Vitest suite totals')
    return entries


def go_tests(stdout, code):
    suites = {}
    running = set()
    entries = {}
    for event in json_lines(stdout):
        action = event['Action']
        # Test diagnostics arrive quoted inside framework-owned Output records.
        if action in {'output', 'build-output'}:
            continue
        package = event['Package']
        test = event.get('Test')
        if not isinstance(package, str) or not package or (test is not None and not isinstance(test, str)):
            raise ValueError('Invalid Go test identity')
        if action == 'start' and test is None and package not in suites:
            suites[package] = None
            continue
        if action == 'start' and test is None and package in suites and suites[package] is None:
            continue
        if package not in suites or suites[package] is not None:
            raise ValueError('Go event outside package run')
        if test is None:
            if action not in {'pass', 'fail', 'skip'}:
                raise ValueError('Unexpected Go package event')
            suites[package] = action
            continue
        identity = f'{package}::{test}'
        if action == 'run' and identity not in running and identity not in entries:
            running.add(identity)
        elif action in {'pause', 'cont'} and identity in running:
            continue
        elif action in {'pass', 'fail', 'skip'} and identity in running:
            running.remove(identity)
            add_test(entries, identity, {'pass': 'passed', 'fail': 'failed', 'skip': 'skipped'}[action])
        else:
            raise ValueError('Unexpected Go test event')
    if (running or not suites or None in suites.values() or ('fail' not in suites.values()) != (code == 0)
            or any(status == 'fail' and not any(key.startswith(package + '::') and value == 'failed'
                                               for key, value in entries.items())
                   for package, status in suites.items())):
        raise ValueError('Incomplete Go suite')
    return entries


CARGO_SUITE = re.compile(r'running (\d+) tests?')
CARGO_RUNNING_TARGET = re.compile(r'\s*Running (unittests .+|tests[/\\].+) \((.+)\)')
CARGO_TEST = re.compile(r'test (.+) \.\.\. (ok|FAILED|ignored)(?:, .*| <.*>)?')
CARGO_TOTALS = re.compile(r'test result: (ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored; '
                         r'(\d+) measured; (\d+) filtered out; finished in .+')
CARGO_TARGET = re.compile(r'\s*(?:Running (unittests .+|tests[/\\].+) \((.+)\)|Doc-tests\s+(\S+))\s*')
CARGO_LABEL = re.compile(r'\s*(?:Running (unittests .+|tests[/\\].+) \(.+\)|Doc-tests\s+(\S+))\s*')
CARGO_RUNTIME = re.compile(r'\s*Running (unittests .+|tests[/\\].+) \((.+)\)\s*')
CARGO_INVENTORY = re.compile(r'(\d+) tests?, (\d+) benchmarks?')


def cargo_targets(stderr):
    targets = []
    for line in stderr.decode('utf-8').splitlines():
        match = CARGO_TARGET.fullmatch(line)
        if match is not None:
            label, executable, doctest = match.groups()
            if doctest:
                target = 'doc::' + doctest
            else:
                name = re.sub(r'-[a-f0-9]{8,}(?:\.exe)?$', '', Path(executable).name)
                target = f'{label}::{name}'
            targets.append(target)
    if len(set(targets)) != len(targets):
        raise ValueError('Ambiguous Cargo harness identities')
    return targets


def cargo_inventory(stdout, stderr):
    targets = cargo_targets(stderr)
    inventory = {}
    names = set()
    for line in stdout.decode('utf-8').splitlines():
        total = CARGO_INVENTORY.fullmatch(line)
        if total:
            if int(total[1]) != len(names) or int(total[2]) or len(inventory) >= len(targets):
                raise ValueError('Inconsistent Cargo inventory totals')
            inventory[targets[len(inventory)]] = names
            names = set()
        elif line.endswith(': test') and line[:-6] not in names:
            names.add(line[:-6])
        elif line:
            raise ValueError('Unexpected Cargo inventory output')
    if names or not targets or len(inventory) != len(targets):
        raise ValueError('Incomplete Cargo inventory')
    return inventory


def cargo_tests(stdout, stderr, code, inventory):
    targets = cargo_targets(stderr)
    entries = {}
    suite = None
    count = 0
    pending_target = None
    runtime_targets = []
    for line in stderr.decode('utf-8').splitlines():
        target_match = CARGO_TARGET.fullmatch(line)
        if target_match:
            label, executable, doctest = target_match.groups()
            if doctest:
                runtime_targets.append('doc::' + doctest)
            else:
                name = re.sub(r'-[a-f0-9]{8,}(?:\.exe)?$', '', Path(executable).name)
                runtime_targets.append(f'{label}::{name}')
    runtime_targets = [target for target in runtime_targets if inventory.get(target)]
    runtime_index = 0
    target_labels = [match.group(1) for line in stderr.decode('utf-8').splitlines()
                     if (match := CARGO_TARGET.fullmatch(line)) is not None]
    if not runtime_targets or len(runtime_targets) > len(targets):
        raise ValueError('Cargo runtime target count changed')
    for line in stdout.decode('utf-8').splitlines():
        if suite is None:
            start = CARGO_SUITE.fullmatch(line)
            if start is not None:
                count = int(start[1])
                if count == 0:
                    suite = {}
                    label = target_labels.pop(0) if target_labels else None
                    pending_target = next((key for key, names in inventory.items() if key.startswith(label + '::') and not names), None)
                    continue
                if runtime_index >= len(runtime_targets):
                    if count == 0:
                        suite = {}
                        pending_target = None
                        continue
                    raise ValueError('Unexpected Cargo suite')
                pending_target = runtime_targets[runtime_index]
                runtime_index += 1
                if pending_target not in inventory or len(inventory[pending_target]) != count:
                    raise ValueError('Unexpected Cargo suite')
                suite = {}
            continue
        if len(suite) < count:
            result = CARGO_TEST.fullmatch(line)
            if result:
                outcome = {'ok': 'passed', 'FAILED': 'failed', 'ignored': 'skipped'}[result[2]]
                add_test(suite, result[1], outcome)
            elif line and not line.startswith('test '):
                raise ValueError('Unexpected output while reading Cargo tests')
            continue
        totals = CARGO_TOTALS.fullmatch(line)
        if totals:
            if pending_target is None and count == 0 and totals[1] == 'ok' and totals[2] == '0':
                suite = None
                continue
            counts = Counter(suite.values())
            if (list(map(int, totals.groups()[1:])) != [counts['passed'], counts['failed'], counts['skipped'], 0, 0]
                    or (totals[1] == 'ok') != (counts['failed'] == 0)
                    or set(suite) != inventory[pending_target]):
                raise ValueError('Inconsistent Cargo suite totals')
            for identity, outcome in suite.items():
                add_test(entries, f'{pending_target}::{identity}', outcome)
            pending_target = None
            suite = None
            continue
        target = CARGO_TARGET.fullmatch(line)
        if target:
            label, executable, doctest = target.groups()
            if doctest:
                pending_target = 'doc::' + doctest
            else:
                name = re.sub(r'-[a-f0-9]{8,}(?:\.exe)?$', '', Path(executable).name)
                pending_target = f'{label}::{name}'
    if suite is not None or pending_target is not None or runtime_index > len(runtime_targets) or not entries or set(targets) != set(inventory):
        raise ValueError('Incomplete Cargo suite')
    if ('failed' not in entries.values()) != (code == 0):
        raise ValueError('Cargo exit status disagrees with test identities')
    return entries


def add_test(entries, identity, outcome):
    if identity in entries or outcome not in OUTCOMES:
        raise ValueError('Invalid or duplicate test result')
    entries[identity] = outcome


def read_bounded(path, limit):
    if path.is_symlink() or not path.is_file():
        raise ValueError('Invalid report target')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('Report exceeded collection budget')
    return raw


def execute(argv, output_limit):
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    # Drain the diagnostic pipe concurrently while keeping both collections bounded.
    stderr = bytearray()

    def collect_stderr():
        while chunk := process.stderr.read(65536):
            stderr.extend(chunk[:max(0, output_limit + 1 - len(stderr))])

    reader = Thread(target=collect_stderr, daemon=True)
    reader.start()
    stdout = bytearray()

    def read_stdout():
        while chunk := process.stdout.read(65536):
            stdout.extend(chunk[:max(0, output_limit + 1 - len(stdout))])
            if len(stdout) > output_limit:
                process.kill()

    stdout_reader = Thread(target=read_stdout, daemon=True)
    stdout_reader.start()
    code = process.wait()
    stdout_reader.join()
    reader.join()
    if max(len(stdout), len(stderr)) > output_limit:
        raise ValueError('Output exceeded collection budget')
    return code, bytes(stdout), stderr


def main():
    framework, destination, executable, *arguments = sys.argv[1:]
    observer = Path(__file__).resolve().parent
    report_path = Path(destination)
    snapshot = Path.cwd().resolve()
    policy = json.loads((observer / 'policy.json').read_text(encoding='utf-8'))
    files = set(policy['files'])
    modified = {name.replace('\\', '/') for name in policy['patch_files']}

    def test_file(raw):
        relative = (snapshot / raw).resolve().relative_to(snapshot).as_posix()
        if relative not in files or relative in modified:
            raise ValueError('Test location is outside the approved test files')
        return relative

    try:
        if framework == 'node':
            command = [executable, '--test', '--test-reporter', str(observer / 'node_reporter.mjs'),
                       '--test-reporter-destination=stdout', *arguments]
        elif framework == 'vitest':
            report = report_path.with_suffix('.vitest.json')
            command = [executable, 'run', '--reporter=json', '--outputFile', str(report), *arguments]
        elif framework == 'go':
            cache = report_path.parent / 'go-cache'
            go_root = Path(executable).resolve().parent.parent
            toolchain_roots = [go_root, Path('/usr/local/go'), *Path('/usr/lib').glob('go-*'),
                               *Path('/usr/local/lib').glob('go-*')]
            go_root = next((candidate for candidate in toolchain_roots
                            if (candidate / 'src' / 'testing').is_dir()
                            and (candidate / 'pkg' / 'tool').is_dir()), go_root)
            go_environment = {'GOTOOLCHAIN': 'local', 'GOPROXY': 'off', 'GOSUMDB': 'off', 'GOFLAGS': '',
                             'GOWORK': 'off', 'HOME': str(report_path.parent), 'GOCACHE': str(cache),
                             'TMPDIR': str(report_path.parent)}
            go_environment['GOROOT'] = str(go_root)
            os.environ.update(GOTOOLCHAIN='local', GOPROXY='off', GOSUMDB='off', GOFLAGS='', GOWORK='off',
                              HOME=str(report_path.parent), GOCACHE=str(cache), TMPDIR=str(report_path.parent),
                              GOROOT=go_environment['GOROOT'])
            command = [executable, 'test', '-json', '-count=1', './...']
        elif framework == 'cargo':
            os.environ.update(HOME=str(report_path.parent), TMPDIR=str(report_path.parent),
                              CARGO_HOME=os.environ.get('CARGO_HOME', str(report_path.parent / 'cargo-home')),
                              CARGO_NET_OFFLINE='true', CARGO_TARGET_DIR=os.environ.get('CARGO_TARGET_DIR', str(report_path.parent / 'target')))
            cargo = [executable, 'test', '--offline', '--color', 'never', '--no-fail-fast']
            listing_code, listing, diagnostics = execute([*cargo, '--', '--list'], STREAM_LIMIT)
            if listing_code != 0:
                sys.stderr.buffer.write(diagnostics[:24000])
                raise ValueError('Could not collect Cargo test inventory')
            inventory = cargo_inventory(listing, diagnostics)
            command = [*cargo, '--', '--format', 'pretty', '--include-ignored']
        else:
            return 2
        code, stdout, stderr = execute(command, STREAM_LIMIT)
        sys.stderr.buffer.write(stderr[:24000])
        if framework == 'node':
            entries = node_tests(stdout, test_file, code)
        elif framework == 'vitest':
            entries = vitest_tests(json.loads(read_bounded(report, STREAM_LIMIT)), test_file, code)
        elif framework == 'go':
            entries = go_tests(stdout, code)
        else:
            entries = cargo_tests(stdout, stderr, code, inventory)
        counts = Counter(entries.values())
        if (not entries or len(entries) > 2500 or any(not key or len(key) > 500 for key in entries)
                or (code == 0) != (counts['failed'] == 0)):
            raise ValueError('Incomplete or inconsistent test outcomes')
        data = json.dumps({'schema': 1, 'completed': True, 'framework': framework, 'exit_code': code,
                           'tests': [{'id': key, 'outcome': value} for key, value in sorted(entries.items())],
                           'executed': len(entries), **{name: counts[name] for name in OUTCOMES}}).encode('utf-8')
        if len(data) > REPORT_LIMIT:
            raise ValueError('Suite exceeded observer budget')
        with report_path.open('xb') as stream:
            stream.write(data)
        return code
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        print(f'TraceForge: missing, incomplete or inconsistent framework observations: {exc!r}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
