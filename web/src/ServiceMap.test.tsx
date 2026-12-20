// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ServiceMap from './ServiceMap'

let originalScrollIntoView: PropertyDescriptor | undefined
let originalAnimationFrame: PropertyDescriptor | undefined

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  if (originalScrollIntoView) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', originalScrollIntoView)
  else Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView')
  if (originalAnimationFrame) Object.defineProperty(window, 'requestAnimationFrame', originalAnimationFrame)
  else Reflect.deleteProperty(window, 'requestAnimationFrame')
  originalScrollIntoView = undefined
  originalAnimationFrame = undefined
  window.history.replaceState({}, '', '/')
})

describe('service map navigation', () => {
  it.each([
    { label: '链路', query: '', targetId: 'trace-detail' },
    { label: '调用', query: '&span_id=call-target', targetId: 'trace-span-call-target' },
  ])('异步打开分享的$label链接后定位到对应详情', async ({ query, targetId }) => {
    const traceId = 'e'.repeat(32)
    const spans = [
      { trace_id: traceId, span_id: 'other-span', parent_span_id: null, service: 'gateway', name: 'GET /health', kind_name: 'SERVER', start_time_unix_nano: 1, end_time_unix_nano: 2, status_code: 1, http_status_code: 200, grpc_status_code: null, error: false },
      { trace_id: traceId, span_id: 'call-target', parent_span_id: null, service: 'billing', name: 'POST /charge', kind_name: 'SERVER', start_time_unix_nano: 2, end_time_unix_nano: 3, status_code: 1, http_status_code: 200, grpc_status_code: null, error: false },
    ]
    let resolveTrace: ((response: Response) => void) | undefined
    const request = vi.fn(async (path: string) => {
      if (path === '/api/saved-queries') return Response.json([])
      if (path.startsWith('/api/traces/search')) return Response.json({ traces: [], total: 0 })
      if (path === '/api/service-map') return Response.json({ nodes: [], edges: [], span_count: 0 })
      if (path === `/api/traces/${traceId}`) return new Promise<Response>(resolve => { resolveTrace = resolve })
      if (path === `/api/traces/${traceId}/service-timing`) return Response.json({ trace_id: traceId, services: [], selected_service: null, requests: spans })
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    const scrolledIds: string[] = []
    originalScrollIntoView = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView')
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
      configurable: true,
      value: function (this: HTMLElement) { scrolledIds.push(this.id) },
    })
    originalAnimationFrame = Object.getOwnPropertyDescriptor(window, 'requestAnimationFrame')
    Object.defineProperty(window, 'requestAnimationFrame', {
      configurable: true,
      value: (callback: FrameRequestCallback) => { callback(0); return 0 },
    })
    window.history.replaceState({}, '', `/?view=service_map&trace_id=${traceId}${query}#trace-detail`)
    render(<ServiceMap />)

    await waitFor(() => expect(request).toHaveBeenCalledWith(`/api/traces/${traceId}`, expect.any(Object)))
    expect(scrolledIds).toEqual([])
    resolveTrace?.(Response.json({ trace_id: traceId, spans }))
    expect(await screen.findByText('链路详情')).toBeTruthy()
    expect(await screen.findByRole('region', { name: '链路瀑布图' })).toBeTruthy()
    expect(screen.getByRole('button', { name: '导出瀑布图 PNG' })).toBeTruthy()
    await waitFor(() => expect(scrolledIds).toContain(targetId))
  }, 20_000)

  it('从搜索结果打开 trace 后展示完整时间线并可查看 span 详情', async () => {
    const traceId = 'f'.repeat(32)
    const spans = [
      { trace_id: traceId, span_id: 'root-span', parent_span_id: null, service: 'checkout', name: 'POST /checkout', kind_name: 'SERVER', start_time_unix_nano: 1_000_000_000, end_time_unix_nano: 1_010_000_000, status_code: 1, http_status_code: 200, grpc_status_code: null, error: false },
      { trace_id: traceId, span_id: 'billing-span', parent_span_id: 'root-span', service: 'billing', name: 'SELECT orders', kind_name: 'CLIENT', start_time_unix_nano: 1_002_000_000, end_time_unix_nano: 1_006_000_000, status_code: 1, http_status_code: 200, grpc_status_code: null, error: false },
      { trace_id: traceId, span_id: 'database-span', parent_span_id: 'billing-span', service: 'orders-db', name: 'orders query', kind_name: 'SERVER', start_time_unix_nano: 1_003_000_000, end_time_unix_nano: 1_005_000_000, status_code: 1, http_status_code: 200, grpc_status_code: null, error: false },
    ]
    const request = vi.fn(async (path: string) => {
      if (path === '/api/saved-queries') return Response.json([])
      if (path.startsWith('/api/traces/search')) return Response.json({ traces: [{ trace_id: traceId, span_count: 3, services: ['checkout', 'billing', 'orders-db'], started_at: '2026-01-01T00:00:00Z' }], total: 1 })
      if (path === '/api/service-map') return Response.json({ nodes: [], edges: [], span_count: 3 })
      if (path === `/api/traces/${traceId}`) return Response.json({ trace_id: traceId, spans })
      if (path === `/api/traces/${traceId}/service-timing`) return Response.json({ trace_id: traceId, services: [], selected_service: null, requests: spans })
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    const user = userEvent.setup()
    render(<ServiceMap />)

    expect(await screen.findByText(traceId)).toBeTruthy()
    await user.click(screen.getByRole('button', { name: '打开' }))

    expect(await screen.findByText('链路详情')).toBeTruthy()
    expect(screen.getByRole('heading', { name: traceId })).toBeTruthy()
    expect(await screen.findByRole('region', { name: '链路瀑布图' })).toBeTruthy()
    for (const span of spans) {
      const spanArticle = document.getElementById(`trace-span-${span.span_id}`)
      expect(spanArticle).toBeTruthy()
      expect(within(spanArticle!).getByText(span.service, { selector: 'strong' })).toBeTruthy()
      expect(within(spanArticle!).getByText(`${span.kind_name} · ${span.name}`)).toBeTruthy()
    }

    await user.click(screen.getByRole('button', { name: /查看 SELECT orders · 开始/ }))
    const detail = await screen.findByRole('complementary', { name: '跨度详情' })
    expect(within(detail).getByText('Span ID：billing-span')).toBeTruthy()
  })

  it('creates an editable redacted request and copies a Python reproduction', async () => {
    const traceId = 'c'.repeat(32)
    const span = { trace_id: traceId, span_id: 'client-span', parent_span_id: null, service: 'checkout',
      name: 'POST /checkout', kind_name: 'CLIENT', start_time_unix_nano: 1_000_000, end_time_unix_nano: 6_000_000,
      status_code: 2, http_status_code: 503, grpc_status_code: null, error: true, http_repro_available: true }
    const unapprovedCanary = 'LOCAL_UNAPPROVED_CANARY_DO_NOT_COPY'
    const repro = { trace_id: traceId, span_id: span.span_id, trace_url: `/?view=service_map&trace_id=${traceId}#trace-${traceId}`,
      method: 'POST', url: 'http://127.0.0.1:8787/checkout', headers: { Authorization: `Bearer ${unapprovedCanary}`, 'Content-Type': 'application/json' },
      query: [{ name: 'attempt', value: '1' }], body: '{"sku":"SKU-1"}', expected_status: 503, response_headers: { 'content-type': 'application/json' },
      request_duration_ms: 5, service: 'checkout', name: span.name }
    const request = vi.fn(async (path: string, options: RequestInit = {}) => {
      if (path === '/api/saved-queries') return Response.json([])
      if (path.startsWith('/api/traces/search')) return Response.json({ traces: [{ trace_id: traceId, span_count: 1, services: ['checkout'], started_at: '2026-01-01T00:00:00Z' }], total: 1 })
      if (path === '/api/service-map') return Response.json({ nodes: [], edges: [], span_count: 1 })
      if (path === `/api/traces/${traceId}`) return Response.json({ trace_id: traceId, spans: [span] })
      if (path === `/api/traces/${traceId}/service-timing`) return Response.json({ trace_id: traceId, services: [], selected_service: null, requests: [span] })
      if (path === `/api/traces/${traceId}/spans/client-span/repro-case` && options.method === 'POST') return Response.json(repro)
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    const user = userEvent.setup()
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    render(<ServiceMap/>)

    await user.click(await screen.findByRole('button', { name: '打开' }))
    await user.click(await screen.findByRole('button', { name: '生成重放命令' }))
    const reproCase = await screen.findByRole('region', { name: 'HTTP 请求重放' })
    expect(within(reproCase).getByText('POST http://127.0.0.1:8787/checkout', { selector: 'strong' })).toBeTruthy()
    expect(screen.getByText('503', { selector: 'strong' })).toBeTruthy()
    expect(screen.getByRole('link', { name: /打开源 trace/ }).getAttribute('href')).toContain(traceId)
    expect((screen.getByLabelText('重放命令') as HTMLTextAreaElement).value).toContain('curl --silent')
    await user.click(screen.getByRole('button', { name: '复制' }))
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1))
    const copiedCurl = writeText.mock.calls[0]?.[0] as string
    expect(copiedCurl).toContain('curl --silent')
    expect(copiedCurl).not.toContain(unapprovedCanary)
    await user.click(screen.getByRole('button', { name: '请求头 字段环境变量 1' }))
    await user.click(screen.getByRole('button', { name: 'JSON' }))
    const jsonArtifact = (screen.getByLabelText('重放命令') as HTMLTextAreaElement).value
    expect(jsonArtifact).toContain('"response_headers"')
    expect(jsonArtifact).toContain('"request_duration_ms": 5')
    expect(jsonArtifact).toContain('"trace_url"')
    await user.click(screen.getByRole('button', { name: 'Python' }))
    expect((screen.getByLabelText('重放命令') as HTMLTextAreaElement).value).toContain('os.environ["AUTHORIZATION"]')
    await user.click(screen.getByRole('button', { name: '复制' }))
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(expect.stringContaining('urllib.request')))
    expect(await screen.findByRole('button', { name: '已复制' })).toBeTruthy()
    expect(request).toHaveBeenCalledWith(`/api/traces/${traceId}/spans/client-span/repro-case`, expect.objectContaining({ method: 'POST' }))
  }, 20_000)

  it('ranks calls and duration, applies the time range, and opens the exact trace spans', async () => {
    const edge = {
      id: 'edge-a', source: 'gateway', target: 'billing', relation: 'observed', calls: 1, errors: 0,
      trace_count: 1, client_duration_ms: { count: 1, total: 3, min: 3, average: 3, max: 3 },
    }
    const catalogEdge = { ...edge, id: 'edge-b', target: 'catalog', calls: 2, errors: 1,
      client_duration_ms: { count: 2, min: 1, average: 1, max: 1 } }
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
      '/api/service-map': { nodes: [{ id: 'gateway', service: 'gateway', spans: 2 }, { id: 'billing', service: 'billing', spans: 1 }, { id: 'catalog', service: 'catalog', spans: 1 }], edges: [edge, catalogEdge], span_count: 4 },
      '/api/service-map/edges/edge-a': { edge, calls, trace_ids: [trace.trace_id] },
      '/api/saved-queries': [],
      '/api/traces/search': { traces: [], total: 0 },
      [`/api/traces/${trace.trace_id}`]: trace,
      [`/api/traces/${trace.trace_id}/service-timing`]: { trace_id: trace.trace_id, services: [], selected_service: null, requests: trace.spans },
    }
    const request = vi.fn(async (path: string) => {
      const pathname = new URL(path, 'http://localhost').pathname
      if (!(pathname in responses)) throw new Error(`Unexpected API path ${path}`)
      return Response.json(responses[pathname])
    })
    vi.stubGlobal('fetch', request)
    const user = userEvent.setup()
    render(<ServiceMap/>)

    const heatTable = await screen.findByRole('table', { name: '调用关系热度' })
    let firstRelation = within(heatTable).getAllByRole('row')[1]
    expect(within(firstRelation).getAllByRole('cell').map(cell => cell.textContent)).toEqual(['gateway → catalog', '2', '1', '2.00 ms', '1.00 ms'])
    await user.selectOptions(screen.getByRole('combobox', { name: '关系热度' }), 'total_duration')
    firstRelation = within(heatTable).getAllByRole('row')[1]
    expect(within(firstRelation).getByRole('button').textContent).toBe('gateway → billing')
    await user.selectOptions(screen.getByRole('combobox', { name: '关系热度' }), 'average_duration')
    expect(within(heatTable).getAllByRole('row')[1].textContent).toContain('gateway → billing')

    const from = '2026-01-01T00:00'
    const until = '2026-01-02T00:00'
    fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: from } })
    fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: until } })
    const range = `?after=${Date.parse(from) / 1000}&before=${Date.parse(until) / 1000}`
    await waitFor(() => expect(request).toHaveBeenCalledWith(`/api/service-map${range}`, expect.any(Object)))
    await user.click(await screen.findByRole('button', { name: '查看 gateway → billing 的关联链路' }))
    expect(await screen.findByText('客户端调用耗时')).toBeTruthy()
    expect(request).toHaveBeenCalledWith(`/api/service-map/edges/edge-a${range}`, expect.any(Object))
    await user.click(screen.getByRole('button', { name: '查看实际 spans' }))
    expect(await screen.findByText(/parent gateway-root/)).toBeTruthy()
    expect(screen.getByText(/SERVER.*\/charge/)).toBeTruthy()
    await waitFor(() => expect(request).toHaveBeenCalledWith(`/api/traces/${trace.trace_id}`, expect.any(Object)))

    const exactServiceInput = screen.getByRole('textbox', { name: '服务（精确匹配）' })
    await user.type(exactServiceInput, 'BILLING')
    expect(await screen.findByRole('button', { name: /gateway 到 billing/ })).toBeTruthy()
    expect(screen.queryByRole('button', { name: /gateway 到 catalog/ })).toBeNull()
    expect(screen.queryByText('catalog')).toBeNull()
    await user.clear(exactServiceInput)

    await user.type(screen.getByRole('textbox', { name: '搜索服务' }), 'catalog')
    expect(await screen.findByText('catalog')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /gateway 到 billing/ })).toBeNull()
    expect(await screen.findByText('选择一条连接')).toBeTruthy()
  }, 20_000)

  it('zooms the graph and scopes graph and edge details to selected traces', async () => {
    const firstTrace = '1'.repeat(32)
    const secondTrace = '2'.repeat(32)
    const edge = { id: 'edge-scoped', source: 'gateway', target: 'billing', relation: 'observed', calls: 2, errors: 1,
      trace_count: 2, client_duration_ms: { count: 2, total: 6, min: 2, average: 3, max: 4 } }
    const graphRequests: string[] = []
    const edgeRequests: string[] = []
    const request = vi.fn(async (path: string) => {
      const url = new URL(path, 'http://localhost')
      if (url.pathname === '/api/saved-queries') return Response.json([])
      if (url.pathname === '/api/traces/search') return Response.json({ traces: [
        { trace_id: firstTrace, span_count: 2, services: ['gateway', 'billing'], started_at: '2026-01-01T00:00:00Z' },
        { trace_id: secondTrace, span_count: 2, services: ['gateway', 'billing'], started_at: '2026-01-01T00:00:01Z' },
      ], total: 2 })
      if (url.pathname === '/api/service-map') {
        graphRequests.push(path)
        return Response.json({ nodes: [{ id: 'gateway', service: 'gateway', spans: 2 }, { id: 'billing', service: 'billing', spans: 2 }], edges: [edge], span_count: 4 })
      }
      if (url.pathname === '/api/service-map/edges/edge-scoped') {
        edgeRequests.push(path)
        return Response.json({ edge, calls: [], trace_ids: [firstTrace, secondTrace] })
      }
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    const user = userEvent.setup()
    render(<ServiceMap/>)

    const edgeGraphic = await screen.findByRole('button', { name: 'gateway 到 billing，2 次调用，1 次错误' })
    const graphicGroup = edgeGraphic.parentElement
    expect(graphicGroup?.getAttribute('transform')).toContain('scale(1)')
    await user.click(screen.getByRole('button', { name: '放大服务图' }))
    expect(graphicGroup?.getAttribute('transform')).toContain('scale(1.25)')
    await user.click(screen.getByRole('button', { name: '重置服务图缩放' }))
    expect(graphicGroup?.getAttribute('transform')).toContain('scale(1)')

    await user.click(screen.getByRole('checkbox', { name: `选择 Trace ${firstTrace}` }))
    await user.click(screen.getByRole('checkbox', { name: `选择 Trace ${secondTrace}` }))
    await user.click(screen.getByRole('checkbox', { name: '仅显示所选 traces' }))
    const scopedQuery = `?trace_id=${firstTrace}&trace_id=${secondTrace}`
    await waitFor(() => expect(graphRequests).toContain(`/api/service-map${scopedQuery}`))
    await user.click(screen.getByRole('button', { name: '查看 gateway → billing 的关联链路' }))
    await waitFor(() => expect(edgeRequests).toContain(`/api/service-map/edges/edge-scoped${scopedQuery}`))
    expect(await screen.findByText('已观测的服务关系')).toBeTruthy()
  })

  it('previews the selected redactions and downloads the same trace report HTML', async () => {
    const traceId = 'f'.repeat(32)
    const edge = { id: 'edge-report', source: 'gateway', target: 'checkout', relation: 'observed', calls: 1, errors: 1,
      trace_count: 1, client_duration_ms: { count: 1, min: 10, average: 10, max: 10 } }
    const call = { trace_id: traceId, span_id: 'client-span', client_span_id: 'client-span', server_span_ids: [], span_ids: ['client-span'],
      started_at_unix_nano: 1, started_at: '2026-01-01T00:00:00Z', name: 'GET /check', error: true, duration_ms: 10, duration_source: 'client span' }
    const span = { trace_id: traceId, span_id: 'client-span', parent_span_id: null, service: 'checkout', name: 'GET /check', kind_name: 'CLIENT',
      start_time_unix_nano: 1, end_time_unix_nano: 2, status_code: 2, http_status_code: 500, grpc_status_code: null, error: true }
    const reportRequests: string[] = []
    const request = vi.fn(async (path: string) => {
      if (path === '/api/saved-queries') return Response.json([])
      if (path.startsWith('/api/traces/search')) return Response.json({ traces: [], total: 0 })
      if (path === '/api/service-map') return Response.json({ nodes: [], edges: [edge], span_count: 1 })
      if (path === '/api/service-map/edges/edge-report') return Response.json({ edge, calls: [call], trace_ids: [traceId] })
      if (path === `/api/traces/${traceId}`) return Response.json({ trace_id: traceId, spans: [span] })
      if (path === `/api/traces/${traceId}/service-timing`) return Response.json({ trace_id: traceId, services: [], selected_service: null, requests: [span] })
      if (path.startsWith(`/api/traces/${traceId}/share-report?`)) {
        reportRequests.push(path)
        const hidden = new URL(path, 'http://localhost').searchParams.get('hidden_fields') || ''
        const content = hidden.includes('authorization') ? '认证信息已隐藏' : 'Authorization: Bearer demo-token'
        return new Response(`<html><body><main>${content}</main><p>GET /check · 500</p></body></html>`, { headers: { 'Content-Type': 'text/html' } })
      }
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    const user = userEvent.setup()
    const exportedParts: BlobPart[][] = []
    const NativeBlob = globalThis.Blob
    vi.stubGlobal('Blob', class extends NativeBlob {
      constructor(parts: BlobPart[], options?: BlobPropertyBag) {
        exportedParts.push(parts)
        super(parts, options)
      }
    })
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:trace-report')
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    render(<ServiceMap/>)

    await user.click(await screen.findByRole('button', { name: /gateway 到 checkout/ }))
    await user.click(screen.getByRole('button', { name: '查看实际 spans' }))
    await user.click(screen.getByRole('button', { name: '生成分享报告' }))
    const preview = await screen.findByTitle('HTML 排查报告预览')
    await waitFor(() => expect(preview.getAttribute('srcdoc')).toContain('认证信息已隐藏'))
    expect(preview.getAttribute('srcdoc')).toContain('GET /check · 500')
    expect(reportRequests[0]).toContain('hidden_fields=authorization%2Ccookies%2Cclient_address')

    await user.click(screen.getByLabelText('授权头'))
    await waitFor(() => expect(screen.getByTitle('HTML 排查报告预览').getAttribute('srcdoc')).toContain('Authorization: Bearer demo-token'))
    expect(reportRequests.at(-1)).toContain('hidden_fields=cookies%2Cclient_address')
    const currentPreview = screen.getByTitle('HTML 排查报告预览').getAttribute('srcdoc') || ''
    await user.click(screen.getByRole('button', { name: '导出 HTML' }))
    expect(exportedParts[0]).toEqual([currentPreview])
  }, 20_000)

  it('applies a saved query and opens a matching trace', async () => {
    const traceId = 'b'.repeat(32)
    const saved = { id: 'saved-1', name: 'Billing errors', filters: { search: 'billing', status: 'error', from: '', until: '' }, result_count: 1, updated_at: '2026-01-01T00:00:00Z' }
    const trace = { trace_id: traceId, spans: [] }
    const request = vi.fn(async (path: string) => {
      if (path === '/api/saved-queries') return Response.json([saved])
      if (path.startsWith('/api/traces/search')) return Response.json({ traces: [{ trace_id: traceId, span_count: 2, services: ['billing'], started_at: '2026-01-01T00:00:00Z' }], total: 1 })
      if (path === '/api/service-map') return Response.json({ nodes: [], edges: [], span_count: 0 })
      if (path === `/api/traces/${traceId}`) return Response.json(trace)
      if (path === `/api/traces/${traceId}/service-timing`) return Response.json({ trace_id: traceId, services: [], selected_service: null, requests: [] })
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    const user = userEvent.setup()
    render(<ServiceMap/>)

    await user.click(await screen.findByRole('button', { name: '应用查询 Billing errors' }))
    expect((screen.getByRole('textbox', { name: '搜索服务' }) as HTMLInputElement).value).toBe('billing')
    expect((screen.getByRole('combobox', { name: 'Trace 状态' }) as HTMLSelectElement).value).toBe('error')
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/traces/search?search=billing&status=error', expect.any(Object)))
    expect(await screen.findByText('1 条结果')).toBeTruthy()
    expect(screen.getByRole('link', { name: `将 Trace ${traceId} 设为基线` }).getAttribute('href')).toBe(`/?view=trace_compare&baseline_trace_id=${traceId}`)
    expect(screen.getByRole('link', { name: `将 Trace ${traceId} 设为当前` }).getAttribute('href')).toBe(`/?view=trace_compare&current_trace_id=${traceId}`)
    await user.click(screen.getByRole('button', { name: '打开' }))
    await waitFor(() => expect(request).toHaveBeenCalledWith(`/api/traces/${traceId}`, expect.any(Object)))
    expect(await screen.findByText('链路详情')).toBeTruthy()
    expect(screen.getAllByRole('link', { name: '设为基线' }).at(-1)?.getAttribute('href')).toBe(`/?view=trace_compare&baseline_trace_id=${traceId}`)
    expect(screen.getAllByRole('link', { name: '设为当前' }).at(-1)?.getAttribute('href')).toBe(`/?view=trace_compare&current_trace_id=${traceId}`)
  })

  it('matches exact service filters case-insensitively in the service map', async () => {
    const edge = { id: 'billing-edge', source: 'gateway', target: 'billing', relation: 'observed', calls: 1,
      errors: 0, trace_count: 1, client_duration_ms: { count: 1, min: 3, average: 3, max: 3 } }
    const request = vi.fn(async (path: string) => {
      if (path === '/api/saved-queries') return Response.json([])
      if (path.startsWith('/api/traces/search')) return Response.json({ traces: [], total: 0 })
      if (path === '/api/service-map') return Response.json({
        nodes: [{ id: 'gateway', service: 'gateway', spans: 1 }, { id: 'billing', service: 'billing', spans: 1 }, { id: 'catalog', service: 'catalog', spans: 1 }],
        edges: [edge], span_count: 3,
      })
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    const user = userEvent.setup()
    render(<ServiceMap/>)

    await user.type(screen.getByRole('textbox', { name: '服务（精确匹配）' }), 'BILLING')
    expect(await screen.findByRole('button', { name: /gateway 到 billing/ })).toBeTruthy()
    expect(screen.queryByText('catalog')).toBeNull()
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

  it('clears previous matches after a trace search fails', async () => {
    const traceId = 'd'.repeat(32)
    let failSearch = false
    const request = vi.fn(async (path: string) => {
      if (path === '/api/saved-queries') return Response.json([])
      if (path.startsWith('/api/traces/search')) {
        if (failSearch) return Response.json({ detail: 'trace search unavailable' }, { status: 503 })
        return Response.json({ traces: [{ trace_id: traceId, span_count: 1, services: ['billing'], started_at: '2026-01-01T00:00:00Z' }], total: 1 })
      }
      if (path === '/api/service-map') return Response.json({ nodes: [], edges: [], span_count: 0 })
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    const user = userEvent.setup()
    render(<ServiceMap/>)

    expect(await screen.findByText(traceId)).toBeTruthy()
    failSearch = true
    await user.type(screen.getByRole('textbox', { name: '搜索服务' }), 'missing')

    expect((await screen.findByRole('alert')).textContent).toContain('trace search unavailable')
    expect(screen.queryByText(traceId)).toBeNull()
    expect(screen.getByText('0 条结果')).toBeTruthy()
    expect((screen.getByRole('button', { name: '导出 CSV' }) as HTMLButtonElement).disabled).toBe(true)
    expect((screen.getByRole('button', { name: '导出 JSON' }) as HTMLButtonElement).disabled).toBe(true)
  }, 20_000)

  it('saves and reapplies filters after reload, restores a share link, and exports matching traces', async () => {
    const traceId = 'e'.repeat(32)
    const trace = { trace_id: traceId, span_count: 2, services: ['billing', 'gateway'], started_at: '2026-01-01T00:30:00Z' }
    let saved: Array<Record<string, any>> = []
    const request = vi.fn(async (path: string, init: RequestInit = {}) => {
      if (path === '/api/saved-queries' && (!init.method || init.method === 'GET')) return Response.json(saved)
      if (path === '/api/saved-queries' && init.method === 'POST') {
        const body = JSON.parse(String(init.body))
        saved = [{ id: 'saved-1', ...body, result_count: 1, updated_at: '2026-01-01T00:00:00Z' }]
        return Response.json(saved[0], { status: 201 })
      }
      if (path.startsWith('/api/traces/search')) return Response.json({ traces: [trace], total: 1 })
      if (path.startsWith('/api/service-map')) return Response.json({ nodes: [], edges: [], span_count: 0 })
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    const user = userEvent.setup()
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    const createObjectURL = vi.fn(() => 'blob:trace-export')
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: createObjectURL })
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() })
    const exportedParts: BlobPart[][] = []
    const NativeBlob = globalThis.Blob
    vi.stubGlobal('Blob', class extends NativeBlob {
      constructor(parts: BlobPart[], options?: BlobPropertyBag) {
        exportedParts.push(parts)
        super(parts, options)
      }
    })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    const firstView = render(<ServiceMap/>)
    await user.type(screen.getByRole('textbox', { name: '服务（精确匹配）' }), 'billing')
    await user.type(screen.getByRole('textbox', { name: '搜索服务' }), 'charge')
    await user.selectOptions(screen.getByRole('combobox', { name: 'Trace 状态' }), 'error')
    fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: '2026-01-01T00:00' } })
    fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-01-01T01:00' } })
    await waitFor(() => expect(request).toHaveBeenCalledWith(expect.stringMatching(/^\/api\/traces\/search\?service=billing&search=charge&after=\d+&before=\d+&status=error$/), expect.any(Object)))
    await user.click(screen.getByRole('button', { name: '保存当前查询' }))
    await user.type(screen.getByRole('textbox', { name: '查询名称' }), 'Billing charge errors')
    await user.click(screen.getByRole('button', { name: '保存' }))
    expect(await screen.findByText('Billing charge errors')).toBeTruthy()
    expect(saved[0].filters).toMatchObject({ service: 'billing', search: 'charge', status: 'error' })
    expect(saved[0].filters.from).toBeTruthy()
    expect(saved[0].filters.until).toBeTruthy()

    firstView.unmount()
    const secondView = render(<ServiceMap/>)
    const savedButton = await screen.findByRole('button', { name: /^Billing charge errors/ })
    expect((screen.getByRole('textbox', { name: '服务（精确匹配）' }) as HTMLInputElement).value).toBe('')
    await user.click(savedButton)
    expect((screen.getByRole('textbox', { name: '服务（精确匹配）' }) as HTMLInputElement).value).toBe('billing')
    expect((screen.getByRole('textbox', { name: '搜索服务' }) as HTMLInputElement).value).toBe('charge')
    expect((screen.getByRole('combobox', { name: 'Trace 状态' }) as HTMLSelectElement).value).toBe('error')
    await waitFor(() => expect(request).toHaveBeenCalledWith(expect.stringMatching(/^\/api\/traces\/search\?service=billing&search=charge&after=\d+&before=\d+&status=error$/), expect.any(Object)))
    expect(await screen.findByText('1 条结果')).toBeTruthy()

    await user.click(screen.getByRole('button', { name: '复制分享链接' }))
    await waitFor(() => expect(writeText).toHaveBeenCalled())
    const sharedUrl = new URL(writeText.mock.calls[0][0])
    expect(sharedUrl.searchParams.get('view')).toBe('service_map')
    expect(sharedUrl.searchParams.get('service')).toBe('billing')
    expect(sharedUrl.searchParams.get('search')).toBe('charge')
    expect(sharedUrl.searchParams.get('status')).toBe('error')
    expect(sharedUrl.searchParams.get('after')).toBe(String(Math.floor(Date.parse('2026-01-01T00:00') / 1000)))
    expect(sharedUrl.searchParams.get('before')).toBe(String(Math.floor(Date.parse('2026-01-01T01:00') / 1000)))

    await user.click(screen.getByRole('button', { name: '导出 CSV' }))
    expect(String(exportedParts.at(-1)?.[0])).toContain('"trace_id","span_count","services","started_at"')
    expect(String(exportedParts.at(-1)?.[0])).toContain(`"${traceId}","2","billing|gateway","${trace.started_at}"`)
    await user.click(screen.getByRole('button', { name: '导出 JSON' }))
    const exportedJson = JSON.parse(String(exportedParts.at(-1)?.[0]))
    expect(exportedJson.filters).toMatchObject({ service: 'billing', search: 'charge', status: 'error' })
    expect(exportedJson.total).toBe(1)
    expect(exportedJson.traces).toEqual([trace])
    expect(click).toHaveBeenCalledTimes(2)

    secondView.unmount()
    window.history.replaceState({}, '', `${sharedUrl.pathname}${sharedUrl.search}`)
    render(<ServiceMap/>)
    expect((screen.getByRole('textbox', { name: '服务（精确匹配）' }) as HTMLInputElement).value).toBe('billing')
    expect((screen.getByRole('textbox', { name: '搜索服务' }) as HTMLInputElement).value).toBe('charge')
    expect((screen.getByRole('combobox', { name: 'Trace 状态' }) as HTMLSelectElement).value).toBe('error')
    await waitFor(() => expect(request).toHaveBeenCalledWith(expect.stringMatching(/^\/api\/traces\/search\?service=billing&search=charge&after=\d+&before=\d+&status=error$/), expect.any(Object)))
  }, 20_000)
})
