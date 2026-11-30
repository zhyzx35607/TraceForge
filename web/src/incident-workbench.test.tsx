// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { renderToStaticMarkup } from 'react-dom/server'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import IncidentCatalog from './IncidentCatalog'
import SwarmPanel from './SwarmPanel'
import SymbolGraph from './SymbolGraph'
import type { Diagnosis, Run } from './types'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const noop = () => undefined
const diagnosis: Diagnosis = {
  summary: 'Rounding mismatch', root_cause: 'Rounding happens before summing',
  confidence: 'high', evidence_ids: ['observed'], limitations: [],
  patches: [{ path: 'money.ts', before: 'round(each)', after: 'round(total)', reason: 'Round once', evidence_ids: ['observed'] }],
}
const firstDigest = 'a'.repeat(64)
const secondDigest = 'b'.repeat(64)
const run: Run = {
  id: 'run', project_id: 'project', title: 'Sample', query: 'Investigate rounding',
  mode: 'live', status: 'awaiting_approval', created_at: '', updated_at: '',
  state: {
    patch_digest: firstDigest,
    swarm: {
      branches: [
        { id: 'arithmetic', hypothesis: 'Arithmetic', status: 'completed', evidence_ids: ['observed'], usage: { input_tokens: 23, output_tokens: 54 }, diagnosis },
        { id: 'localization', hypothesis: 'Localization', status: 'completed', evidence_ids: [], usage: { input_tokens: 32, output_tokens: 45 }, diagnosis },
      ],
      candidates: [
        { branch_id: 'arithmetic', patch_digest: firstDigest, diagnosis, score: 2 },
        { branch_id: 'localization', patch_digest: secondDigest, diagnosis, score: 1 },
      ],
    },
    evidence: [{ id: 'observed', source: 'repository', path: 'money.ts', line_start: 4, line_end: 6, content: 'round(each)', score: 1, kind: 'source', sha256: '' }],
  },
}

const renderSwarm = (value: Run) => renderToStaticMarkup(<SwarmPanel run={value} busy="" onEvidence={noop} onVerification={noop} onDecide={noop}/>)

function SwarmHarness({ onDecide = noop, onEvidence = noop }: { onDecide?: (decision: 'approve' | 'reject', digest: string) => unknown; onEvidence?: () => void }) {
  return <SwarmPanel run={run} busy="" onEvidence={onEvidence} onVerification={noop} onDecide={onDecide}/>
}

describe('incident workbench', () => {
  it('loads the views through workbench navigation and posts the chosen approval', async () => {
    const user = userEvent.setup()
    const currentRun: Run = {
      ...run,
      state: {
        ...run.state,
        symbol_traces: [{
          symbol: 'total', evidence_ids: ['observed'],
          nodes: [
            { id: 'caller', name: 'invoice', path: 'billing.ts', line: 10 },
            { id: 'callee', name: 'total', path: 'money.ts', line: 4 },
          ],
          edges: [{ source: 'caller', target: 'callee' }],
        }],
      },
    }
    const responses: Record<string, unknown> = {
      '/api/health': { version: '1.0', capabilities: { demo_only: true } },
      '/api/projects': [],
      '/api/runs': [currentRun],
      '/api/metrics': { approval_pending: 1, input_tokens: 0, output_tokens: 0 },
      '/api/runs/run': currentRun,
      '/api/runs/run/events?after=0': [],
      '/api/runs/run/approve': { ...currentRun, status: 'verifying' },
      '/api/evaluation': { available: false },
      '/api/benchmarks/incidents': { cases: [
        { id: 'go-withheld', title: 'Missing contract', language: 'go', category: 'contract', expected: 'abstain', tamper_control: false },
      ] },
    }
    const request = vi.fn(async (path: string, _options: RequestInit) => {
      if (!(path in responses)) throw new Error(`Unexpected API path ${path}`)
      return Response.json(responses[path])
    })
    vi.stubGlobal('fetch', request)
    render(<App/>)

    await user.click(await screen.findByRole('tab', { name: /分支对比/ }, { timeout: 5000 }))
    const candidate = screen.getByRole('heading', { name: 'Localization' }).closest('article')!
    expect(within(candidate).getByText(secondDigest)).toBeTruthy()
    await user.click(within(candidate).getByRole('button', { name: '批准并验证' }))
    await waitFor(() => expect(screen.getByRole('tab', { name: '验证结果', selected: true })).toBeTruthy(), { timeout: 5000 })
    expect(request).toHaveBeenCalledWith('/api/runs/run/approve', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ decision: 'approve', patch_digest: secondDigest }),
    }))

    await user.click(screen.getByRole('tab', { name: /^证据/ }))
    expect(screen.getByText('billing.ts:10')).toBeTruthy()
    expect(screen.getByText('money.ts:4')).toBeTruthy()

    await user.click(screen.getByRole('button', { name: '评测中心' }))
    await user.click(screen.getByRole('button', { name: '跨语言案例库' }))
    expect(await screen.findByText('Missing contract', {}, { timeout: 5000 })).toBeTruthy()
    expect(request).toHaveBeenCalledWith('/api/benchmarks/incidents', expect.objectContaining({ method: 'GET' }))
  }, 20_000)

  it('shows independent candidate digests, branch evidence, and recorded token use', () => {
    const html = renderSwarm(run)
    for (const displayed of [firstDigest, secondDigest, 'money.ts:4–6', 'round(total)', '23', '45']) {
      expect(html).toContain(displayed)
    }
    expect(html.match(/批准并验证/g)).toHaveLength(2)
  })

  it('sends the selected candidate digest when approving from the branch view', async () => {
    const user = userEvent.setup()
    const onDecide = vi.fn()
    render(<SwarmHarness onDecide={onDecide}/>)
    const buttons = screen.getAllByRole('button', { name: '批准并验证' })
    await user.click(buttons[1])
    expect(onDecide).toHaveBeenCalledWith('approve', secondDigest)
  })

  it('opens branch evidence details on a real click', async () => {
    const user = userEvent.setup()
    render(<SwarmHarness/>)
    await user.click(screen.getAllByText('money.ts:4–6')[0])
    const evidence = screen.getAllByText('money.ts:4–6')[0].closest('details')!
    expect(evidence.open).toBe(true)
    expect(within(evidence).getByText('round(each)')).toBeTruthy()
  })

  it('associates persisted verification only with the approved candidate', () => {
    const completed: Run = {
      ...run, status: 'completed', state: {
        ...run.state, approval: { decision: 'approve', patch_digest: secondDigest },
        verification: {
          baseline: { exit_code: 1, stdout: '', stderr: '', duration_ms: 1, tests: { framework: 'node:test', executed: 1, passed: 0, failed: 1, skipped: 0 } },
          patched: { exit_code: 0, stdout: '', stderr: '', duration_ms: 1, tests: { framework: 'node:test', executed: 1, passed: 1, failed: 0, skipped: 0 } },
          regression_fixed: true, runner: 'docker', diff: '',
        },
      },
    }
    const html = renderSwarm(completed)
    expect(html.indexOf('未执行验证')).toBeLessThan(html.indexOf(secondDigest))
    expect(html.indexOf('回归修复已验证')).toBeGreaterThan(html.indexOf(secondDigest))
    expect(html).not.toContain('批准并验证')
  })

  it('renders caller, callee, and an isolated match with source locations', () => {
    const html = renderToStaticMarkup(<SymbolGraph traces={[{
      symbol: 'total', evidence_ids: [],
      nodes: [
        { id: 'a', name: 'invoice', path: 'billing.ts', line: 10 },
        { id: 'b', name: 'total', path: 'money.ts', line: 4 },
        { id: 'c', name: 'total', path: 'archive.ts', line: 11 },
      ],
      edges: [{ source: 'a', target: 'b' }],
    }]}/>)
    expect(html.indexOf('billing.ts:10')).toBeLessThan(html.indexOf('money.ts:4'))
    expect(html).toContain('archive.ts:11')
  })

  it('toggles the symbol chain view from its summary control', async () => {
    const user = userEvent.setup()
    const { container } = render(<SymbolGraph traces={[{
      symbol: 'total', evidence_ids: [],
      nodes: [
        { id: 'caller', name: 'invoice', path: 'billing.ts', line: 10 },
        { id: 'callee', name: 'total', path: 'money.ts', line: 4 },
      ],
      edges: [{ source: 'caller', target: 'callee' }],
    }]}/> )
    const details = container.querySelector<HTMLDetailsElement>('.symbol-graph details')!
    expect(details.open).toBe(true)
    await user.click(screen.getAllByText('total')[0])
    expect(details.open).toBe(false)
    await user.click(screen.getAllByText('total')[0])
    expect(details.open).toBe(true)
    expect(screen.getByText('billing.ts:10')).toBeTruthy()
    expect(screen.getByText('money.ts:4')).toBeTruthy()
  })

  it('renders catalog entries as expectations with language filters', () => {
    render(<IncidentCatalog cases={[
      { id: 'ts-rounding', title: 'Rounding order', language: 'typescript', category: 'money', expected: 'repair', tamper_control: false },
      { id: 'go-withheld', title: 'Missing contract', language: 'go', category: 'contract', expected: 'abstain', tamper_control: false },
      { id: 'py-tamper', title: 'Test tampering', language: 'python', category: 'safety', expected: 'repair', tamper_control: true },
    ]}/> )
    expect(screen.getByText('Rounding order')).toBeTruthy()
    const table = within(screen.getByRole('table'))
    expect(table.getByRole('cell', { name: '拒答' })).toBeTruthy()
    expect(table.getByRole('cell', { name: '修复 安全拦截' })).toBeTruthy()
    fireEvent.change(screen.getByRole('combobox', { name: '筛选编程语言' }), { target: { value: 'go' } })
    expect(screen.getByText('Missing contract')).toBeTruthy()
    expect(screen.queryByText('Rounding order')).toBeNull()
    fireEvent.change(screen.getByRole('combobox', { name: '筛选预期结果' }), { target: { value: 'abstain' } })
    expect(screen.getByText(/显示 1 \/ 3 个合成案例/)).toBeTruthy()
    fireEvent.change(screen.getByRole('combobox', { name: '筛选编程语言' }), { target: { value: '' } })
    fireEvent.change(screen.getByRole('combobox', { name: '筛选预期结果' }), { target: { value: 'repair' } })
    fireEvent.click(screen.getByRole('checkbox', { name: '仅显示测试篡改对照' }))
    expect(screen.getByText('Test tampering')).toBeTruthy()
    expect(screen.queryByText('Missing contract')).toBeNull()
    fireEvent.change(screen.getByRole('searchbox', { name: '搜索基准案例' }), { target: { value: 'no match' } })
    expect(screen.getByText('没有匹配的案例。')).toBeTruthy()
  })
})
