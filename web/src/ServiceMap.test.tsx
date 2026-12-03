// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ServiceMap from './ServiceMap'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('service map navigation', () => {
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
    const saved = { id: 'saved-1', name: 'Billing errors', filters: { search: 'billing', from: '', until: '' }, result_count: 1, updated_at: '2026-01-01T00:00:00Z' }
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
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/traces/search?search=billing', expect.any(Object)))
    expect(await screen.findByText('1 条结果')).toBeTruthy()
    await user.click(screen.getByRole('button', { name: '打开' }))
    await waitFor(() => expect(request).toHaveBeenCalledWith(`/api/traces/${traceId}`, expect.any(Object)))
    expect(await screen.findByText('TRACE DETAIL')).toBeTruthy()
  })
})
