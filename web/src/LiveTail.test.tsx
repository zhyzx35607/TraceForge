// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import LiveTail from './LiveTail'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('live trace tail', () => {
  it('shows a new error trace, opens its timeline, and retains selection and cursor after filtering', async () => {
    const traceId = 'a'.repeat(32)
    const trace = {
      trace_id: traceId, operation: 'GET /charge', services: ['gateway'], status: 'error', error: true,
      span_count: 1, started_at: '2026-01-01T00:00:00Z', latency_ms: 42, is_new: true,
      detail_url: `/?view=service_map&trace_id=${traceId}#trace-detail`,
    }
    const request = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), window.location.origin)
      if (url.pathname === '/api/traces/live-tail') {
        const cursor = url.searchParams.get('cursor')
        return Response.json({ traces: [{ ...trace, is_new: !cursor }], cursor: cursor ? 'cursor-2' : 'cursor-1' })
      }
      if (url.pathname === `/api/traces/${traceId}`) return Response.json({ trace_id: traceId, spans: [{
        trace_id: traceId, span_id: 'span-1', parent_span_id: null, service: 'gateway', name: 'GET /charge', kind_name: 'SERVER',
        start_time_unix_nano: 1_000_000, end_time_unix_nano: 43_000_000, status_code: 2, http_status_code: 500,
        grpc_status_code: null, error: true, error_message: 'upstream failed',
      }] })
      throw new Error(`Unexpected API route ${url.pathname}`)
    })
    vi.stubGlobal('fetch', request)

    const user = userEvent.setup()
    render(<LiveTail/>)

    expect(await screen.findByText('ERROR')).toBeTruthy()
    expect(screen.getByText('NEW')).toBeTruthy()
    await user.click(screen.getByRole('button', { name: /GET \/charge/ }))
    expect(await screen.findByText('gateway · GET /charge')).toBeTruthy()

    fireEvent.change(screen.getByRole('combobox', { name: '服务过滤' }), { target: { value: 'gateway' } })
    await waitFor(() => expect(request).toHaveBeenCalledWith(expect.stringContaining('cursor=cursor-1'), expect.anything()))
    await waitFor(() => expect(screen.getByRole('heading', { name: traceId })).toBeTruthy())
    expect(screen.getByRole('button', { name: /GET \/charge/ }).getAttribute('aria-pressed')).toBe('true')

    await user.click(screen.getByRole('button', { name: '暂停' }))
    expect(screen.getByText('已暂停')).toBeTruthy()
    await user.click(screen.getByRole('button', { name: '继续跟随' }))
    await waitFor(() => expect(request).toHaveBeenCalledWith(expect.stringContaining('cursor=cursor-2'), expect.anything()))
  }, 20_000)
})
