import { chromium } from 'playwright'
import { writeFile } from 'node:fs/promises'

const traceId = '37c57de9eccb4c1f979bdbd40e985e5c'
const outputPath = 'docs/evidence/service-timing-live-ui.json'
const pageErrors = []
const consoleErrors = []
const timingResponses = new Map()
const browser = await chromium.launch({ headless: true })
try {
  const page = await browser.newPage()
  page.on('pageerror', error => pageErrors.push(error.message))
  page.on('console', message => {
    if (message.type() === 'error') consoleErrors.push(message.text())
  })
  page.on('response', async response => {
    const match = response.url().match(/\/api\/traces\/([^/]+)\/service-timing(?:\?service=([^&]+))?$/)
    if (!match) return
    try {
      timingResponses.set(match[2] ? decodeURIComponent(match[2]) : 'all', await response.json())
    } catch {}
  })
  await page.addInitScript(() => {
    window.__serviceTimingScrollTargets = []
    const original = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = function (...args) {
      if (this.id) window.__serviceTimingScrollTargets.push(this.id)
      return original?.apply(this, args)
    }
  })
  await page.goto(`http://127.0.0.1:8710/?view=service_map&trace_id=${traceId}`, { waitUntil: 'domcontentloaded' })
  const summary = page.getByRole('region', { name: '服务耗时汇总' })
  await summary.waitFor({ state: 'visible', timeout: 15000 })
  await page.getByRole('region', { name: '请求详情' }).locator('article').first().waitFor({ state: 'visible', timeout: 15000 })

  const initial = timingResponses.get('all')
  if (!initial || initial.trace_id !== traceId || initial.services.length < 2) throw new Error('真实服务耗时汇总未载入')
  const serviceButtons = summary.getByRole('button', { name: /^筛选 .* 请求$/ })
  const buttonCount = await serviceButtons.count()
  const visibleServices = []
  for (let index = 0; index < buttonCount; index += 1) {
    const button = serviceButtons.nth(index)
    visibleServices.push({
      label: await button.getAttribute('aria-label'),
      text: (await button.innerText()).replace(/\s+/g, ' ').trim(),
    })
  }
  const expectedOrder = [...initial.services].sort((left, right) => right.total_duration_ns - left.total_duration_ns || left.service.localeCompare(right.service)).map(item => item.service)
  const renderedOrder = visibleServices.map(item => item.label.replace(/^筛选 | 请求$/g, ''))
  if (JSON.stringify(renderedOrder) !== JSON.stringify(expectedOrder)) throw new Error(`服务排序不一致: ${JSON.stringify(renderedOrder)} != ${JSON.stringify(expectedOrder)}`)
  for (const rendered of visibleServices) {
    const service = initial.services.find(item => rendered.label === `筛选 ${item.service} 请求`)
    const expectedText = `${service.service} 调用 ${service.calls} 次 · 累计 ${(service.total_duration_ns / 1e6).toFixed(2)} ms · 平均 ${(service.average_duration_ns / 1e6).toFixed(2)} ms`
    if (rendered.text !== expectedText) throw new Error(`服务耗时文案与 API 不一致: ${rendered.text} != ${expectedText}`)
  }

  const selectedService = expectedOrder[0]
  await summary.getByRole('button', { name: `筛选 ${selectedService} 请求` }).click()
  await page.waitForFunction(service => window.__serviceTimingScrollTargets.some(id => id.startsWith('trace-span-')), selectedService, { timeout: 10000 })
  await page.waitForFunction(service => document.querySelector('.service-timing-item[aria-pressed="true"]')?.getAttribute('aria-label') === `筛选 ${service} 请求`, selectedService, { timeout: 10000 })
  const filtered = timingResponses.get(selectedService)
  if (!filtered || filtered.selected_service !== selectedService) throw new Error('服务筛选请求未返回')

  const detailRegion = page.getByRole('region', { name: '请求详情' })
  await page.waitForFunction(expected => document.querySelectorAll('[aria-label="请求详情"] article').length === expected, filtered.requests.length, { timeout: 10000 })
  const displayedRequests = await detailRegion.locator('article').evaluateAll(articles => articles.map(article => ({
    span_id: article.id.replace(/^trace-span-/, ''),
    service: article.querySelector('.service-map-span-heading strong')?.textContent?.trim() || '',
    name: article.querySelector(':scope > span')?.textContent?.split(' · ').slice(1).join(' · ') || '',
    text: article.innerText.replace(/\s+/g, ' ').trim(),
  })))
  const expectedSpanIds = filtered.requests.map(request => request.span_id).sort()
  const actualSpanIds = displayedRequests.map(request => request.span_id).sort()
  if (JSON.stringify(actualSpanIds) !== JSON.stringify(expectedSpanIds)) throw new Error(`请求详情与筛选结果不一致: ${JSON.stringify(actualSpanIds)} != ${JSON.stringify(expectedSpanIds)}`)
  const expectedRequests = new Map(filtered.requests.map(request => [request.span_id, request]))
  for (const displayed of displayedRequests) {
    const expected = expectedRequests.get(displayed.span_id)
    if (displayed.service !== expected.service || displayed.name !== expected.name) {
      throw new Error(`请求详情与筛选结果不一致: ${JSON.stringify(displayed)} != ${JSON.stringify(expected)}`)
    }
  }
  const scrollTargets = await page.evaluate(() => window.__serviceTimingScrollTargets)
  const firstRequestId = `trace-span-${filtered.requests[0].span_id}`
  if (!scrollTargets.includes(firstRequestId)) throw new Error(`页面未定位到首个匹配请求 ${firstRequestId}`)
  if (pageErrors.length || consoleErrors.length) throw new Error(`浏览器错误: ${JSON.stringify({ pageErrors, consoleErrors })}`)

  const report = {
    status: 'passed',
    verified_at_utc: new Date().toISOString(),
    example: 'examples/service_calls/run.py',
    application: { mode: 'running TraceForge web application', trace_imported_from_example: true },
    trace_id: traceId,
    services: initial.services,
    rendered_services: visibleServices,
    selected_service: selectedService,
    selected_requests: filtered.requests.map(({ span_id, service, name }) => ({ span_id, service, name })),
    displayed_request_details: displayedRequests.map(({ span_id, service, name }) => ({ span_id, service, name })),
    navigation: { service_filter_applied: true, matching_request_details_visible: true, scroll_into_view_called_for_first_matching_request: firstRequestId },
    browser: { page_title: await page.title(), page_errors: pageErrors, console_errors: consoleErrors },
  }
  await writeFile(outputPath, `${JSON.stringify(report, null, 2)}\n`)
  console.log(JSON.stringify(report, null, 2))
} finally {
  await browser.close()
}
