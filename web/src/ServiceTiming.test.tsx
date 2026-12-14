// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ServiceMap from './ServiceMap'

let originalScrollIntoView: PropertyDescriptor | undefined

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  if (originalScrollIntoView) {
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', originalScrollIntoView)
  } else {
    Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView')
  }
  originalScrollIntoView = undefined
  window.history.replaceState({}, '', '/')
})

describe('链路服务耗时汇总', () => {
  it('按累计耗时展示服务指标，并筛选到对应请求详情', async () => {
    const traceId = 'd'.repeat(32)
    const spans = [
      { trace_id: traceId, span_id: 'database-query', parent_span_id: null, service: 'database', name: 'SELECT orders', kind_name: 'CLIENT', start_time_unix_nano: 1_000_000, end_time_unix_nano: 16_000_000, status_code: 1, http_status_code: null, grpc_status_code: null, error: false },
      { trace_id: traceId, span_id: 'worker-first', parent_span_id: 'database-query', service: 'worker', name: 'process order', kind_name: 'INTERNAL', start_time_unix_nano: 2_000_000, end_time_unix_nano: 10_000_000, status_code: 1, http_status_code: null, grpc_status_code: null, error: false },
      { trace_id: traceId, span_id: 'worker-second', parent_span_id: 'database-query', service: 'worker', name: 'publish event', kind_name: 'INTERNAL', start_time_unix_nano: 10_000_000, end_time_unix_nano: 14_000_000, status_code: 1, http_status_code: null, grpc_status_code: null, error: false },
    ]
    const serviceTiming = {
      trace_id: traceId,
      services: [
        { service: 'worker', calls: 2, total_duration_ns: 12_000_000, average_duration_ns: 6_000_000 },
        { service: 'database', calls: 1, total_duration_ns: 15_000_000, average_duration_ns: 15_000_000 },
      ],
      selected_service: null,
      requests: spans,
    }
    const request = vi.fn(async (path: string) => {
      if (path === '/api/saved-queries') return Response.json([])
      if (path.startsWith('/api/traces/search')) {
        return Response.json({ traces: [{ trace_id: traceId, span_count: spans.length, services: ['database', 'worker'], started_at: '2026-01-01T00:00:00Z' }], total: 1 })
      }
      if (path === '/api/service-map') return Response.json({ nodes: [], edges: [], span_count: spans.length })
      if (path === `/api/traces/${traceId}`) return Response.json({ trace_id: traceId, spans })
      if (path === `/api/traces/${traceId}/service-timing`) return Response.json(serviceTiming)
      if (path === `/api/traces/${traceId}/service-timing?service=database`) {
        return Response.json({ ...serviceTiming, selected_service: 'database', requests: spans.filter(span => span.service === 'database') })
      }
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    const scrollToRequest = vi.fn()
    originalScrollIntoView = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView')
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
      configurable: true,
      value: scrollToRequest,
    })
    const user = userEvent.setup()
    render(<ServiceMap />)

    await user.click(await screen.findByRole('button', { name: '打开' }))
    const summary = await screen.findByLabelText('服务耗时汇总')
    const serviceButtons = within(summary).getAllByRole('button', { name: /筛选 .* 请求/ })
    expect(serviceButtons.map(button => button.getAttribute('aria-label'))).toEqual([
      '筛选 database 请求',
      '筛选 worker 请求',
    ])
    expect(serviceButtons[0].textContent).toContain('调用 1 次 · 累计 15.00 ms · 平均 15.00 ms')
    expect(serviceButtons[1].textContent).toContain('调用 2 次 · 累计 12.00 ms · 平均 6.00 ms')
    const requestDetails = await screen.findByRole('region', { name: '请求详情' })
    const databaseRequest = requestDetails.querySelector('#trace-span-database-query')
    expect(databaseRequest).not.toBeNull()
    expect(within(databaseRequest as HTMLElement).getByText('CLIENT · SELECT orders')).toBeTruthy()
    expect(document.getElementById('trace-span-worker-first')?.textContent).toContain('process order')
    expect(document.getElementById('trace-span-worker-second')?.textContent).toContain('publish event')

    await user.click(serviceButtons[0])
    await waitFor(() => expect(request).toHaveBeenCalledWith(
      `/api/traces/${traceId}/service-timing?service=database`,
      expect.any(Object),
    ))
    const selectedRequest = await screen.findByRole('region', { name: '请求详情' })
    const selectedDatabaseRequest = selectedRequest.querySelector('#trace-span-database-query')
    expect(selectedDatabaseRequest).not.toBeNull()
    expect(within(selectedDatabaseRequest as HTMLElement).getByText('CLIENT · SELECT orders')).toBeTruthy()
    expect(scrollToRequest).toHaveBeenCalledWith({ block: 'center', behavior: 'smooth' })
    await waitFor(() => {
      expect(document.getElementById('trace-span-database-query')).toBeTruthy()
      expect(document.getElementById('trace-span-worker-first')).toBeNull()
      expect(document.getElementById('trace-span-worker-second')).toBeNull()
    })
  }, 20_000)
})
