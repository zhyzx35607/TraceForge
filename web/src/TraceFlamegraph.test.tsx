// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import TraceFlamegraph from './TraceFlamegraph'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('追踪火焰图', () => {
  it('搜索并定位跨度、缩放、查看原始详情，再下载 SVG', async () => {
    const traceId = 'a'.repeat(32)
    const rows = [
      { span_id: 'root', parent_span_id: null, name: 'POST /checkout', service: 'checkout', start_offset_ms: 0, duration_ms: 100, exclusive_ms: 20, depth: 0, row: 0, call_count: 1, raw: { attributes: { request_id: 'req-1' } }, detail_url: `/?view=live_tail&trace_id=${traceId}&span_id=root` },
      { span_id: 'child-a', parent_span_id: 'root', name: 'SELECT orders', service: 'database', start_offset_ms: 10, duration_ms: 60, exclusive_ms: 60, depth: 1, row: 1, call_count: 1, raw: { attributes: { db: 'orders' } }, detail_url: `/?view=live_tail&trace_id=${traceId}&span_id=child-a` },
      { span_id: 'child-b', parent_span_id: 'root', name: 'SELECT inventory', service: 'database', start_offset_ms: 30, duration_ms: 60, exclusive_ms: 60, depth: 1, row: 2, call_count: 1, raw: { attributes: { db: 'inventory' } }, detail_url: `/?view=live_tail&trace_id=${traceId}&span_id=child-b` },
    ]
    const graph = {
      trace_id: traceId, total_duration_ms: 100, span_count: rows.length, row_count: rows.length, rows,
      groups: [{ service: 'database', name: 'SELECT orders', call_count: 1, total_duration_ms: 60, exclusive_ms: 60, span_ids: ['child-a'] }],
    }
    const nextTraceId = 'b'.repeat(32)
    const nextGraph = { ...graph, trace_id: nextTraceId }
    let releaseNext!: (response: Response) => void
    const nextResponse = new Promise<Response>(resolve => { releaseNext = resolve })
    const svg = '<svg xmlns="http://www.w3.org/2000/svg"><text>SELECT inventory</text></svg>'
    const request = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), window.location.origin)
      if (url.pathname === `/api/traces/${traceId}/flamegraph`) return Response.json(graph)
      if (url.pathname === `/api/traces/${nextTraceId}/flamegraph`) return nextResponse
      if (url.pathname === `/api/traces/${traceId}/flamegraph.svg`) return new Response(svg, { headers: { 'Content-Type': 'image/svg+xml' } })
      throw new Error(`Unexpected API path ${url.pathname}`)
    })
    vi.stubGlobal('fetch', request)
    const objectUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:flamegraph')
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const downloads: Array<{ name: string; href: string }> = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      downloads.push({ name: this.download, href: this.href })
    })

    const { container, rerender } = render(<TraceFlamegraph traceId={traceId}/>)
    expect(await screen.findByRole('heading', { name: 'POST /checkout' })).toBeTruthy()
    fireEvent.change(screen.getByRole('textbox', { name: '搜索跨度' }), { target: { value: 'select' } })
    expect(screen.getByText('找到 2 个跨度')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '定位跨度 SELECT orders' }))
    const chart = screen.getByRole('img', { name: '跨度时间火焰图' })
    const focusedWidth = Number(chart.getAttribute('data-range-end')) - Number(chart.getAttribute('data-range-start'))
    fireEvent.click(screen.getByRole('button', { name: '放大' }))
    const zoomedWidth = Number(chart.getAttribute('data-range-end')) - Number(chart.getAttribute('data-range-start'))
    expect(zoomedWidth).toBeCloseTo(focusedWidth / 2)

    fireEvent.click(screen.getByRole('button', { name: /database · SELECT inventory/ }))
    expect(screen.getByRole('heading', { name: 'SELECT inventory' })).toBeTruthy()
    expect(within(screen.getByRole('region', { name: '选中跨度详情' })).getAllByText('60 ms')).toHaveLength(2)
    fireEvent.click(screen.getByText('原始跨度 JSON'))
    expect(screen.getByText(/"db": "inventory"/)).toBeTruthy()
    expect(screen.getByRole('link', { name: '查看原始跨度详情' }).getAttribute('href')).toBe(rows[2]!.detail_url)

    fireEvent.click(screen.getByRole('button', { name: '导出 SVG' }))
    await waitFor(() => expect(downloads).toHaveLength(1))
    expect(downloads[0]).toEqual({ name: `traceforge-${traceId}-flamegraph.svg`, href: 'blob:flamegraph' })
    expect(request).toHaveBeenCalledWith(`/api/traces/${traceId}/flamegraph.svg`, expect.objectContaining({ cache: 'no-store' }))
    expect(await (objectUrl.mock.calls[0]![0] as Blob).text()).toBe(svg)
    expect(container.querySelector('[data-span-id="child-b"]')?.getAttribute('aria-pressed')).toBe('true')

    request.mockResolvedValueOnce(new Response('<html>页面</html>', { headers: { 'Content-Type': 'text/html' } }))
    fireEvent.click(screen.getByRole('button', { name: '导出 SVG' }))
    expect((await screen.findByRole('alert')).textContent).toContain('服务没有返回 SVG 火焰图')
    expect(downloads).toHaveLength(1)

    rerender(<TraceFlamegraph traceId={nextTraceId}/>)
    expect(screen.queryByRole('img', { name: '跨度时间火焰图' })).toBeNull()
    expect(screen.queryByRole('region', { name: '选中跨度详情' })).toBeNull()
    expect((screen.getByRole('button', { name: '导出 SVG' }) as HTMLButtonElement).disabled).toBe(true)
    releaseNext(Response.json(nextGraph))
    expect(await screen.findByRole('heading', { name: 'POST /checkout' })).toBeTruthy()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.queryByText('找到 2 个跨度')).toBeNull()
    expect((screen.getByRole('textbox', { name: '搜索跨度' }) as HTMLInputElement).value).toBe('')
    expect(within(screen.getByRole('region', { name: '选中跨度详情' })).getByRole('heading', { name: 'POST /checkout' })).toBeTruthy()
  }, 20_000)
})
