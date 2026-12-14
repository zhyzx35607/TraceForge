// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import TraceComparison from './TraceComparison'

let restoreClipboard: (() => void) | undefined
let restoreURL: (() => void) | undefined

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  restoreClipboard?.()
  restoreURL?.()
  restoreClipboard = undefined
  restoreURL = undefined
  window.history.replaceState({}, '', '/')
})

describe('链路并排比较', () => {
  it('无效分享链接只尝试一次，之后手动选择不会触发意外比较', async () => {
    const missingBaseline = 'a'.repeat(32)
    const missingCurrent = 'b'.repeat(32)
    const baselineId = 'c'.repeat(32)
    const currentId = 'd'.repeat(32)
    const traces = [
      { trace_id: baselineId, span_count: 1, services: ['checkout'], started_at: '2026-01-01T00:00:00Z' },
      { trace_id: currentId, span_count: 1, services: ['checkout'], started_at: '2026-01-02T00:00:00Z' },
    ]
    const request = vi.fn(async (input: RequestInfo | URL) => {
      const path = new URL(String(input), window.location.origin).pathname
      if (path === '/api/traces/search') return Response.json({ traces, total: traces.length })
      throw new Error(`Unexpected API path ${path}`)
    })
    vi.stubGlobal('fetch', request)
    window.history.replaceState({}, '', `/?view=trace_compare&baseline_trace_id=${missingBaseline}&current_trace_id=${missingCurrent}`)
    const user = userEvent.setup()
    render(<TraceComparison/>)

    expect((await screen.findByRole('alert')).textContent).toContain('分享链接中的链路不存在')
    await user.selectOptions(screen.getByRole('combobox', { name: '基线链路' }), baselineId)
    await user.selectOptions(screen.getByRole('combobox', { name: '当前链路' }), currentId)
    expect(screen.queryByRole('alert')).toBeNull()
    expect(request).toHaveBeenCalledTimes(1)
  })

  it('打开分享链接后自动比较，并可下载 HTML 报告和复制新的分享链接', async () => {
    const baselineId = 'e'.repeat(32)
    const currentId = 'f'.repeat(32)
    const traces = [
      { trace_id: baselineId, span_count: 1, services: ['checkout'], started_at: '2026-01-01T00:00:00Z' },
      { trace_id: currentId, span_count: 1, services: ['checkout'], started_at: '2026-01-02T00:00:00Z' },
    ]
    const comparison = {
      baseline: { trace_id: baselineId, duration_ms: 100, critical_path_ms: 90, critical_path: [], services: [] },
      current: { trace_id: currentId, duration_ms: 125, critical_path_ms: 110, critical_path: [], services: [] },
      service_deltas: [], span_deltas: [],
    }
    const request = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), window.location.origin)
      if (url.pathname === '/api/traces/search') return Response.json({ traces, total: traces.length })
      if (url.pathname === '/api/traces/compare') return Response.json(comparison)
      if (url.pathname === '/api/traces/compare/report') return new Response('<html>trace comparison</html>', { headers: { 'Content-Type': 'text/html; charset=utf-8' } })
      throw new Error(`Unexpected API path ${url.pathname} ${init?.method || ''}`)
    })
    vi.stubGlobal('fetch', request)
    window.history.replaceState({}, '', `/?view=trace_compare&baseline_trace_id=${baselineId}&current_trace_id=${currentId}`)

    const user = userEvent.setup({ writeToClipboard: false })
    const writeText = vi.fn(async (_text: string) => {})
    const clipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    restoreClipboard = () => clipboardDescriptor
      ? Object.defineProperty(navigator, 'clipboard', clipboardDescriptor)
      : Reflect.deleteProperty(navigator, 'clipboard')
    const createObjectURL = vi.fn(() => 'blob:comparison-report')
    const urlDescriptor = Object.getOwnPropertyDescriptor(URL, 'createObjectURL')
    Object.defineProperties(URL, {
      createObjectURL: { configurable: true, value: createObjectURL },
      revokeObjectURL: { configurable: true, value: vi.fn() },
    })
    restoreURL = () => {
      if (urlDescriptor) Object.defineProperty(URL, 'createObjectURL', urlDescriptor)
      else Reflect.deleteProperty(URL, 'createObjectURL')
      Reflect.deleteProperty(URL, 'revokeObjectURL')
    }
    const downloads: { href: string; filename: string }[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      downloads.push({ href: this.href, filename: this.download })
    })

    render(<TraceComparison/>)

    expect(await screen.findByRole('heading', { name: '链路耗时与属性差异' })).toBeTruthy()
    expect(screen.getByText('+25.00 ms')).toBeTruthy()
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/traces/compare', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ baseline_trace_id: baselineId, current_trace_id: currentId }),
    })))

    await user.click(screen.getByRole('button', { name: '下载对比报告' }))
    await waitFor(() => expect(request).toHaveBeenCalledWith(
      `/api/traces/compare/report?baseline_trace_id=${baselineId}&current_trace_id=${currentId}`,
      expect.objectContaining({ cache: 'no-store' }),
    ))
    expect(downloads).toEqual([{
      href: 'blob:comparison-report',
      filename: `traceforge-comparison-${baselineId.slice(0, 8)}-${currentId.slice(0, 8)}.html`,
    }])
    expect((await screen.findByRole('status')).textContent).toContain('对比报告已下载。')

    await user.click(screen.getByRole('button', { name: '复制分享链接' }))
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1))
    const shared = new URL(writeText.mock.calls[0][0])
    expect(shared.searchParams.get('view')).toBe('trace_compare')
    expect(shared.searchParams.get('baseline_trace_id')).toBe(baselineId)
    expect(shared.searchParams.get('current_trace_id')).toBe(currentId)
    expect((await screen.findByRole('status')).textContent).toContain('比较分享链接已复制。')
  })

  it('选择两条 Trace 后按服务、耗时和错误筛选，并生成对应时间线链接', async () => {
    const baselineId = 'a'.repeat(32)
    const currentId = 'b'.repeat(32)
    const baselineSpanId = 'baseline-checkout'
    const currentSpanId = 'current-checkout'
    const traces = [
      { trace_id: baselineId, span_count: 3, services: ['payments', 'shipping'], started_at: '2026-01-01T00:00:00Z' },
      { trace_id: currentId, span_count: 3, services: ['payments', 'shipping'], started_at: '2026-01-02T00:00:00Z' },
    ]
    const spans = [
      {
        match_key: 'checkout', name: 'POST /checkout', service: 'payments', delta_ms: 20, delta_pct: 20,
        error_changed: true, regressed: true, on_critical_path: true,
        baseline: {
          trace_id: baselineId, span_id: baselineSpanId, name: 'POST /checkout', service: 'payments',
          start_time_unix_nano: 1_000_000_000, end_time_unix_nano: 1_100_000_000, duration_ms: 100,
          parent_span_id: null, attributes: { 'http.response.status_code': 200 }, status_code: 1, error: false,
        },
        current: {
          trace_id: currentId, span_id: currentSpanId, name: 'POST /checkout', service: 'payments',
          start_time_unix_nano: 2_000_000_000, end_time_unix_nano: 2_120_000_000, duration_ms: 120,
          parent_span_id: null, attributes: { 'http.response.status_code': 504 }, status_code: 2, error: true,
        },
        baseline_attributes: { 'http.response.status_code': 200 }, current_attributes: { 'http.response.status_code': 504 },
        attribute_deltas: [
          { key: 'http.response.status_code', baseline: 200, current: 504 },
          { key: 'service.version', baseline: '1.4', current: '1.5', baseline_present: true, current_present: true, scope: 'resource' },
          { key: 'deployment.note', baseline: null, current: undefined, baseline_present: true, current_present: false },
        ],
      },
      {
        match_key: 'quote', name: 'GET /quote', service: 'shipping', delta_ms: -10, delta_pct: -25,
        error_changed: false, regressed: false, on_critical_path: false,
        baseline: {
          trace_id: baselineId, span_id: 'baseline-quote', name: 'GET /quote', service: 'shipping',
          start_time_unix_nano: 1_010_000_000, end_time_unix_nano: 1_050_000_000, duration_ms: 40,
          parent_span_id: null, attributes: {}, status_code: 1, error: false,
        },
        current: {
          trace_id: currentId, span_id: 'current-quote', name: 'GET /quote', service: 'shipping',
          start_time_unix_nano: 2_010_000_000, end_time_unix_nano: 2_040_000_000, duration_ms: 30,
          parent_span_id: null, attributes: {}, status_code: 1, error: false,
        },
        baseline_attributes: {}, current_attributes: {}, attribute_deltas: [],
      },
      {
        match_key: 'authorize', name: 'authorize-payment', service: 'payments', delta_ms: 2, delta_pct: 10,
        error_changed: false, regressed: false, on_critical_path: false,
        baseline: {
          trace_id: baselineId, span_id: 'baseline-authorize', name: 'authorize-payment', service: 'payments',
          start_time_unix_nano: 1_020_000_000, end_time_unix_nano: 1_040_000_000, duration_ms: 20,
          parent_span_id: null, attributes: {}, status_code: 1, error: false,
        },
        current: {
          trace_id: currentId, span_id: 'current-authorize', name: 'authorize-payment', service: 'payments',
          start_time_unix_nano: 2_020_000_000, end_time_unix_nano: 2_042_000_000, duration_ms: 22,
          parent_span_id: null, attributes: {}, status_code: 1, error: false,
        },
        baseline_attributes: {}, current_attributes: {}, attribute_deltas: [],
      },
    ]
    const comparison = {
      baseline: { trace_id: baselineId, duration_ms: 100, critical_path_ms: 100, critical_path: [], services: [{ service: 'payments', duration_ms: 120, span_count: 2, error_count: 0 }, { service: 'shipping', duration_ms: 40, span_count: 1, error_count: 0 }] },
      current: { trace_id: currentId, duration_ms: 120, critical_path_ms: 120, critical_path: [], services: [{ service: 'payments', duration_ms: 142, span_count: 2, error_count: 1 }, { service: 'shipping', duration_ms: 30, span_count: 1, error_count: 0 }] },
      service_deltas: [
        { service: 'payments', baseline_ms: 120, current_ms: 142, delta_ms: 22, delta_pct: 18.3, baseline_calls: 2, current_calls: 2, baseline_errors: 0, current_errors: 1 },
        { service: 'shipping', baseline_ms: 40, current_ms: 30, delta_ms: -10, delta_pct: -25, baseline_calls: 1, current_calls: 1, baseline_errors: 0, current_errors: 0 },
      ],
      span_deltas: spans,
    }
    const request = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), window.location.origin).pathname
      if (path === '/api/traces/search') return Response.json({ traces, total: traces.length })
      if (path === '/api/traces/compare') return Response.json(comparison)
      throw new Error(`Unexpected API path ${path} ${init?.method || ''}`)
    })
    vi.stubGlobal('fetch', request)
    window.history.replaceState({}, '', `/?baseline_trace_id=${baselineId}`)
    const user = userEvent.setup()
    render(<TraceComparison/>)

    const baselineSelect = await screen.findByRole('combobox', { name: '基线链路' })
    const currentSelect = screen.getByRole('combobox', { name: '当前链路' })
    await waitFor(() => expect(baselineSelect).toHaveProperty('value', baselineId))
    await user.selectOptions(currentSelect, currentId)
    await user.type(screen.getByRole('textbox', { name: '搜索链路' }), '不存在的搜索词')
    expect(within(baselineSelect).getByRole('option', { name: new RegExp(baselineId) })).toBeTruthy()
    expect(within(currentSelect).getByRole('option', { name: new RegExp(currentId) })).toBeTruthy()
    await user.clear(screen.getByRole('textbox', { name: '搜索链路' }))
    await user.click(screen.getByRole('button', { name: '开始比较' }))

    expect(await screen.findByRole('heading', { name: '跨度配对与属性差异' })).toBeTruthy()
    expect(within(screen.getByRole('row', { name: /payments/ })).getByText('2 → 2')).toBeTruthy()
    expect(screen.getByText('http.response.status_code')).toBeTruthy()
    expect(screen.getByText('200')).toBeTruthy()
    expect(screen.getByText('504')).toBeTruthy()
    expect(screen.getByText('资源 · service.version')).toBeTruthy()
    expect(screen.getByText('null')).toBeTruthy()
    expect(screen.getByText('（不存在）')).toBeTruthy()
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/traces/compare', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ baseline_trace_id: baselineId, current_trace_id: currentId }),
    })))

    await user.selectOptions(screen.getByRole('combobox', { name: '按服务筛选' }), 'payments')
    expect(screen.getByRole('heading', { name: 'POST /checkout' })).toBeTruthy()
    expect(screen.queryByRole('heading', { name: 'GET /quote' })).toBeNull()
    expect(screen.getByRole('heading', { name: 'authorize-payment' })).toBeTruthy()

    fireEvent.change(screen.getByRole('spinbutton', { name: '最小耗时变化（毫秒）' }), { target: { value: '15' } })
    expect(screen.getByRole('heading', { name: 'POST /checkout' })).toBeTruthy()
    expect(screen.queryByRole('heading', { name: 'authorize-payment' })).toBeNull()
    fireEvent.change(screen.getByRole('spinbutton', { name: '最小耗时变化（毫秒）' }), { target: { value: '' } })
    await user.selectOptions(screen.getByRole('combobox', { name: '按服务筛选' }), '')

    await user.selectOptions(screen.getByRole('combobox', { name: '耗时变化方向' }), 'faster')
    expect(screen.getByRole('heading', { name: 'GET /quote' })).toBeTruthy()
    expect(screen.queryByRole('heading', { name: 'POST /checkout' })).toBeNull()
    await user.selectOptions(screen.getByRole('combobox', { name: '耗时变化方向' }), 'all')
    await user.selectOptions(screen.getByRole('combobox', { name: '按错误状态筛选' }), 'has_error')
    expect(screen.getByRole('heading', { name: 'POST /checkout' })).toBeTruthy()
    expect(screen.queryByRole('heading', { name: 'GET /quote' })).toBeNull()
    await user.selectOptions(screen.getByRole('combobox', { name: '按错误状态筛选' }), 'changed')
    expect(screen.getByRole('heading', { name: 'POST /checkout' })).toBeTruthy()
    expect(screen.queryByRole('heading', { name: 'authorize-payment' })).toBeNull()

    await user.selectOptions(screen.getByRole('combobox', { name: '按错误状态筛选' }), 'all')
    await user.selectOptions(screen.getByRole('combobox', { name: '按服务筛选' }), '')
    expect(screen.getAllByRole('link', { name: '查看基线时间线' }).map(link => link.getAttribute('href')))
      .toContain(`/?view=live_tail&trace_id=${baselineId}&span_id=${baselineSpanId}#live-tail-span-${baselineSpanId}`)
    expect(screen.getAllByRole('link', { name: '查看当前时间线' }).map(link => link.getAttribute('href')))
      .toContain(`/?view=live_tail&trace_id=${currentId}&span_id=${currentSpanId}#live-tail-span-${currentSpanId}`)
  }, 20_000)

  it('明确标识近似配对、新增调用和缺失调用', async () => {
    const baselineId = 'c'.repeat(32)
    const currentId = 'd'.repeat(32)
    const makeSpan = (trace_id: string, span_id: string, duration_ms: number) => ({
      trace_id, span_id, name: 'SELECT orders', service: 'database',
      start_time_unix_nano: 1_000_000_000,
      end_time_unix_nano: 1_000_000_000 + duration_ms * 1_000_000,
      duration_ms, parent_span_id: null, attributes: {}, status_code: 1, error: false,
    })
    const makeDelta = (
      match_key: string,
      match_kind: 'approximate' | 'added' | 'missing',
      baseline: ReturnType<typeof makeSpan> | null,
      current: ReturnType<typeof makeSpan> | null,
      delta_ms: number | null,
    ) => ({
      match_key, match_kind, name: 'SELECT orders', service: 'database', baseline, current,
      baseline_attributes: {}, current_attributes: {}, attribute_deltas: [], delta_ms,
      delta_pct: delta_ms === null ? null : 40, error_changed: false, regressed: false, on_critical_path: false,
    })
    const traces = [
      { trace_id: baselineId, span_count: 2, services: ['database'], started_at: '2026-01-01T00:00:00Z' },
      { trace_id: currentId, span_count: 2, services: ['database'], started_at: '2026-01-02T00:00:00Z' },
    ]
    const comparison = {
      baseline: { trace_id: baselineId, duration_ms: 30, critical_path_ms: 30, critical_path: [], services: [] },
      current: { trace_id: currentId, duration_ms: 50, critical_path_ms: 50, critical_path: [], services: [] },
      service_deltas: [],
      span_deltas: [
        makeDelta('similar-query', 'approximate', makeSpan(baselineId, 'base-similar', 20), makeSpan(currentId, 'current-similar', 28), 8),
        makeDelta('extra-query', 'added', null, makeSpan(currentId, 'current-extra', 5), null),
        makeDelta('removed-query', 'missing', makeSpan(baselineId, 'base-removed', 7), null, null),
      ],
    }
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const path = new URL(String(input), window.location.origin).pathname
      if (path === '/api/traces/search') return Response.json({ traces, total: traces.length })
      if (path === '/api/traces/compare') return Response.json(comparison)
      throw new Error(`Unexpected API path ${path}`)
    }))
    window.history.replaceState({}, '', `/?baseline_trace_id=${baselineId}`)
    const user = userEvent.setup()
    render(<TraceComparison/>)

    await screen.findByRole('combobox', { name: '基线链路' })
    await user.selectOptions(screen.getByRole('combobox', { name: '当前链路' }), currentId)
    await user.click(screen.getByRole('button', { name: '开始比较' }))

    expect(await screen.findByText('近似对应')).toBeTruthy()
    expect(screen.getByText('新增调用')).toBeTruthy()
    expect(screen.getByText('缺失调用')).toBeTruthy()
    expect(screen.getAllByRole('link', { name: '查看当前时间线' }).map(link => link.getAttribute('href')))
      .toContain(`/?view=live_tail&trace_id=${currentId}&span_id=current-similar#live-tail-span-current-similar`)
  })
})
