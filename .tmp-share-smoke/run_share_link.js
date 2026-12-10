const { chromium } = require('./node_modules/playwright')

async function main() {
  const traceId = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
  const spanId = '2222222222222222'
  const browser = await chromium.launch({
    headless: true,
    executablePath: '/root/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome',
    args: ['--no-sandbox'],
  })
  const context = await browser.newContext()
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: 'http://127.0.0.1:5173' })

  try {
    const source = await context.newPage()
    await source.goto('http://127.0.0.1:5173/?view=live_tail', { waitUntil: 'domcontentloaded' })
    const targetTrace = source.locator('.live-tail-item-main').filter({ hasText: traceId })
    await targetTrace.waitFor({ state: 'visible' })
    await targetTrace.click()
    const traceShare = source.getByRole('button', { name: '复制链路链接' })
    await traceShare.waitFor({ state: 'visible' })
    await traceShare.click()
    await source.getByRole('button', { name: '已复制' }).waitFor({ state: 'visible' })
    const traceUrl = await source.evaluate(() => navigator.clipboard.readText())
    if (!traceUrl.includes(`trace_id=${traceId}`) || traceUrl.includes('span_id=')) {
      throw new Error(`链路复制结果不正确：${traceUrl}`)
    }

    const tracePage = await context.newPage()
    await tracePage.goto(traceUrl, { waitUntil: 'domcontentloaded' })
    await tracePage.locator('#trace-detail').waitFor({ state: 'visible' })
    await tracePage.getByRole('heading', { name: traceId }).waitFor({ state: 'visible' })

    const spanShare = source.getByRole('button', { name: `复制调用 ${spanId} 的分享链接` })
    await spanShare.waitFor({ state: 'visible' })
    await spanShare.click()
    await source.getByRole('button', { name: '已复制' }).waitFor({ state: 'visible' })
    const spanUrl = await source.evaluate(() => navigator.clipboard.readText())
    if (!spanUrl.includes(`trace_id=${traceId}`) || !spanUrl.includes(`span_id=${spanId}`)) {
      throw new Error(`调用复制结果不正确：${spanUrl}`)
    }

    const spanPage = await context.newPage()
    await spanPage.goto(spanUrl, { waitUntil: 'domcontentloaded' })
    const targetSpan = spanPage.locator(`#trace-span-${spanId}`)
    await targetSpan.waitFor({ state: 'visible' })
    const targetText = await targetSpan.innerText()
    if (!targetText.includes(spanId) || !targetText.includes('SELECT orders')) {
      throw new Error(`调用详情未定位到目标 span：${targetText}`)
    }
    const spanIsInView = await targetSpan.evaluate(element => {
      const { top, bottom } = element.getBoundingClientRect()
      return top >= 0 && bottom <= window.innerHeight
    })
    if (!spanIsInView) throw new Error('调用链接打开后未将目标 span 滚动到视口中')
    if (await spanPage.locator('#trace-detail').count() !== 1) {
      throw new Error('调用链接未展示链路详情')
    }
    console.log(JSON.stringify({ traceUrl, spanUrl, openedTrace: await tracePage.locator('#trace-detail h3').innerText(), openedSpan: targetText }, null, 2))
  } finally {
    await context.close()
    await browser.close()
  }
}

main().catch(error => { console.error(error); process.exit(1) })
