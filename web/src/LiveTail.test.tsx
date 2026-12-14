// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import LiveTail from './LiveTail'

let originalClipboard: PropertyDescriptor | undefined
let clipboardWasOverridden = false

afterEach(() => {
  cleanup()
  Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView')
  window.history.replaceState({}, '', '/')
  if (clipboardWasOverridden) {
    if (originalClipboard) Object.defineProperty(navigator, 'clipboard', originalClipboard)
    else Reflect.deleteProperty(navigator, 'clipboard')
    originalClipboard = undefined
    clipboardWasOverridden = false
  }
  vi.unstubAllGlobals()
})

describe('live trace tail', () => {
  it('shows a new error trace, opens its timeline, and retains selection and cursor after filtering', async () => {
    const traceId = 'a'.repeat(32)
    const trace = {
      trace_id: traceId, operation: 'GET /charge', services: ['gateway'], status: 'error', error: true,
      span_count: 1, started_at: '2026-01-01T00:00:00Z', arrived_at: '2026-01-02T00:00:00Z', latency_ms: 42, is_new: true,
      detail_url: `/?view=service_map&trace_id=${traceId}#trace-detail`,
      investigation_id: 'investigation-1',
      investigation_url: '/?view=service_map&investigation=investigation-1',
    }
    const olderTrace = {
      ...trace,
      trace_id: 'b'.repeat(32),
      operation: 'GET /health',
      status: 'ok',
      error: false,
      arrived_at: '2026-01-01T00:00:00Z',
      is_new: false,
      detail_url: `/?view=service_map&trace_id=${'b'.repeat(32)}#trace-detail`,
      investigation_id: null,
      investigation_url: null,
    }
    const request = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), window.location.origin)
      if (url.pathname === '/api/traces/live-tail') {
        const cursor = url.searchParams.get('cursor')
        const selected = url.searchParams.get('selected_trace_id') === traceId
        const filteredOut = url.searchParams.get('search') === 'upstream'
        return Response.json({
          traces: filteredOut ? [] : [{ ...trace, is_new: !cursor }, olderTrace],
          cursor: cursor ? 'cursor-2' : 'cursor-1',
          selected_trace_id: selected ? traceId : null,
          selected_trace: selected ? trace : null,
        })
      }
      if (url.pathname === `/api/traces/${traceId}`) return Response.json({ trace_id: traceId, spans: [{
        trace_id: traceId, span_id: 'span-1', parent_span_id: null, service: 'gateway', name: 'GET /charge', kind_name: 'SERVER',
        start_time_unix_nano: 1_000_000, end_time_unix_nano: 43_000_000, status_code: 2, http_status_code: 500,
        grpc_status_code: null, error: true, error_message: 'upstream failed',
      }] })
      throw new Error(`Unexpected API route ${url.pathname}`)
    })
    vi.stubGlobal('fetch', request)
    const scrollIntoView = vi.fn()
    Object.assign(HTMLElement.prototype, { scrollIntoView })
    window.history.replaceState({}, '', `/?view=live_tail&trace_id=${traceId}&span_id=span-1`)

    const user = userEvent.setup()
    const { container } = render(<LiveTail/>)

    expect((await screen.findAllByText('错误')).length).toBeGreaterThan(0)
    expect(screen.getByText('新')).toBeTruthy()
    await waitFor(() => expect(container.querySelectorAll('.live-tail-item-main')[0]?.textContent).toContain(traceId))
    expect(screen.getByRole('link', { name: `打开 Trace ${traceId} 时间线` }).getAttribute('href')).toBe(trace.detail_url)
    expect(screen.getByRole('link', { name: `打开 Trace ${traceId} 调查工作区` }).getAttribute('href')).toBe(trace.investigation_url)
    expect(screen.getByRole('link', { name: `将 Trace ${traceId} 设为基线` }).getAttribute('href')).toBe(`/?view=trace_compare&baseline_trace_id=${traceId}`)
    expect(screen.getByRole('link', { name: `将 Trace ${traceId} 设为当前` }).getAttribute('href')).toBe(`/?view=trace_compare&current_trace_id=${traceId}`)
    await user.click(screen.getByRole('button', { name: /GET \/charge/ }))
    expect(await screen.findByText('gateway · GET /charge')).toBeTruthy()
    expect(screen.getByText('目标 span')).toBeTruthy()
    expect(screen.getAllByRole('link', { name: '设为基线' }).at(-1)?.getAttribute('href')).toBe(`/?view=trace_compare&baseline_trace_id=${traceId}`)
    expect(screen.getAllByRole('link', { name: '设为当前' }).at(-1)?.getAttribute('href')).toBe(`/?view=trace_compare&current_trace_id=${traceId}`)
    expect(document.getElementById('live-tail-span-span-1')?.className).toContain('is-error-focus')
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalled())

    await user.click(screen.getByRole('button', { name: '最新优先' }))
    await waitFor(() => expect(container.querySelectorAll('.live-tail-item-main')[0]?.textContent).toContain(olderTrace.trace_id))
    expect(screen.getByRole('button', { name: '最早优先' }).getAttribute('aria-pressed')).toBe('false')

    fireEvent.change(screen.getByRole('combobox', { name: '服务过滤' }), { target: { value: 'gateway' } })
    await waitFor(() => expect(request).toHaveBeenCalledWith(expect.stringContaining('cursor=cursor-1'), expect.anything()))
    await waitFor(() => expect(screen.getByRole('heading', { name: traceId })).toBeTruthy())
    expect(screen.getByRole('button', { name: /GET \/charge/ }).getAttribute('aria-pressed')).toBe('true')

    fireEvent.change(screen.getByRole('textbox', { name: '操作过滤' }), { target: { value: 'GET /charge' } })
    fireEvent.change(screen.getByRole('combobox', { name: '状态过滤' }), { target: { value: 'error' } })
    fireEvent.change(screen.getByRole('spinbutton', { name: '最短延迟' }), { target: { value: '10' } })
    fireEvent.change(screen.getByRole('spinbutton', { name: '最长延迟' }), { target: { value: '100' } })
    fireEvent.change(screen.getByRole('textbox', { name: '文本过滤' }), { target: { value: 'upstream' } })
    await waitFor(() => {
      const tailRequests = request.mock.calls
        .map(([input]) => new URL(String(input), window.location.origin))
        .filter(url => url.pathname === '/api/traces/live-tail')
      const latest = tailRequests.at(-1)
      expect(latest?.searchParams.get('cursor')).toBe('cursor-2')
      expect(latest?.searchParams.get('selected_trace_id')).toBe(traceId)
      expect(latest?.searchParams.get('service')).toBe('gateway')
      expect(latest?.searchParams.get('operation')).toBe('GET /charge')
      expect(latest?.searchParams.get('status')).toBe('error')
      expect(latest?.searchParams.get('min_duration_ms')).toBe('10')
      expect(latest?.searchParams.get('max_duration_ms')).toBe('100')
      expect(latest?.searchParams.get('search')).toBe('upstream')
    })
    expect(await screen.findByText('当前筛选没有匹配的 Trace')).toBeTruthy()
    expect(screen.getByRole('heading', { name: traceId })).toBeTruthy()

    await user.click(screen.getByRole('button', { name: '暂停' }))
    expect(within(screen.getByRole('region', { name: '新到达 Trace' })).getByText('已暂停')).toBeTruthy()
    const refreshCount = request.mock.calls.filter(([input]) => new URL(String(input), window.location.origin).pathname === '/api/traces/live-tail').length
    await user.click(screen.getByRole('button', { name: '刷新' }))
    await waitFor(() => {
      const nextRefreshCount = request.mock.calls.filter(([input]) => new URL(String(input), window.location.origin).pathname === '/api/traces/live-tail').length
      expect(nextRefreshCount).toBeGreaterThan(refreshCount)
    })
    await user.click(screen.getByRole('button', { name: '继续跟随' }))
    await waitFor(() => expect(request).toHaveBeenCalledWith(expect.stringContaining('cursor=cursor-2'), expect.anything()))
  }, 20_000)

  it('copies links for the selected trace and an individual span', async () => {
    const traceId = 'c'.repeat(32)
    const spanId = 'd'.repeat(16)
    const trace = {
      trace_id: traceId, operation: 'GET /charge', services: ['gateway'], status: 'ok', error: false,
      span_count: 1, started_at: '2026-01-01T00:00:00Z', arrived_at: '2026-01-01T00:00:00Z', latency_ms: 12, is_new: false,
      detail_url: '', investigation_id: null, investigation_url: null,
    }
    const request = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), window.location.origin)
      if (url.pathname === '/api/traces/live-tail') return Response.json({ traces: [trace], cursor: null, selected_trace_id: traceId, selected_trace: trace })
      if (url.pathname === `/api/traces/${traceId}`) return Response.json({ trace_id: traceId, spans: [{
        trace_id: traceId, span_id: spanId, parent_span_id: null, service: 'gateway', name: 'GET /charge', kind_name: 'SERVER',
        start_time_unix_nano: 1_000_000, end_time_unix_nano: 13_000_000, status_code: 1, http_status_code: 200,
        grpc_status_code: null, error: false, error_message: null,
      }] })
      if (url.pathname === `/api/traces/${traceId}/share-link`) {
        const query = new URLSearchParams({ view: 'service_map', trace_id: traceId })
        const targetSpan = url.searchParams.get('span_id')
        if (targetSpan) query.set('span_id', targetSpan)
        return Response.json({ url: `/?${query}#trace-detail` })
      }
      throw new Error(`Unexpected API route ${url.pathname}`)
    })
    vi.stubGlobal('fetch', request)
    originalClipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    clipboardWasOverridden = true
    const user = userEvent.setup({ writeToClipboard: false })
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    window.history.replaceState({}, '', `/?view=live_tail&trace_id=${traceId}`)

    render(<LiveTail/>)
    expect(await screen.findByText('gateway · GET /charge')).toBeTruthy()

    await user.click(screen.getByRole('button', { name: '复制链路链接' }))
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(`${window.location.origin}/?view=service_map&trace_id=${traceId}#trace-detail`))

    await user.click(screen.getByRole('button', { name: `复制调用 ${spanId} 的分享链接` }))
    await waitFor(() => expect(writeText).toHaveBeenLastCalledWith(`${window.location.origin}/?view=service_map&trace_id=${traceId}&span_id=${spanId}#trace-detail`))
    const shareRequests = request.mock.calls
      .map(([input]) => new URL(String(input), window.location.origin))
      .filter(url => url.pathname === `/api/traces/${traceId}/share-link`)
    expect(shareRequests.map(url => url.searchParams.get('span_id'))).toEqual([null, spanId])
  })
})
