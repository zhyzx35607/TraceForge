// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it } from 'vitest'
import App from './App'

const apiBase = import.meta.env.VITE_TRACE_COMPARE_API_BASE
const baselineId = 'a'.repeat(32)
const currentId = 'b'.repeat(32)
const originalFetch = globalThis.fetch

afterEach(() => {
  cleanup()
  Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView')
  window.history.replaceState({}, '', '/')
  globalThis.fetch = originalFetch
})

describe('真实 API 链路比较冒烟', () => {
  it.skipIf(!apiBase)('从应用导航选择并比较两条 Trace，筛选差异并跳转到目标时间线', async () => {
    if (!apiBase) throw new Error('此冒烟用例需由 scripts/smoke_trace_compare.py 提供真实 API')

    const backendFetch = globalThis.fetch.bind(globalThis)
    globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
      const target = new URL(String(input), `${apiBase}/`)
      // Keep Node fetch's AbortSignal realm consistent with Vitest's jsdom window.
      const { signal: _signal, ...requestInit } = init || {}
      return backendFetch(target, requestInit)
    }) as typeof fetch

    const scrollIntoView = () => undefined
    Object.assign(HTMLElement.prototype, { scrollIntoView })
    window.history.replaceState({}, '', '/')
    const user = userEvent.setup()
    render(<App />)

    await user.click(await screen.findByRole('button', { name: '链路对比' }))
    const search = screen.getByRole('textbox', { name: '搜索链路' })
    await user.type(search, 'payments')
    const baseline = screen.getByRole('combobox', { name: '基线链路' })
    const current = screen.getByRole('combobox', { name: '当前链路' })
    await within(baseline).findByRole('option', { name: new RegExp(baselineId) })
    await user.selectOptions(baseline, baselineId)
    await user.selectOptions(current, currentId)
    await user.click(screen.getByRole('button', { name: '开始比较' }))

    expect(await screen.findByRole('heading', { name: '链路耗时与属性差异' })).toBeTruthy()
    expect(screen.getAllByText('120.00 ms').length).toBeGreaterThan(0)
    expect(screen.getAllByText('100.00 ms').length).toBeGreaterThan(0)
    expect(screen.getByText('payments · authorize-payment')).toBeTruthy()
    expect(screen.getByText('payments · retry-payment-authorization')).toBeTruthy()
    expect(screen.getAllByText('payments · POST /checkout').length).toBeGreaterThan(0)
    const serviceRow = screen.getByRole('row', { name: /payments/ })
    expect(within(serviceRow).getByText('200.00 ms')).toBeTruthy()
    expect(within(serviceRow).getByText('100.00 ms')).toBeTruthy()
    expect(screen.getByText('http.response.status_code')).toBeTruthy()
    expect(screen.getByText('200')).toBeTruthy()
    expect(screen.getByText('504')).toBeTruthy()

    await user.selectOptions(screen.getByRole('combobox', { name: '按服务筛选' }), 'payments')
    await user.clear(screen.getByRole('spinbutton', { name: '最小耗时变化（毫秒）' }))
    await user.type(screen.getByRole('spinbutton', { name: '最小耗时变化（毫秒）' }), '20')
    await user.selectOptions(screen.getByRole('combobox', { name: '耗时变化方向' }), 'faster')
    await user.selectOptions(screen.getByRole('combobox', { name: '按错误状态筛选' }), 'changed')
    const checkout = screen.getByRole('heading', { name: 'POST /checkout' })
    expect(checkout).toBeTruthy()
    expect(screen.getByText('-20.00 ms')).toBeTruthy()
    expect(screen.getByText('1 / 3 条')).toBeTruthy()

    const navigateToTimeline = (event: MouseEvent) => {
      const anchor = (event.target as Element | null)?.closest<HTMLAnchorElement>('a[href*="view=live_tail"]')
      if (!anchor) return
      event.preventDefault()
      window.history.pushState({}, '', anchor.href)
      window.dispatchEvent(new PopStateEvent('popstate'))
    }
    document.addEventListener('click', navigateToTimeline, true)
    try {
      await user.click(screen.getByRole('link', { name: '查看当前时间线' }))
      expect(await screen.findByRole('heading', { name: '实时 Trace.' })).toBeTruthy()
      expect((await screen.findAllByText('payments · POST /checkout')).length).toBeGreaterThan(0)
      await waitFor(() => expect(screen.getByText('目标 span')).toBeTruthy())
      expect(window.location.search).toContain(`trace_id=${currentId}`)
      const currentSpanId = new URLSearchParams(window.location.search).get('span_id')
      expect(currentSpanId).toBe('0000000000000001')
      expect(window.location.hash).toBe('#live-tail-span-0000000000000001')

      await user.click(screen.getByRole('button', { name: '链路对比' }))
      await user.type(screen.getByRole('textbox', { name: '搜索链路' }), 'payments')
      const baselineAgain = screen.getByRole('combobox', { name: '基线链路' })
      const currentAgain = screen.getByRole('combobox', { name: '当前链路' })
      await within(baselineAgain).findByRole('option', { name: new RegExp(baselineId) })
      await user.selectOptions(baselineAgain, baselineId)
      await user.selectOptions(currentAgain, currentId)
      await user.click(screen.getByRole('button', { name: '开始比较' }))
      await screen.findByRole('heading', { name: '链路耗时与属性差异' })

      const checkoutDifference = screen.getByRole('heading', { name: 'POST /checkout' }).closest('article')
      expect(checkoutDifference).toBeTruthy()
      await user.click(within(checkoutDifference as HTMLElement).getByRole('link', { name: '查看基线时间线' }))
      expect(await screen.findByRole('heading', { name: '实时 Trace.' })).toBeTruthy()
      expect((await screen.findAllByText('payments · POST /checkout')).length).toBeGreaterThan(0)
      await waitFor(() => expect(screen.getByText('目标 span')).toBeTruthy())
      expect(window.location.search).toContain(`trace_id=${baselineId}`)
      const baselineSpanId = new URLSearchParams(window.location.search).get('span_id')
      expect(baselineSpanId).toBe('0000000000000001')
      expect(baselineSpanId).toBe(currentSpanId)
      expect(window.location.hash).toBe('#live-tail-span-0000000000000001')
    } finally {
      document.removeEventListener('click', navigateToTimeline, true)
    }
  }, 30_000)
})
