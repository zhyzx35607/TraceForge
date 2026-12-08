// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import RouteLatency from './RouteLatency'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('路由延迟排行', () => {
  it('按服务和排序筛选真实慢请求，并定位到对应 Trace 入口 span', async () => {
    const traceId = 'a'.repeat(32)
    const spanId = 'b'.repeat(16)
    const row = {
      service_name: 'checkout', route: '/orders/{id}', route_status: 'normalized', method: 'GET',
      request_count: 12, error_count: 2, error_rate: 2 / 12, p50_ms: 40, p95_ms: 190,
      slowest_trace_id: traceId, slowest_span_id: spanId, slowest_duration_ms: 240,
      slowest_started_at: '2026-01-01T00:00:00Z',
    }
    const request = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), window.location.origin)
      if (url.pathname === '/api/route-latency') return Response.json({
        services: ['checkout', 'gateway'], routes: [row], start: '2026-01-01T00:00:00Z', end: '2026-01-01T01:00:00Z',
        sort: url.searchParams.get('sort'), percentile_method: 'nearest_rank',
      })
      if (url.pathname === `/api/traces/${traceId}`) return Response.json({ trace_id: traceId, spans: [{
        trace_id: traceId, span_id: spanId, parent_span_id: null, service: 'checkout', name: 'GET /orders/{id}', kind_name: 'SERVER',
        start_time_unix_nano: 1_000_000, end_time_unix_nano: 241_000_000, status_code: 1, http_status_code: 200,
        grpc_status_code: null, error: false,
      }] })
      throw new Error(`Unexpected API route ${url.pathname}`)
    })
    vi.stubGlobal('fetch', request)

    const user = userEvent.setup()
    render(<RouteLatency/>)

    expect(await screen.findByText('GET /orders/{id}')).toBeTruthy()
    await user.selectOptions(screen.getByRole('combobox', { name: '路由排行时间范围' }), '1h')
    await user.selectOptions(screen.getByRole('combobox', { name: '路由排行服务' }), 'checkout')
    await user.selectOptions(screen.getByRole('combobox', { name: '路由排行排序依据' }), 'request_count')
    await waitFor(() => {
      const queries = request.mock.calls
        .map(([input]) => new URL(String(input), window.location.origin))
        .filter(url => url.pathname === '/api/route-latency')
      const latest = queries.at(-1)
      expect(latest?.searchParams.get('service')).toBe('checkout')
      expect(latest?.searchParams.get('sort')).toBe('request_count')
      const start = Date.parse(latest?.searchParams.get('start') || '')
      const end = Date.parse(latest?.searchParams.get('end') || '')
      expect(Number.isNaN(start)).toBe(false)
      expect(Number.isNaN(end)).toBe(false)
      expect(end - start).toBe(3_600_000)
    })

    await user.click(screen.getByRole('button', { name: /GET \/orders\/\{id\}/ }))
    expect(await screen.findByText('checkout · GET /orders/{id}')).toBeTruthy()
    expect(request).toHaveBeenCalledWith(`/api/traces/${traceId}`, expect.anything())
    const timeline = screen.getByRole('link', { name: '打开该请求的 Trace 时间线' })
    expect(timeline.getAttribute('href')).toBe(`/?view=live_tail&trace_id=${traceId}&span_id=${spanId}#live-tail-span-${spanId}`)
  }, 20_000)
})
