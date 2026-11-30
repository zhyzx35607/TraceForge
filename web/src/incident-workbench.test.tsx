import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import IncidentCatalog from './IncidentCatalog'
import SwarmPanel from './SwarmPanel'
import SymbolGraph from './SymbolGraph'
import type { Diagnosis, Run } from './types'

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

describe('incident workbench', () => {
  it('shows independent candidate digests, branch evidence, and recorded token use', () => {
    const html = renderSwarm(run)
    for (const displayed of [firstDigest, secondDigest, 'money.ts:4–6', 'round(total)', '23', '45']) {
      expect(html).toContain(displayed)
    }
    expect(html.match(/批准并验证/g)).toHaveLength(2)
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

  it('renders catalog entries as expectations with language filters', () => {
    const html = renderToStaticMarkup(<IncidentCatalog cases={[
      { id: 'ts-rounding', title: 'Rounding order', language: 'typescript', category: 'money', expectation: 'repair' },
      { id: 'go-withheld', title: 'Missing contract', language: 'go', category: 'contract', expectation: 'abstain' },
    ]}/>)
    expect(html).toContain('筛选编程语言')
    expect(html).toContain('Rounding order')
    expect(html).toContain('ts-rounding')
    expect(html).toContain('拒答')
  })
})
