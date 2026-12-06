// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ErrorGroups from './ErrorGroups'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const traceId = 'a'.repeat(32)
const exceptionGroup = {
  id: 'timeout-group', exception_type: 'TimeoutError', message: 'upstream timed out', count: 2,
  first_seen: '2026-01-01T00:00:00Z', last_seen: '2026-01-01T01:00:00Z', services: ['checkout'],
  representative: { trace_id: traceId, span_id: 'b'.repeat(16), service: 'checkout', time: '2026-01-01T01:00:00Z' },
}

describe('错误聚合', () => {
  it('展示重复异常，按服务和关键词筛选，并提供精确错误 span 链接', async () => {
    const trace = {
      trace_id: traceId, span_id: 'b'.repeat(16), service: 'checkout', time: '2026-01-01T01:00:00Z',
      exception_type: 'TimeoutError', message: 'upstream timed out', span_count: 4,
    }
    const request = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), window.location.origin)
      if (url.pathname === '/api/error-groups') return Response.json({
        groups: [exceptionGroup],
        unclassified_failures: { count: 0, first_seen: null, last_seen: null, services: [], representative: null },
      })
      if (url.pathname === '/api/error-groups/timeout-group') return Response.json({ group: exceptionGroup, traces: [trace] })
      throw new Error(`Unexpected API route ${url.pathname}`)
    })
    vi.stubGlobal('fetch', request)

    const user = userEvent.setup()
    render(<ErrorGroups/>)

    expect(await screen.findByText('upstream timed out')).toBeTruthy()
    expect(screen.getByText('2 次')).toBeTruthy()
    await user.click(screen.getByRole('button', { name: /TimeoutError/ }))
    expect(await screen.findByText('查看错误 span')).toBeTruthy()
    const link = screen.getByRole('link', { name: /打开 .* 的错误 span/ })
    expect(link.getAttribute('href')).toContain(`view=live_tail&trace_id=${traceId}&span_id=${'b'.repeat(16)}`)
    expect(link.getAttribute('href')).toContain(`#live-tail-span-${'b'.repeat(16)}`)

    fireEvent.change(screen.getByRole('textbox', { name: '按服务筛选' }), { target: { value: 'checkout' } })
    fireEvent.change(screen.getByRole('textbox', { name: '搜索异常类型或消息' }), { target: { value: 'timeout' } })
    await waitFor(() => {
      const requests = request.mock.calls.map(([input]) => new URL(String(input), window.location.origin))
      const summary = requests.filter(url => url.pathname === '/api/error-groups').at(-1)
      const detail = requests.filter(url => url.pathname === '/api/error-groups/timeout-group').at(-1)
      expect(summary?.searchParams.get('service')).toBe('checkout')
      expect(summary?.searchParams.get('keyword')).toBe('timeout')
      expect(summary?.searchParams.has('after')).toBe(true)
      expect(detail?.searchParams.get('service')).toBe('checkout')
      expect(detail?.searchParams.get('keyword')).toBe('timeout')
    })
  }, 20_000)

  it('将没有异常内容的失败请求单独展示，并可查看其真实 trace', async () => {
    const request = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), window.location.origin)
      if (url.pathname === '/api/error-groups') return Response.json({
        groups: [],
        unclassified_failures: {
          count: 1, first_seen: '2026-01-01T00:00:00Z', last_seen: '2026-01-01T00:00:00Z', services: ['gateway'],
          representative: { trace_id: traceId, span_id: 'c'.repeat(16), service: 'gateway', time: '2026-01-01T00:00:00Z' },
        },
      })
      if (url.pathname === '/api/error-groups/unclassified') return Response.json({ group: null, traces: [{
        trace_id: traceId, span_id: 'c'.repeat(16), service: 'gateway', time: '2026-01-01T00:00:00Z',
        exception_type: '', message: '', span_count: 2,
      }] })
      throw new Error(`Unexpected API route ${url.pathname}`)
    })
    vi.stubGlobal('fetch', request)

    const user = userEvent.setup()
    render(<ErrorGroups/>)
    await user.click(await screen.findByRole('button', { name: /未记录异常内容/ }))

    expect(await screen.findByText('没有记录异常消息')).toBeTruthy()
    expect(screen.getByRole('link', { name: /打开 .* 的错误 span/ }).getAttribute('href')).toContain('span_id=' + 'c'.repeat(16))
    expect(request).toHaveBeenCalledWith(expect.stringContaining('/api/error-groups/unclassified?'), expect.anything())
  })
})
