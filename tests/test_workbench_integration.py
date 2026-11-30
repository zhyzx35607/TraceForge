import asyncio
import itertools
import json

import pytest

from traceforge.config import DEMO_ROOT, Settings
from traceforge.engine import Engine
from traceforge.retrieval import RepositoryIndex
from traceforge.store import ConflictError, Store, patch_digest
from traceforge.swarm_investigator import HYPOTHESES


@pytest.fixture
def demo(tmp_path):
    import sys
    settings = Settings(data_dir=tmp_path / 'state', allowed_roots=[DEMO_ROOT])
    store = Store(settings.data_dir / 'test.sqlite')
    project = store.create_project({'name': 'demo', 'root': str(DEMO_ROOT), 'runner': 'local',
                                    'trusted': True, 'test_command': [
                                        sys.executable, '-m', 'unittest', 'discover', '-v']})
    return settings, store, project, Engine(store, settings)


LANGUAGES = {
    'py': ('def {name}():\n    return {value}\n', 'from {module} import {callee}\n', ''),
    'ts': ('export function {name}() {{ return {value}; }}\n', '', ''),
    'js': ('export function {name}() {{ return {value}; }}\n', '', ''),
    'go': ('func {name}() int {{ return {value} }}\n', '', 'package demo\n'),
    'rs': ('pub fn {name}() -> u32 {{ {value} }}\n', '', ''),
}
NAMES = ['top', 'summary', 'subtotal', 'unit', 'raw']


@pytest.mark.parametrize('language', LANGUAGES)
@pytest.mark.parametrize('depth', range(5))
@pytest.mark.parametrize('target', ['top', 'subtotal', 'raw'])
def test_trace_cross_file_depth_and_evidence(tmp_path, language, depth, target):
    function, import_line, prelude = LANGUAGES[language]
    for i, name in enumerate(NAMES):
        module = f'module_{i}'
        callee = NAMES[i + 1] if i + 1 < len(NAMES) else None
        imports = import_line.format(module=f'module_{i + 1}', callee=callee) if callee else ''
        (tmp_path / f'{module}.{language}').write_text(
            prelude + imports + function.format(name=name, value=f'{callee}()' if callee else '1'),
            encoding='utf-8',
        )
    (tmp_path / '.env').write_text('internal demo metadata', encoding='utf-8')
    trace = RepositoryIndex(tmp_path).trace_symbol(target, depth)
    position = NAMES.index(target)
    expected = NAMES[max(0, position - depth):position + depth + 1]
    by_id = {node['id']: node['name'] for node in trace['nodes']}
    assert set(by_id.values()) == set(expected)
    assert {(by_id[edge['source']], by_id[edge['target']]) for edge in trace['edges']} == set(
        itertools.pairwise(expected)
    )
    assert {item['path'] for item in trace['evidence']} == {node['path'] for node in trace['nodes']}
    for node in trace['nodes']:
        item = next(item for item in trace['evidence'] if item['path'] == node['path'])
        assert node['name'] in item['content']
        assert item['line_start'] <= node['line'] <= item['line_end']


@pytest.mark.asyncio
@pytest.mark.parametrize('count', range(2, 7))
async def test_swarm_concurrent_branch_budgets_and_exact_approval(demo, monkeypatch, count):
    settings, store, project, engine = demo
    settings.api_key, settings.model = 'placeholder', 'test-model'
    focus = {hypothesis: i for i, (_, hypothesis) in enumerate(HYPOTHESES[:count])}
    first_calls = set()
    retained = {}
    parallel = asyncio.Event()
    path = settings.allowed_roots[0] / 'pricing.py'
    original = path.read_bytes()
    before = 'Decimal(str(item["price"])) for item in items'
    fix = 'Decimal(str(item["price"])) * item["quantity"] for item in items'

    class ProviderStub:
        def __init__(self, settings, on_event):
            self.on_event = on_event

        async def complete(self, messages, *, remaining_tokens, **kwargs):
            branch = focus[messages[0]['content'].split('Investigation focus: ')[-1]]
            limit = settings.max_total_tokens // count
            if not any(message['role'] == 'tool' for message in messages):
                assert remaining_tokens == limit
                first_calls.add(branch)
                if len(first_calls) == count:
                    parallel.set()
                await asyncio.wait_for(parallel.wait(), timeout=10)
                if branch == 0:
                    name, args = 'trace_symbol', {'symbol_name': 'calculate_total', 'depth': 1}
                else:
                    name, args = 'read', {'path': 'pricing.py', 'start': branch + 3, 'end': 13}
            else:
                assert remaining_tokens == limit - 4 - branch
                data = json.loads(messages[-1]['content'])
                if branch == 0:
                    assert data['trace']['nodes'][0]['name'] == 'calculate_total'
                item = data['evidence'][0]
                retained[branch] = item['id']
                name, args = 'finish', {
                    'summary': 'Quantity correction', 'root_cause': 'Quantity omitted from total',
                    'confidence': 'high', 'evidence_ids': [item['id']], 'limitations': [],
                    'patches': [{
                        'path': 'pricing.py', 'before': before,
                        'after': '(' * branch + fix.split(' for ')[0] + ')' * branch + ' for item in items',
                        'reason': 'Multiply by quantity', 'evidence_ids': [item['id']],
                    }],
                }
            self.on_event('provider.usage', {'usage': {
                'input_tokens': 3 + branch, 'output_tokens': 1, 'provider_calls': 1,
            }})
            tool = {'id': f'{branch}-{name}', 'name': name, 'arguments': json.dumps(args)}
            return {'message': {'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': tool['id'], 'type': 'function',
                 'function': {'name': name, 'arguments': tool['arguments']}}]}, 'tool_calls': [tool]}

    monkeypatch.setattr('traceforge.engine.OpenAIProvider', ProviderStub)
    run = store.create_run({'project_id': project['id'], 'title': 'Quantity', 'query': 'Total ignores quantity',
                            'mode': 'live', 'swarm_branches': count})
    await engine.investigate(run['id'])
    ready = store.get_run(run['id'])
    assert ready['status'] == 'awaiting_approval', ready['error']
    assert path.read_bytes() == original
    swarm = ready['state']['swarm']
    assert len(swarm['branches']) == count
    assert len(swarm['candidates']) == min(count, 3)
    assert len(set(retained.values())) == count
    for i, branch in enumerate(swarm['branches']):
        assert branch['usage'] == {'provider_calls': 2, 'input_tokens': 6 + i * 2, 'output_tokens': 2}
        assert retained[i] in branch['evidence_ids']
        assert all(other not in branch['evidence_ids'] for index, other in retained.items() if i != index)
    assert retained[0] in ready['state']['symbol_traces'][0]['evidence_ids']
    for candidate in swarm['candidates']:
        assert candidate['patch_digest'] == patch_digest(candidate['diagnosis']['patches'])
    selected = swarm['candidates'][1]
    with pytest.raises(ConflictError):
        store.decide(run['id'], 'approve', '0' * 64)
    approved = store.decide(run['id'], 'approve', selected['patch_digest'])
    assert approved['state']['diagnosis'] == selected['diagnosis']
    assert approved['state']['approval']['patch_digest'] == selected['patch_digest']
    with pytest.raises(ConflictError):
        store.decide(run['id'], 'approve', swarm['candidates'][0]['patch_digest'])
    await engine.verify(run['id'])
    verified = store.get_run(run['id'])
    assert verified['status'] == 'completed', verified['error']
    assert verified['state']['verification']['regression_fixed']
    assert selected['diagnosis']['patches'][0]['after'] in verified['state']['verification']['diff']
    assert path.read_bytes() == original
    events = store.events(run['id'])
    assert sum(event['kind'] == 'swarm.branch.started' for event in events) == count
    assert sum(event['kind'] == 'swarm.branch.finished' for event in events) == count
    assert [event['payload']['patch_digest'] for event in events if event['kind'] == 'approval.decided'] == [
        selected['patch_digest'],
    ]
