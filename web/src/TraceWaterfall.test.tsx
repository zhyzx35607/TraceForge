// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import sample from '../../examples/traces/investigation-sample.json'
import TraceWaterfall from './TraceWaterfall'
import type { ServiceTraceSpan } from './types'

const rawSpans = sample.resourceSpans.flatMap(resourceSpan => resourceSpan.scopeSpans.flatMap(scope => scope.spans))
const traceId = rawSpans[0]!.traceId
const service = sample.resourceSpans[0]!.resource.attributes.find(attribute => attribute.key === 'service.name')!.value.stringValue
const spans: ServiceTraceSpan[] = rawSpans.map(span => {
  const attributes = Object.fromEntries(span.attributes.map(attribute => [attribute.key, attribute.value]))
  return {
    trace_id: span.traceId,
    span_id: span.spanId,
    parent_span_id: span.parentSpanId || null,
    service,
    name: span.name,
    kind_name: span.kind === 2 ? 'SERVER' : 'CLIENT',
    start_time_unix_nano: Number(span.startTimeUnixNano),
    end_time_unix_nano: Number(span.endTimeUnixNano),
    status_code: span.status.code,
    http_status_code: attributes['http.status_code'] && 'intValue' in attributes['http.status_code'] ? Number(attributes['http.status_code'].intValue) : null,
    grpc_status_code: null,
    error: span.status.code === 2,
  }
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('链路瀑布图 PNG 导出', () => {
  it('孤立的父子循环仍逐条展示且不会递归卡住', () => {
    const cyclicSpans = spans.map((span, index) => ({ ...span, parent_span_id: spans[(index + spans.length - 1) % spans.length]!.span_id }))
    render(<TraceWaterfall traceId={traceId} spans={cyclicSpans}/> )

    expect(screen.getByText(`${cyclicSpans.length}/${cyclicSpans.length} 个可见 span · 可收起父调用`)).toBeTruthy()
    for (const span of cyclicSpans) expect(screen.getByText(`${span.service} · ${span.name}`)).toBeTruthy()
  })

  it('从真实 OTLP 样例按当前展开状态导出包含 trace、调用、耗时、父子关系和时间刻度的 PNG', async () => {
    const labels: string[] = []
    const finalTickPlacements: Array<{ x: number; alignment: CanvasTextAlign }> = []
    const context = {
      fillText: vi.fn(function (this: CanvasRenderingContext2D, value: string, x: number) {
        labels.push(value)
        if (value === '+250.00 ms') finalTickPlacements.push({ x, alignment: this.textAlign })
      }),
      scale: vi.fn(), fillRect: vi.fn(), beginPath: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), stroke: vi.fn(),
    } as unknown as CanvasRenderingContext2D
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(context)
    vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation(callback => callback(new Blob(['png'], { type: 'image/png' })))
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:waterfall')
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const downloads: string[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      downloads.push(this.download)
    })

    render(<TraceWaterfall traceId={traceId} title="样例订单链路" spans={spans}/> )
    fireEvent.click(screen.getByRole('button', { name: '收起 POST /checkout' }))
    fireEvent.click(screen.getByRole('button', { name: '导出瀑布图 PNG' }))
    await waitFor(() => expect(downloads).toHaveLength(1))
    expect(labels).toEqual(expect.arrayContaining([
      '样例订单链路', `Trace ${traceId}`, '3 个 span · 250.00 ms',
      'checkout-api · POST /checkout', '父 根 · 250.00 ms',
      '+0.00 ms', '+62.50 ms', '+125.00 ms', '+187.50 ms', '+250.00 ms',
    ]))
    expect(finalTickPlacements).toEqual([{ x: 1408, alignment: 'right' }])
    expect(labels).not.toContain('checkout-api · SELECT orders')

    labels.length = 0
    fireEvent.click(screen.getByRole('button', { name: '展开 POST /checkout' }))
    fireEvent.click(screen.getByRole('button', { name: '导出瀑布图 PNG' }))
    await waitFor(() => expect(downloads).toHaveLength(2))
    expect(labels).toEqual(expect.arrayContaining([
      `Trace ${traceId}`, 'checkout-api · POST /checkout', '父 根 · 250.00 ms',
      'checkout-api · SELECT orders', '父 1111111111111111 · 190.00 ms',
      'checkout-api · orders query', '父 2222222222222222 · 170.00 ms',
      '+0.00 ms', '+62.50 ms', '+125.00 ms', '+187.50 ms', '+250.00 ms',
    ]))
    expect(finalTickPlacements).toEqual([
      { x: 1408, alignment: 'right' },
      { x: 1408, alignment: 'right' },
    ])
    expect(downloads).toEqual([`traceforge-${traceId}-waterfall.png`, `traceforge-${traceId}-waterfall.png`])
  })
})

describe('链路瀑布图交互', () => {
  it('筛选时保留父级上下文，点击跨度展示输入输出并能定位父级', () => {
    const detailSpans = spans.map((span, index) => index === 2 ? {
      ...span,
      attributes: [{ key: 'db.system', value: 'postgresql' }],
      http_request: { query: 'SELECT id FROM orders' },
      http_response: { row_count: 3 },
      events: [{ name: 'query.start', time_unix_nano: span.start_time_unix_nano + 1_000_000 }],
    } : span)
    render(<TraceWaterfall traceId={traceId} spans={detailSpans}/> )

    const filter = screen.getByRole('textbox', { name: '按跨度名称筛选' })
    fireEvent.change(filter, { target: { value: 'orders query' } })
    expect(screen.getByText('POST /checkout')).toBeTruthy()
    expect(screen.getByText('SELECT orders')).toBeTruthy()
    expect(screen.getByText('orders query')).toBeTruthy()
    expect(screen.queryByText('GET /unused')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: '查看 orders query 详情' }))
    const details = screen.getByRole('complementary', { name: '跨度详情' })
    expect(details.textContent).toContain('SELECT id FROM orders')
    expect(details.textContent).toContain('row_count')
    expect(details.textContent).toContain('query.start')
    expect(details.textContent).toContain('db.system')

    fireEvent.click(screen.getByRole('button', { name: '定位父跨度' }))
    expect((filter as HTMLInputElement).value).toBe('')
    expect(details.querySelector(`#trace-waterfall-span-2222222222222222`)?.className).toContain('selected')
    expect(screen.getByText('SELECT orders')).toBeTruthy()
  })

  it('显示并行重叠区间，并按缩放按钮改变时间轴宽度', () => {
    const parallelSpan: ServiceTraceSpan = {
      ...spans[0]!,
      span_id: '4444444444444444',
      name: 'GET /inventory',
      start_time_unix_nano: spans[0]!.start_time_unix_nano + 50_000_000,
      end_time_unix_nano: spans[0]!.start_time_unix_nano + 110_000_000,
    }
    render(<TraceWaterfall traceId={traceId} spans={[...spans, parallelSpan]}/> )

    expect(document.querySelector('.trace-waterfall-parallel-band')?.getAttribute('title')).toContain('并行执行')
    const chart = document.querySelector('.trace-waterfall-chart') as HTMLDivElement
    expect(chart.style.width).toBe('100%')
    fireEvent.click(screen.getByRole('button', { name: '放大时间轴' }))
    expect(screen.getByText('125%')).toBeTruthy()
    expect(chart.style.width).toBe('125%')
    fireEvent.click(screen.getByRole('button', { name: '适合宽度' }))
    expect(screen.getByText('100%')).toBeTruthy()
  })
})
