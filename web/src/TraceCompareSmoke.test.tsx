// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it } from 'vitest'
import App from './App'

const apiBase = import.meta.env.VITE_TRACE_COMPARE_API_BASE
const baselineId = 'a'.repeat(32)
const currentId = 'b'.repeat(32)
const baselineDatabaseSpanId = '1212121212121212'
const currentDatabaseSpanId = '2121212121212121'
const originalFetch = globalThis.fetch

afterEach(() => {
  cleanup()
  Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView')
  window.history.replaceState({}, '', '/')
  globalThis.fetch = originalFetch
})

describe('真实 API 链路比较冒烟', () => {
  it.skipIf(!apiBase)('比较导入的快慢链路、识别调用差异并定位两侧原始时间线', async () => {
    if (!apiBase) throw new Error('此冒烟用例需由 scripts/smoke_trace_compare.py 提供真实 API')

    const backendFetch = globalThis.fetch.bind(globalThis)
    globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
      const target = new URL(String(input), `${apiBase}/`)
      // Keep Node fetch's AbortSignal realm consistent with Vitest's jsdom window.
      const { signal: _signal, ...requestInit } = init || {}
      return backendFetch(target, requestInit)
    }) as typeof fetch

    Object.assign(HTMLElement.prototype, { scrollIntoView: () => undefined })
    window.history.replaceState({}, '', '/')
    const user = userEvent.setup()
    render(<App />)

    await user.click(await screen.findByRole('button', { name: '链路对比' }))
    await user.type(screen.getByRole('textbox', { name: '搜索链路' }), 'orders-db')
    const baseline = screen.getByRole('combobox', { name: '基线链路' })
    const current = screen.getByRole('combobox', { name: '当前链路' })
    await within(baseline).findByRole('option', { name: new RegExp(baselineId) })
    await user.selectOptions(baseline, baselineId)
    await user.selectOptions(current, currentId)
    await user.click(screen.getByRole('button', { name: '开始比较' }))

    expect(await screen.findByRole('heading', { name: '链路耗时与属性差异' })).toBeTruthy()
    expect(screen.getAllByText('80.00 ms').length).toBeGreaterThan(0)
    expect(screen.getAllByText('150.00 ms').length).toBeGreaterThan(0)
    const databaseRow = screen.getByRole('row', { name: /orders-db/ })
    expect(within(databaseRow).getByText('10.00 ms')).toBeTruthy()
    expect(within(databaseRow).getByText('70.00 ms')).toBeTruthy()
    expect(within(databaseRow).getByText('60.00 ms')).toBeTruthy()

    const selectOrders = screen.getByRole('heading', { name: 'SELECT orders' }).closest('article')
    expect(selectOrders).toBeTruthy()
    expect(within(selectOrders as HTMLElement).getByText('精确匹配')).toBeTruthy()
    expect(within(selectOrders as HTMLElement).getByText('+60.00 ms')).toBeTruthy()

    const cartCalls = screen.getAllByRole('heading', { name: 'GET cart' })
      .map(heading => heading.closest('article'))
    expect(cartCalls).toHaveLength(2)
    expect(cartCalls.some(call => within(call as HTMLElement).queryByText('精确匹配'))).toBe(true)
    expect(cartCalls.some(call => within(call as HTMLElement).queryByText('新增调用'))).toBe(true)
    const stockCall = screen.getByRole('heading', { name: 'GET /stock' }).closest('article')
    expect(stockCall).toBeTruthy()
    expect(within(stockCall as HTMLElement).getByText('近似对应')).toBeTruthy()

    const navigateToTimeline = (event: MouseEvent) => {
      const anchor = (event.target as Element | null)?.closest<HTMLAnchorElement>('a[href*="view=live_tail"]')
      if (!anchor) return
      event.preventDefault()
      window.history.pushState({}, '', anchor.href)
      window.dispatchEvent(new PopStateEvent('popstate'))
    }
    document.addEventListener('click', navigateToTimeline, true)
    try {
      await user.click(within(selectOrders as HTMLElement).getByRole('link', { name: '查看基线时间线' }))
      expect(await screen.findByRole('heading', { name: '实时 Trace.' })).toBeTruthy()
      expect(await screen.findByText('orders-db · SELECT orders')).toBeTruthy()
      await waitFor(() => expect(screen.getByText('目标 span')).toBeTruthy())
      expect(window.location.search).toContain(`trace_id=${baselineId}`)
      expect(new URLSearchParams(window.location.search).get('span_id')).toBe(baselineDatabaseSpanId)
      expect(window.location.hash).toBe(`#live-tail-span-${baselineDatabaseSpanId}`)

      await user.click(screen.getByRole('button', { name: '链路对比' }))
      await user.type(screen.getByRole('textbox', { name: '搜索链路' }), 'orders-db')
      const baselineAgain = screen.getByRole('combobox', { name: '基线链路' })
      const currentAgain = screen.getByRole('combobox', { name: '当前链路' })
      await within(baselineAgain).findByRole('option', { name: new RegExp(baselineId) })
      await user.selectOptions(baselineAgain, baselineId)
      await user.selectOptions(currentAgain, currentId)
      await user.click(screen.getByRole('button', { name: '开始比较' }))
      await screen.findByRole('heading', { name: '链路耗时与属性差异' })

      const currentSelectOrders = screen.getByRole('heading', { name: 'SELECT orders' }).closest('article')
      expect(currentSelectOrders).toBeTruthy()
      await user.click(within(currentSelectOrders as HTMLElement).getByRole('link', { name: '查看当前时间线' }))
      expect(await screen.findByRole('heading', { name: '实时 Trace.' })).toBeTruthy()
      expect(await screen.findByText('orders-db · SELECT orders')).toBeTruthy()
      await waitFor(() => expect(screen.getByText('目标 span')).toBeTruthy())
      expect(window.location.search).toContain(`trace_id=${currentId}`)
      expect(new URLSearchParams(window.location.search).get('span_id')).toBe(currentDatabaseSpanId)
      expect(window.location.hash).toBe(`#live-tail-span-${currentDatabaseSpanId}`)
    } finally {
      document.removeEventListener('click', navigateToTimeline, true)
    }
  }, 30_000)
})
