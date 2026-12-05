// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import InvestigationWorkbench from './InvestigationWorkbench'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

describe('saved trace investigations', () => {
  it('annotates spans, creates and reopens a workspace, shares it and downloads an export', async () => {
    const traceId = 'a'.repeat(32)
    const spans = [
      { trace_id: traceId, span_id: 'client-span', parent_span_id: null, service: 'gateway', name: 'GET billing/charge', kind_name: 'CLIENT', start_time_unix_nano: 1_000_000, end_time_unix_nano: 4_000_000, status_code: 1, http_status_code: 500, grpc_status_code: null, error: true, bookmarked: false, labels: [], note: '', severity: 'medium' },
      { trace_id: traceId, span_id: 'server-span', parent_span_id: 'client-span', service: 'billing', name: '/charge', kind_name: 'SERVER', start_time_unix_nano: 2_000_000, end_time_unix_nano: 3_000_000, status_code: 1, http_status_code: 200, grpc_status_code: null, error: false, bookmarked: false, labels: [], note: '', severity: 'medium' },
    ]
    const edge = { id: 'edge-a', source: 'gateway', target: 'billing', relation: 'observed', calls: 1, errors: 1, trace_count: 1, client_duration_ms: { count: 1, min: 3, average: 3, max: 3 } }
    let investigation: Record<string, unknown> | null = null
    const request = vi.fn(async (path: string, options: RequestInit = {}) => {
      const body = options.body ? JSON.parse(String(options.body)) : undefined
      if (path === '/api/service-map') return Response.json({ nodes: [], edges: [edge], span_count: 2 })
      if (path === '/api/service-map/edges/edge-a') return Response.json({ edge, calls: [{ trace_id: traceId, span_id: 'client-span', client_span_id: 'client-span', server_span_ids: ['server-span'], span_ids: ['client-span', 'server-span'], started_at_unix_nano: 1_000_000, started_at: '2026-01-01T00:00:00Z', name: 'GET billing/charge', error: true, duration_ms: 3, duration_source: 'client span' }], trace_ids: [traceId] })
      if (path === `/api/traces/${traceId}`) return Response.json({ trace_id: traceId, spans })
      if (path === `/api/traces/${traceId}/spans/client-span/annotation`) {
        Object.assign(spans[0], body)
        return Response.json(body)
      }
      if (path === '/api/investigations' && options.method === 'GET') return Response.json(investigation ? [investigation] : [])
      if (path === '/api/investigations' && options.method === 'POST') {
        investigation = { id: 'inv-123', ...body, spans: spans.map(span => ({ ...span, source_url: `/api/traces/${traceId}` })), created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z' }
        return Response.json(investigation)
      }
      if (path === '/api/investigations/inv-123/export?format=html') return new Response('<html><body>report</body></html>', { headers: { 'Content-Type': 'text/html' } })
      if (path.startsWith('/api/investigations/inv-123') && options.method === 'GET') {
        const query = new URL(`http://localhost${path}`).searchParams
        const detail = query.get('errors_only') === 'true' ? { ...investigation, spans: (investigation?.spans as typeof spans).filter(span => span.error) } : investigation
        return Response.json(detail)
      }
      if (path === '/api/investigations/inv-123' && options.method === 'PUT') {
        investigation = { ...investigation, ...body, spans: spans.map(span => ({ ...span, source_url: `/api/traces/${traceId}` })) }
        return Response.json(investigation)
      }
      throw new Error(`Unexpected request ${options.method || 'GET'} ${path}`)
    })
    vi.stubGlobal('fetch', request)
    class ExportURL extends URL { static createObjectURL = vi.fn(() => 'blob:investigation'); static revokeObjectURL = vi.fn() }
    vi.stubGlobal('URL', ExportURL)
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined)

    const user = userEvent.setup()
    render(<InvestigationWorkbench/>)
    await user.click(await screen.findByRole('button', { name: /gateway 到 billing/ }))
    await user.click(screen.getByRole('checkbox', { name: '选择调用 spans GET billing/charge' }))
    await user.click(await screen.findByRole('button', { name: '查看实际 spans' }))
    expect((screen.getByRole('checkbox', { name: '选择 GET billing/charge' }) as HTMLInputElement).checked).toBe(true)
    expect((screen.getByRole('checkbox', { name: '选择 /charge' }) as HTMLInputElement).checked).toBe(true)
    await user.click((await screen.findAllByRole('button', { name: '添加书签' }))[0])
    await waitFor(() => expect(request).toHaveBeenCalledWith(`/api/traces/${traceId}/spans/client-span/annotation`, expect.objectContaining({ method: 'PUT' })))
    await user.type(screen.getByRole('textbox', { name: 'GET billing/charge 标签' }), 'latency')
    await user.type(screen.getByRole('textbox', { name: 'GET billing/charge 备注' }), 'slow downstream call')
    await user.selectOptions(screen.getByRole('combobox', { name: 'GET billing/charge 严重性' }), 'high')
    await user.click(screen.getAllByRole('button', { name: '保存标注' })[0])
    await user.type(screen.getByRole('textbox', { name: '新调查标题' }), 'Checkout latency incident')
    await user.type(screen.getByRole('textbox', { name: '新调查负责人' }), 'Payments')
    await user.click(screen.getByRole('button', { name: '创建调查 (2)' }))

    expect(await screen.findByText('INVESTIGATION / inv-123')).toBeTruthy()
    expect(request).toHaveBeenCalledWith('/api/investigations', expect.objectContaining({ method: 'POST', body: expect.stringContaining('"span_id":"server-span"') }))
    expect((await screen.findAllByText('Checkout latency incident')).length).toBeGreaterThan(0)
    expect((await screen.findAllByRole('link', { name: /打开源 trace/ })).length).toBeGreaterThan(0)

    await user.click(screen.getByRole('button', { name: 'HTML' }))
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/investigations/inv-123/export?format=html', expect.any(Object)))
    await user.click(screen.getByRole('checkbox', { name: '仅错误' }))
    await user.click(screen.getByRole('button', { name: '筛选' }))
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/investigations/inv-123?errors_only=true', expect.any(Object)))
    expect(screen.queryByText('billing · /charge')).toBeNull()
    await user.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/investigations/inv-123', expect.objectContaining({ method: 'PUT', body: expect.stringContaining('server-span') })))
    await user.click(screen.getByRole('button', { name: /Checkout latency incident/ }))
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/investigations/inv-123', expect.objectContaining({ method: 'GET' })))
    await user.click(screen.getByRole('button', { name: '分享' }))
    expect((await screen.findByRole('textbox', { name: '分享链接' }) as HTMLInputElement).value).toContain('investigation=inv-123')
  }, 60_000)
})
