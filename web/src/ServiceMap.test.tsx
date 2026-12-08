// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ServiceMap from './ServiceMap'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('service map navigation', () => {
  it('creates an editable redacted request and copies a Python reproduction', async () => {
    const traceId = 'c'.repeat(32)
    const span = { trace_id: traceId, span_id: 'client-span', parent_span_id: null, service: 'checkout',
      name: 'POST /checkout', kind_name: 'CLIENT', start_time_unix_nano: 1_000_000, end_time_unix_nano: 6_000_000,
      status_code: 2, http_status_code: 503, grpc_status_code: null, error: true, http_repro_available: true }
    const repro = { trace_id: traceId, span_id: span.span_id, trace_url: `/?view=service_map&trace_id=${traceId}#trace-${traceId}`,
      method: 'POST', url: 'http://127.0.0.1:8787/checkout', headers: { Authorization: '[REDACTED]', 'Content-Type': 'application/json' },
      query: [{ name: 'attempt', value: '1' }], body: '{"sku":"SKU-1"}', expected_status: 503, response_headers: { 'content-type': 'application/json' },
      request_duration_ms: 5, service: 'checkout', name: span.name }
    const request = vi.fn(async (path: string, options: RequestInit = {}) => {
      if (path === '/api/saved-queries') return Response.json([])
      if (path.startsWith('/api/traces/search')) return Response.json({ traces: [{ trace_id: traceId, span_count: 1, services: ['checkout'], started_at: '2026-01-01T00:00:00Z' }], total: 1 })
      if (path === '/api/service-map') return Response.json({ nodes: [], edges: [], span_count: 1 })
      if (path === `/api/traces/${traceId}`) return Response.json({ trace_id: traceId, spans: [span] })
      if (path === `/api/traces/${traceId}/spans/client-span/repro-case` && options.method === 'POST') return Response.json(repro)
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    const user = userEvent.setup()
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    render(<ServiceMap/>)

    await user.click(await screen.findByRole('button', { name: '打开' }))
    await user.click(await screen.findByRole('button', { name: '创建复现用例' }))
    const reproCase = await screen.findByRole('region', { name: '复现用例' })
    expect(within(reproCase).getByText('POST http://127.0.0.1:8787/checkout', { selector: 'strong' })).toBeTruthy()
    expect(screen.getByText('503', { selector: 'strong' })).toBeTruthy()
    expect(screen.getByRole('link', { name: /打开源 trace/ }).getAttribute('href')).toContain(traceId)
    expect((screen.getByLabelText('生成的复现请求') as HTMLTextAreaElement).value).toContain('curl --silent')
    await user.click(screen.getByRole('button', { name: '请求头 字段环境变量 1' }))
    await user.click(screen.getByRole('button', { name: 'JSON' }))
    const jsonArtifact = (screen.getByLabelText('生成的复现请求') as HTMLTextAreaElement).value
    expect(jsonArtifact).toContain('"response_headers"')
    expect(jsonArtifact).toContain('"request_duration_ms": 5')
    expect(jsonArtifact).toContain('"trace_url"')
    await user.click(screen.getByRole('button', { name: 'Python' }))
    expect((screen.getByLabelText('生成的复现请求') as HTMLTextAreaElement).value).toContain('os.environ["AUTHORIZATION"]')
    await user.click(screen.getByRole('button', { name: '复制' }))
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(expect.stringContaining('urllib.request')))
    expect(screen.getByRole('button', { name: '已复制' })).toBeTruthy()
    expect(request).toHaveBeenCalledWith(`/api/traces/${traceId}/spans/client-span/repro-case`, expect.objectContaining({ method: 'POST' }))
  }, 20_000)

  it('opens the exact edge calls and follows a call into its actual trace spans', async () => {
    const edge = {
      id: 'edge-a', source: 'gateway', target: 'billing', relation: 'observed', calls: 1, errors: 0,
      trace_count: 1, client_duration_ms: { count: 1, min: 3, average: 3, max: 3 },
    }
    const calls = [{ trace_id: 'a'.repeat(32), span_id: 'client-span', client_span_id: 'client-span',
      server_span_ids: ['server-span'], span_ids: ['client-span', 'server-span'], started_at_unix_nano: 1,
      started_at: '2026-01-01T00:00:00+00:00', name: 'GET billing/charge', error: false, duration_ms: 3,
      duration_source: 'client span' }]
    const trace = { trace_id: 'a'.repeat(32), spans: [
      { trace_id: 'a'.repeat(32), span_id: 'client-span', parent_span_id: 'gateway-root', service: 'gateway',
        name: 'GET billing/charge', kind_name: 'CLIENT', start_time_unix_nano: 1, end_time_unix_nano: 2,
        status_code: 1, http_status_code: 200, grpc_status_code: null, error: false },
      { trace_id: 'a'.repeat(32), span_id: 'server-span', parent_span_id: 'client-span', service: 'billing',
        name: '/charge', kind_name: 'SERVER', start_time_unix_nano: 2, end_time_unix_nano: 3,
        status_code: 1, http_status_code: 200, grpc_status_code: null, error: false },
    ] }
    const responses: Record<string, unknown> = {
      '/api/service-map': { nodes: [{ id: 'gateway', service: 'gateway', spans: 2 }, { id: 'billing', service: 'billing', spans: 1 }, { id: 'catalog', service: 'catalog', spans: 1 }], edges: [edge], span_count: 4 },
      '/api/service-map/edges/edge-a': { edge, calls, trace_ids: [trace.trace_id] },
      '/api/saved-queries': [],
      '/api/traces/search': { traces: [], total: 0 },
      [`/api/traces/${trace.trace_id}`]: trace,
    }
    const request = vi.fn(async (path: string) => {
      if (!(path in responses)) throw new Error(`Unexpected API path ${path}`)
      return Response.json(responses[path])
    })
    vi.stubGlobal('fetch', request)
    const user = userEvent.setup()
    render(<ServiceMap/>)

    await user.click(await screen.findByRole('button', { name: /gateway 到 billing/ }))
    expect(await screen.findByText('Observed client-span duration')).toBeTruthy()
    await user.click(screen.getByRole('button', { name: '查看实际 spans' }))
    expect(await screen.findByText(/parent gateway-root/)).toBeTruthy()
    expect(screen.getByText(/SERVER.*\/charge/)).toBeTruthy()
    await waitFor(() => expect(request).toHaveBeenCalledWith(`/api/traces/${trace.trace_id}`, expect.any(Object)))

    await user.type(screen.getByRole('textbox', { name: '搜索服务' }), 'catalog')
    expect(await screen.findByText('catalog')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /gateway 到 billing/ })).toBeNull()
    expect(await screen.findByText('选择一条连接')).toBeTruthy()
  }, 20_000)

  it('restores a saved query and opens a matching trace', async () => {
    const traceId = 'b'.repeat(32)
    const saved = { id: 'saved-1', name: 'Billing errors', filters: { search: 'billing', status: 'error', from: '', until: '' }, result_count: 1, updated_at: '2026-01-01T00:00:00Z' }
    const trace = { trace_id: traceId, spans: [] }
    const request = vi.fn(async (path: string) => {
      if (path === '/api/saved-queries') return Response.json([saved])
      if (path.startsWith('/api/traces/search')) return Response.json({ traces: [{ trace_id: traceId, span_count: 2, services: ['billing'], started_at: '2026-01-01T00:00:00Z' }], total: 1 })
      if (path === '/api/service-map') return Response.json({ nodes: [], edges: [], span_count: 0 })
      if (path === `/api/traces/${traceId}`) return Response.json(trace)
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    const user = userEvent.setup()
    render(<ServiceMap/>)

    await user.click(await screen.findByRole('button', { name: /1 条匹配 trace/ }))
    expect((screen.getByRole('textbox', { name: '搜索服务' }) as HTMLInputElement).value).toBe('billing')
    expect((screen.getByRole('combobox', { name: 'Trace 状态' }) as HTMLSelectElement).value).toBe('error')
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/traces/search?search=billing&status=error', expect.any(Object)))
    expect(await screen.findByText('1 条结果')).toBeTruthy()
    expect(screen.getByRole('link', { name: `将 Trace ${traceId} 设为基线` }).getAttribute('href')).toBe(`/?view=trace_compare&baseline_trace_id=${traceId}`)
    expect(screen.getByRole('link', { name: `将 Trace ${traceId} 设为当前` }).getAttribute('href')).toBe(`/?view=trace_compare&current_trace_id=${traceId}`)
    await user.click(screen.getByRole('button', { name: '打开' }))
    await waitFor(() => expect(request).toHaveBeenCalledWith(`/api/traces/${traceId}`, expect.any(Object)))
    expect(await screen.findByText('TRACE DETAIL')).toBeTruthy()
    expect(screen.getAllByRole('link', { name: '设为基线' }).at(-1)?.getAttribute('href')).toBe(`/?view=trace_compare&baseline_trace_id=${traceId}`)
    expect(screen.getAllByRole('link', { name: '设为当前' }).at(-1)?.getAttribute('href')).toBe(`/?view=trace_compare&current_trace_id=${traceId}`)
  })

  it('saves, renames, and deletes a named trace filter', async () => {
    let saved: Array<Record<string, any>> = []
    const request = vi.fn(async (path: string, init: RequestInit = {}) => {
      if (path === '/api/saved-queries' && (!init.method || init.method === 'GET')) return Response.json(saved)
      if (path === '/api/saved-queries' && init.method === 'POST') {
        const body = JSON.parse(String(init.body))
        saved = [{ id: 'saved-1', ...body, result_count: 2, updated_at: '2026-01-01T00:00:00Z' }]
        return Response.json(saved[0], { status: 201 })
      }
      if (path === '/api/saved-queries/saved-1' && init.method === 'PATCH') {
        saved = [{ ...saved[0], ...JSON.parse(String(init.body)) }]
        return Response.json(saved[0])
      }
      if (path === '/api/saved-queries/saved-1' && init.method === 'DELETE') {
        saved = []
        return new Response(null, { status: 204 })
      }
      if (path.startsWith('/api/traces/search')) return Response.json({ traces: [], total: 0 })
      if (path === '/api/service-map') return Response.json({ nodes: [], edges: [], span_count: 0 })
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    const user = userEvent.setup()
    render(<ServiceMap/>)

    await user.type(screen.getByRole('textbox', { name: '搜索服务' }), 'billing')
    await user.selectOptions(screen.getByRole('combobox', { name: 'Trace 状态' }), 'error')
    await user.click(screen.getByRole('button', { name: '保存当前查询' }))
    await user.type(screen.getByRole('textbox', { name: '查询名称' }), 'Billing errors')
    await user.click(screen.getByRole('button', { name: '保存' }))
    expect(await screen.findByText('Billing errors')).toBeTruthy()
    expect(saved[0].filters).toMatchObject({ search: 'billing', status: 'error' })
    expect(screen.getByText(/2 条匹配 trace/)).toBeTruthy()

    await user.click(screen.getByRole('button', { name: '重命名 Billing errors' }))
    const rename = screen.getByRole('textbox', { name: '重命名 Billing errors' })
    await user.clear(rename)
    await user.type(rename, 'Billing failures')
    await user.click(screen.getByRole('button', { name: '确认重命名' }))
    expect(await screen.findByText('Billing failures')).toBeTruthy()
    await user.click(screen.getByRole('button', { name: '删除 Billing failures' }))
    await waitFor(() => expect(screen.queryByText('Billing failures')).toBeNull())
    expect(saved).toHaveLength(0)
  }, 20_000)
})
